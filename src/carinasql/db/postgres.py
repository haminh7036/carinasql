"""PostgreSQL database driver using psycopg (optional dependency)."""

from __future__ import annotations

from dataclasses import replace
from typing import Any

from carinasql.db.base import (
    ColumnInfo,
    DatabaseDriver,
    DatabaseError,
    DriverNotInstalledError,
    ForeignKeyInfo,
    IndexInfo,
    TableObject,
)
from carinasql.sql_utils import qualify_table, quote_ident


def _import_psycopg() -> Any:
    try:
        import psycopg  # type: ignore[import-not-found]
    except ImportError as exc:
        raise DriverNotInstalledError(
            'PostgreSQL driver not installed. Install with: pip install "carinasql[postgres]"'
        ) from exc
    return psycopg


class PostgresDriver(DatabaseDriver):
    dialect = "postgresql"
    supports_multi_database = True

    def __init__(self, profile: Any, *, tunnel: Any = None) -> None:
        super().__init__(profile)
        self._current_database = profile.database or "postgres"
        if tunnel is not None:
            self._tunnel = tunnel
            self._owns_tunnel = False

    def connect(self) -> None:
        psycopg = _import_psycopg()
        with self._lock:
            host, port = self._resolve_connect_target(5432)
            kwargs: dict[str, Any] = {
                "host": host,
                "port": port,
                "dbname": self._current_database,
                "user": self.profile.username or None,
                "password": self.profile.password or None,
            }
            if self.profile.ssl_mode:
                kwargs["sslmode"] = self.profile.ssl_mode
            try:
                self._conn = psycopg.connect(**kwargs)
            except Exception as exc:
                self._close_owned_tunnel()
                raise DatabaseError(f"PostgreSQL connection failed: {exc}") from exc

    def current_database(self) -> str:
        return self._current_database

    def list_databases(self) -> list[str]:
        with self._lock:
            conn = self._require_conn()
            try:
                with conn.cursor() as cur:
                    cur.execute(
                        "SELECT datname FROM pg_database "
                        "WHERE datistemplate = false AND datallowconn = true "
                        "ORDER BY datname"
                    )
                    rows = [str(r[0]) for r in cur.fetchall()]
                self._commit_after_select(conn)
                return rows
            except Exception as exc:
                self._rollback_quietly()
                raise DatabaseError(str(exc)) from exc

    def open_database(self, database: str) -> PostgresDriver:
        child_profile = replace(self.profile, database=database)
        driver = PostgresDriver(child_profile, tunnel=self._tunnel)
        driver.connect()
        return driver

    def connection_summary(self) -> str:
        with self._lock:
            conn = self._require_conn()
            try:
                with conn.cursor() as cur:
                    cur.execute("SELECT current_user, current_database()")
                    row = cur.fetchone()
                self._commit_after_select(conn)
            except Exception as exc:
                self._rollback_quietly()
                raise DatabaseError(str(exc)) from exc
        user = str(row[0]) if row else ""
        db = str(row[1]) if row else self._current_database
        dbs = self.list_databases()
        return f"Connected: {db} as {user} ({len(dbs)} databases)"

    def _execute_autocommit(self, conn: Any, sql: str) -> None:
        prev_autocommit = bool(getattr(conn, "autocommit", False))
        try:
            if not prev_autocommit:
                # psycopg refuses switching autocommit while a transaction is open.
                conn.rollback()
                conn.autocommit = True
            with self._cursor(conn) as cur:
                cur.execute(sql)
        except Exception as exc:
            if not getattr(conn, "autocommit", False):
                self._rollback_quietly()
            raise DatabaseError(str(exc)) from exc
        finally:
            if not prev_autocommit:
                try:
                    conn.autocommit = False
                except Exception:
                    pass

    def _conn_is_open(self) -> bool:
        return self._conn is not None and not getattr(self._conn, "closed", False)

    def _is_cancel_error(self, exc: Exception) -> bool:
        return (
            super()._is_cancel_error(exc)
            or type(exc).__name__ == "QueryCanceled"
            or "canceling statement due to user request" in str(exc).lower()
        )

    def cancel_query(self) -> bool:
        self._cancel_requested.set()
        conn = self._conn
        if conn is None or getattr(conn, "closed", False):
            return False
        try:
            if hasattr(conn, "cancel_safe"):
                conn.cancel_safe(timeout=5.0)
            else:
                conn.cancel()
            return True
        except Exception:
            return False

    def _desc_name(self, desc: Any) -> str:
        return str(desc.name)

    def _valid_column_names(self, cur: Any, schema: str, table: str) -> set[str]:
        cur.execute(
            "SELECT column_name FROM information_schema.columns "
            "WHERE table_schema = %s AND table_name = %s",
            (schema, table),
        )
        return {str(r[0]) for r in cur.fetchall()}

    def list_schemas(self) -> list[str]:
        with self._lock:
            conn = self._require_conn()
            try:
                with conn.cursor() as cur:
                    cur.execute(
                        "SELECT schema_name FROM information_schema.schemata "
                        "WHERE schema_name NOT IN ('pg_catalog', 'information_schema') "
                        "AND schema_name NOT LIKE 'pg_toast%' "
                        "AND schema_name NOT LIKE 'pg_temp_%' "
                        "ORDER BY schema_name"
                    )
                    rows = [str(r[0]) for r in cur.fetchall()]
                self._commit_after_select(conn)
                return rows
            except Exception as exc:
                self._rollback_quietly()
                raise DatabaseError(str(exc)) from exc

    def list_objects(self, schema: str) -> list[TableObject]:
        with self._lock:
            conn = self._require_conn()
            try:
                with conn.cursor() as cur:
                    cur.execute(
                        "SELECT table_name, table_type FROM information_schema.tables "
                        "WHERE table_schema = %s "
                        "ORDER BY table_type, table_name",
                        (schema,),
                    )
                    objs = [
                        TableObject(
                            schema=schema,
                            name=str(name),
                            object_type="view" if "VIEW" in str(t_type).upper() else "table",
                        )
                        for name, t_type in cur.fetchall()
                    ]
                self._commit_after_select(conn)
                return objs
            except Exception as exc:
                self._rollback_quietly()
                raise DatabaseError(str(exc)) from exc

    def list_all_columns(self, schema: str) -> dict[str, list[str]]:
        with self._lock:
            conn = self._require_conn()
            try:
                with conn.cursor() as cur:
                    cur.execute(
                        "SELECT table_name, column_name FROM information_schema.columns "
                        "WHERE table_schema = %s "
                        "ORDER BY table_name, ordinal_position",
                        (schema,),
                    )
                    result: dict[str, list[str]] = {}
                    for table_name, col_name in cur.fetchall():
                        result.setdefault(str(table_name), []).append(str(col_name))
                self._commit_after_select(conn)
                return result
            except Exception as exc:
                self._rollback_quietly()
                raise DatabaseError(str(exc)) from exc

    def list_all_foreign_keys(self, schema: str) -> dict[str, list[ForeignKeyInfo]]:
        with self._lock:
            conn = self._require_conn()
            try:
                with conn.cursor() as cur:
                    cur.execute(
                        "SELECT tc.table_name, kcu.column_name, ccu.table_schema, "
                        "ccu.table_name, ccu.column_name, rc.update_rule, rc.delete_rule "
                        "FROM information_schema.table_constraints tc "
                        "JOIN information_schema.key_column_usage kcu "
                        "  ON tc.constraint_name = kcu.constraint_name "
                        "  AND tc.table_schema = kcu.table_schema "
                        "JOIN information_schema.referential_constraints rc "
                        "  ON tc.constraint_name = rc.constraint_name "
                        "  AND tc.table_schema = rc.constraint_schema "
                        "JOIN information_schema.constraint_column_usage ccu "
                        "  ON rc.unique_constraint_name = ccu.constraint_name "
                        "  AND rc.unique_constraint_schema = ccu.constraint_schema "
                        "WHERE tc.constraint_type = 'FOREIGN KEY' "
                        "  AND tc.table_schema = %s "
                        "ORDER BY tc.table_name, kcu.ordinal_position",
                        (schema,),
                    )
                    result: dict[str, list[ForeignKeyInfo]] = {}
                    for (
                        tbl_name,
                        col,
                        ref_sch,
                        ref_tbl,
                        ref_col,
                        on_upd,
                        on_del,
                    ) in cur.fetchall():
                        result.setdefault(str(tbl_name), []).append(
                            ForeignKeyInfo(
                                column=str(col),
                                ref_table=str(ref_tbl),
                                ref_column=str(ref_col),
                                on_update=str(on_upd),
                                on_delete=str(on_del),
                                ref_schema=str(ref_sch),
                            )
                        )
                self._commit_after_select(conn)
                return result
            except Exception as exc:
                self._rollback_quietly()
                raise DatabaseError(str(exc)) from exc

    def get_columns(self, schema: str, table: str) -> list[ColumnInfo]:
        with self._lock:
            conn = self._require_conn()
            try:
                with conn.cursor() as cur:
                    cur.execute(
                        "SELECT a.attname "
                        "FROM pg_index i "
                        "JOIN pg_attribute a ON a.attrelid = i.indrelid AND a.attnum = ANY(i.indkey) "
                        "JOIN pg_class c ON c.oid = i.indrelid "
                        "JOIN pg_namespace n ON n.oid = c.relnamespace "
                        "WHERE i.indisprimary AND n.nspname = %s AND c.relname = %s",
                        (schema, table),
                    )
                    pk_cols = {str(r[0]) for r in cur.fetchall()}

                    cur.execute(
                        "SELECT column_name, data_type, is_nullable, column_default "
                        "FROM information_schema.columns "
                        "WHERE table_schema = %s AND table_name = %s "
                        "ORDER BY ordinal_position",
                        (schema, table),
                    )
                    cols = [
                        ColumnInfo(
                            name=str(name),
                            data_type=str(dtype),
                            nullable=str(nullable).upper() == "YES",
                            default=None if default is None else str(default),
                            is_primary_key=str(name) in pk_cols,
                        )
                        for name, dtype, nullable, default in cur.fetchall()
                    ]
                self._commit_after_select(conn)
                return cols
            except Exception as exc:
                self._rollback_quietly()
                raise DatabaseError(str(exc)) from exc

    def get_indexes(self, schema: str, table: str) -> list[IndexInfo]:
        with self._lock:
            conn = self._require_conn()
            try:
                with conn.cursor() as cur:
                    cur.execute(
                        "SELECT i.relname, ix.indisunique, "
                        "ARRAY_AGG(a.attname ORDER BY array_position(ix.indkey::int2[], a.attnum)) "
                        "FROM pg_class t "
                        "JOIN pg_namespace n ON n.oid = t.relnamespace "
                        "JOIN pg_index ix ON t.oid = ix.indrelid "
                        "JOIN pg_class i ON i.oid = ix.indexrelid "
                        "JOIN pg_attribute a ON a.attrelid = t.oid AND a.attnum = ANY(ix.indkey) "
                        "WHERE n.nspname = %s AND t.relname = %s "
                        "GROUP BY i.relname, ix.indisunique "
                        "ORDER BY i.relname",
                        (schema, table),
                    )
                    idxs = [
                        IndexInfo(
                            name=str(name),
                            unique=bool(is_unique),
                            columns=[str(c) for c in (cols or [])],
                        )
                        for name, is_unique, cols in cur.fetchall()
                    ]
                self._commit_after_select(conn)
                return idxs
            except Exception as exc:
                self._rollback_quietly()
                raise DatabaseError(str(exc)) from exc

    def get_foreign_keys(self, schema: str, table: str) -> list[ForeignKeyInfo]:
        with self._lock:
            conn = self._require_conn()
            try:
                with conn.cursor() as cur:
                    cur.execute(
                        "SELECT kcu.column_name, ccu.table_schema, ccu.table_name, ccu.column_name, "
                        "rc.update_rule, rc.delete_rule "
                        "FROM information_schema.table_constraints tc "
                        "JOIN information_schema.key_column_usage kcu "
                        "  ON tc.constraint_name = kcu.constraint_name "
                        "  AND tc.table_schema = kcu.table_schema "
                        "JOIN information_schema.referential_constraints rc "
                        "  ON tc.constraint_name = rc.constraint_name "
                        "  AND tc.table_schema = rc.constraint_schema "
                        "JOIN information_schema.constraint_column_usage ccu "
                        "  ON rc.unique_constraint_name = ccu.constraint_name "
                        "  AND rc.unique_constraint_schema = ccu.constraint_schema "
                        "WHERE tc.constraint_type = 'FOREIGN KEY' "
                        "  AND tc.table_schema = %s AND tc.table_name = %s "
                        "ORDER BY kcu.ordinal_position",
                        (schema, table),
                    )
                    fks = [
                        ForeignKeyInfo(
                            column=str(col),
                            ref_table=str(ref_tbl),
                            ref_column=str(ref_col),
                            on_update=str(on_upd),
                            on_delete=str(on_del),
                            ref_schema=str(ref_sch),
                        )
                        for col, ref_sch, ref_tbl, ref_col, on_upd, on_del in cur.fetchall()
                    ]
                self._commit_after_select(conn)
                return fks
            except Exception as exc:
                self._rollback_quietly()
                raise DatabaseError(str(exc)) from exc

    def get_ddl(self, schema: str, table: str) -> str:
        qualified = qualify_table(schema, table, self.dialect)
        with self._lock:
            conn = self._require_conn()
            try:
                with self._cursor(conn) as cur:
                    cur.execute(
                        "SELECT definition FROM pg_views "
                        "WHERE schemaname = %s AND viewname = %s",
                        (schema, table),
                    )
                    view_row = cur.fetchone()
                self._commit_after_select(conn)
            except Exception as exc:
                self._rollback_quietly()
                raise DatabaseError(str(exc)) from exc
        if view_row and view_row[0]:
            definition = str(view_row[0]).strip().rstrip(";")
            return f"CREATE OR REPLACE VIEW {qualified} AS\n{definition};"

        cols = self.get_columns(schema, table)
        fks = self.get_foreign_keys(schema, table)
        if not cols:
            return f"-- No DDL available for {qualified}"

        lines: list[str] = []
        pk_cols = [quote_ident(c.name, self.dialect) for c in cols if c.is_primary_key]
        for col in cols:
            parts = [f"    {quote_ident(col.name, self.dialect)} {col.data_type}"]
            if not col.nullable:
                parts.append("NOT NULL")
            if col.default is not None:
                parts.append(f"DEFAULT {col.default}")
            lines.append(" ".join(parts))
        if pk_cols:
            lines.append(f"    PRIMARY KEY ({', '.join(pk_cols)})")
        for fk in fks:
            lines.append(
                f"    FOREIGN KEY ({quote_ident(fk.column, self.dialect)}) "
                f"REFERENCES {quote_ident(fk.ref_table, self.dialect)}"
                f"({quote_ident(fk.ref_column, self.dialect)}) "
                f"ON UPDATE {fk.on_update} ON DELETE {fk.on_delete}"
            )
        return f"CREATE TABLE {qualified} (\n" + ",\n".join(lines) + "\n);"
