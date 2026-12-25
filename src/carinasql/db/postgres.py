"""PostgreSQL database driver using psycopg (optional dependency)."""

from __future__ import annotations

import threading
import time
from typing import Any

from carinasql.config import ConnectionProfile
from carinasql.db.base import (
    ColumnInfo,
    DatabaseDriver,
    DatabaseError,
    DriverNotInstalledError,
    ForeignKeyInfo,
    IndexInfo,
    PageResult,
    QueryResult,
    TableObject,
)
from carinasql.sql_utils import (
    build_delete_statement,
    build_update_statement,
    qualify_table,
    quote_ident,
)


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

    def __init__(self, profile: ConnectionProfile) -> None:
        super().__init__(profile)
        self._conn: Any = None
        self._lock = threading.Lock()

    def connect(self) -> None:
        psycopg = _import_psycopg()
        with self._lock:
            kwargs: dict[str, Any] = {
                "host": self.profile.host or "127.0.0.1",
                "port": self.profile.port or 5432,
                "dbname": self.profile.database or "postgres",
                "user": self.profile.username or None,
                "password": self.profile.password or None,
            }
            if self.profile.ssl_mode:
                kwargs["sslmode"] = self.profile.ssl_mode
            try:
                self._conn = psycopg.connect(**kwargs)
            except Exception as exc:
                raise DatabaseError(f"PostgreSQL connection failed: {exc}") from exc

    def close(self) -> None:
        with self._lock:
            if self._conn is not None:
                try:
                    self._conn.close()
                finally:
                    self._conn = None

    def is_connected(self) -> bool:
        return self._conn is not None and not getattr(self._conn, "closed", False)

    def _require_conn(self) -> Any:
        if not self.is_connected():
            raise DatabaseError("Database is not connected.")
        return self._conn

    def _rollback_quietly(self) -> None:
        if self._conn is not None:
            try:
                self._conn.rollback()
            except Exception:
                pass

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
                    return [str(r[0]) for r in cur.fetchall()]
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
                    return [
                        TableObject(
                            schema=schema,
                            name=str(name),
                            object_type="view" if "VIEW" in str(t_type).upper() else "table",
                        )
                        for name, t_type in cur.fetchall()
                    ]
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
                    return [
                        ColumnInfo(
                            name=str(name),
                            data_type=str(dtype),
                            nullable=str(nullable).upper() == "YES",
                            default=None if default is None else str(default),
                            is_primary_key=str(name) in pk_cols,
                        )
                        for name, dtype, nullable, default in cur.fetchall()
                    ]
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
                    return [
                        IndexInfo(
                            name=str(name),
                            unique=bool(is_unique),
                            columns=[str(c) for c in (cols or [])],
                        )
                        for name, is_unique, cols in cur.fetchall()
                    ]
            except Exception as exc:
                self._rollback_quietly()
                raise DatabaseError(str(exc)) from exc

    def get_foreign_keys(self, schema: str, table: str) -> list[ForeignKeyInfo]:
        with self._lock:
            conn = self._require_conn()
            try:
                with conn.cursor() as cur:
                    cur.execute(
                        "SELECT kcu.column_name, ccu.table_name, ccu.column_name, "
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
                    return [
                        ForeignKeyInfo(
                            column=str(col),
                            ref_table=str(ref_tbl),
                            ref_column=str(ref_col),
                            on_update=str(on_upd),
                            on_delete=str(on_del),
                        )
                        for col, ref_tbl, ref_col, on_upd, on_del in cur.fetchall()
                    ]
            except Exception as exc:
                self._rollback_quietly()
                raise DatabaseError(str(exc)) from exc

    def get_ddl(self, schema: str, table: str) -> str:
        cols = self.get_columns(schema, table)
        fks = self.get_foreign_keys(schema, table)
        qualified = qualify_table(schema, table, self.dialect)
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

    def fetch_page(
        self,
        schema: str,
        table: str,
        page: int = 1,
        page_size: int = 100,
        where: str = "",
        sort_col: str | None = None,
        sort_dir: str = "ASC",
    ) -> PageResult:
        page = max(1, page)
        page_size = max(1, page_size)
        qualified = qualify_table(schema, table, self.dialect)
        where_sql = f" WHERE {where.strip()}" if where.strip() else ""
        order_sql = ""

        with self._lock:
            conn = self._require_conn()
            try:
                with conn.cursor() as cur:
                    if sort_col:
                        cur.execute(
                            "SELECT column_name FROM information_schema.columns "
                            "WHERE table_schema = %s AND table_name = %s",
                            (schema, table),
                        )
                        valid_cols = {str(r[0]) for r in cur.fetchall()}
                        if sort_col not in valid_cols:
                            raise DatabaseError(f"Unknown column for sorting: {sort_col!r}")
                        direction = "DESC" if sort_dir.upper() == "DESC" else "ASC"
                        order_sql = f" ORDER BY {quote_ident(sort_col, self.dialect)} {direction}"

                    start = time.perf_counter()
                    cur.execute(f"SELECT COUNT(*) FROM {qualified}{where_sql}")
                    count_row = cur.fetchone()
                    total_rows = int(count_row[0]) if count_row else 0

                    offset = (page - 1) * page_size
                    cur.execute(
                        f"SELECT * FROM {qualified}{where_sql}{order_sql} LIMIT %s OFFSET %s",
                        (page_size, offset),
                    )
                    columns = [str(d.name) for d in (cur.description or [])]
                    rows = [tuple(r) for r in cur.fetchall()]
                    elapsed_ms = (time.perf_counter() - start) * 1000.0
                    display_sql = (
                        f"SELECT * FROM {qualified}{where_sql}{order_sql} "
                        f"LIMIT {page_size} OFFSET {offset}"
                    )
                    return PageResult(
                        columns=columns,
                        rows=rows,
                        total_rows=total_rows,
                        page=page,
                        page_size=page_size,
                        elapsed_ms=elapsed_ms,
                        executed_sql=display_sql,
                    )
            except DatabaseError:
                raise
            except Exception as exc:
                self._rollback_quietly()
                raise DatabaseError(str(exc)) from exc

    def update_cell(
        self,
        schema: str,
        table: str,
        column: str,
        new_value: Any,
        pk_values: dict[str, Any],
    ) -> int:
        sql, params, _ = build_update_statement(
            self.dialect, schema, table, column, new_value, pk_values
        )
        with self._lock:
            conn = self._require_conn()
            try:
                with conn.cursor() as cur:
                    cur.execute(sql, params)
                    affected = cur.rowcount if cur.rowcount >= 0 else 0
                conn.commit()
                return affected
            except Exception as exc:
                self._rollback_quietly()
                raise DatabaseError(str(exc)) from exc

    def delete_row(
        self,
        schema: str,
        table: str,
        pk_values: dict[str, Any],
    ) -> int:
        sql, params, _ = build_delete_statement(self.dialect, schema, table, pk_values)
        with self._lock:
            conn = self._require_conn()
            try:
                with conn.cursor() as cur:
                    cur.execute(sql, params)
                    affected = cur.rowcount if cur.rowcount >= 0 else 0
                conn.commit()
                return affected
            except Exception as exc:
                self._rollback_quietly()
                raise DatabaseError(str(exc)) from exc

    def execute_query(self, sql: str) -> QueryResult:
        statement = sql.strip()
        if not statement:
            return QueryResult([], [], 0, 0.0, "Empty query.", False)
        with self._lock:
            conn = self._require_conn()
            start = time.perf_counter()
            try:
                with conn.cursor() as cur:
                    cur.execute(statement)
                    if cur.description is not None:
                        columns = [str(d.name) for d in cur.description]
                        rows = [tuple(r) for r in cur.fetchall()]
                        conn.commit()
                        elapsed_ms = (time.perf_counter() - start) * 1000.0
                        return QueryResult(
                            columns=columns,
                            rows=rows,
                            row_count=len(rows),
                            elapsed_ms=elapsed_ms,
                            message=f"{len(rows)} rows in {elapsed_ms:.1f} ms",
                            is_tabular=True,
                        )
                    affected = cur.rowcount if cur.rowcount >= 0 else 0
                conn.commit()
                elapsed_ms = (time.perf_counter() - start) * 1000.0
                return QueryResult(
                    columns=[],
                    rows=[],
                    row_count=affected,
                    elapsed_ms=elapsed_ms,
                    message=f"Affected {affected} rows in {elapsed_ms:.1f} ms",
                    is_tabular=False,
                )
            except Exception as exc:
                self._rollback_quietly()
                raise DatabaseError(str(exc)) from exc
