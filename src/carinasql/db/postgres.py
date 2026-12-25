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
    SchemaObject,
    SessionInfo,
    TableObject,
    TransactionState,
)
from carinasql.sql_utils import build_cancel_session_statement, qualify_table, quote_ident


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
    supports_sessions = True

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
                conn = psycopg.connect(**kwargs)
                if self.profile.read_only:
                    try:
                        with conn.cursor() as cur:
                            cur.execute("SET SESSION CHARACTERISTICS AS TRANSACTION READ ONLY")
                        conn.commit()
                    except Exception:
                        try:
                            conn.close()
                        except Exception:
                            pass
                        raise
                self._conn = conn
            except Exception as exc:
                self._conn = None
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

    def transaction_state(self) -> TransactionState:
        if not self._conn_is_open():
            return "idle"
        status = getattr(getattr(self._conn, "info", None), "transaction_status", None)
        if status is None:
            return super().transaction_state()
        code = int(status)
        if code == 3:
            return "aborted"
        if code in (1, 2):
            return "active"
        return "idle"

    def clone_session(self) -> PostgresDriver:
        driver = PostgresDriver(
            replace(self.profile, database=self._current_database),
            tunnel=self._tunnel,
        )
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

    def _query_foreign_keys(
        self,
        schema: str,
        table: str | None = None,
    ) -> dict[str, list[ForeignKeyInfo]]:
        sql = (
            "SELECT tc.table_name, kcu.column_name, ccu.table_schema, "
            "ccu.table_name, ccu.column_name, rc.update_rule, rc.delete_rule, "
            "tc.constraint_name "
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
        )
        params: tuple[str, ...] = (schema,)
        if table is not None:
            sql += "  AND tc.table_name = %s "
            params = (schema, table)
        sql += "ORDER BY tc.table_name, kcu.ordinal_position"
        with self._lock:
            conn = self._require_conn()
            try:
                with conn.cursor() as cur:
                    cur.execute(sql, params)
                    result: dict[str, list[ForeignKeyInfo]] = {}
                    for (
                        tbl_name,
                        col,
                        ref_sch,
                        ref_tbl,
                        ref_col,
                        on_upd,
                        on_del,
                        cname,
                    ) in cur.fetchall():
                        result.setdefault(str(tbl_name), []).append(
                            ForeignKeyInfo(
                                column=str(col),
                                ref_table=str(ref_tbl),
                                ref_column=str(ref_col),
                                on_update=str(on_upd),
                                on_delete=str(on_del),
                                ref_schema=str(ref_sch),
                                constraint_name=str(cname or ""),
                            )
                        )
                self._commit_after_select(conn)
                return result
            except Exception as exc:
                self._rollback_quietly()
                raise DatabaseError(str(exc)) from exc

    def list_all_foreign_keys(self, schema: str) -> dict[str, list[ForeignKeyInfo]]:
        return self._query_foreign_keys(schema)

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
        return self._query_foreign_keys(schema, table).get(table, [])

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

    def list_extended_objects(self, schema: str) -> list[SchemaObject]:
        with self._lock:
            conn = self._require_conn()
            try:
                objects: list[SchemaObject] = []
                with self._cursor(conn) as cur:
                    cur.execute(
                        "SELECT matviewname FROM pg_matviews "
                        "WHERE schemaname = %s ORDER BY matviewname",
                        (schema,),
                    )
                    for (name,) in cur.fetchall():
                        objects.append(
                            SchemaObject(
                                schema=schema,
                                name=str(name),
                                object_type="materialized_view",
                            )
                        )
                    cur.execute(
                        "SELECT p.oid::text, p.proname, p.prokind, "
                        "pg_get_function_identity_arguments(p.oid) "
                        "FROM pg_proc p "
                        "JOIN pg_namespace n ON n.oid = p.pronamespace "
                        "WHERE n.nspname = %s AND p.prokind IN ('f', 'p') "
                        "ORDER BY p.prokind, p.proname, p.oid",
                        (schema,),
                    )
                    for oid, name, prokind, sig in cur.fetchall():
                        objects.append(
                            SchemaObject(
                                schema=schema,
                                name=str(name),
                                object_type="procedure" if str(prokind) == "p" else "function",
                                signature=str(sig or ""),
                                specific_name=str(oid),
                            )
                        )
                    cur.execute(
                        "SELECT t.oid::text, t.tgname, c.relname "
                        "FROM pg_trigger t "
                        "JOIN pg_class c ON c.oid = t.tgrelid "
                        "JOIN pg_namespace n ON n.oid = c.relnamespace "
                        "WHERE n.nspname = %s AND NOT t.tgisinternal "
                        "ORDER BY t.tgname, c.relname",
                        (schema,),
                    )
                    for oid, name, tbl_name in cur.fetchall():
                        objects.append(
                            SchemaObject(
                                schema=schema,
                                name=str(name),
                                object_type="trigger",
                                table_name=str(tbl_name or ""),
                                specific_name=str(oid),
                            )
                        )
                    cur.execute(
                        "SELECT sequencename FROM pg_sequences "
                        "WHERE schemaname = %s ORDER BY sequencename",
                        (schema,),
                    )
                    for (name,) in cur.fetchall():
                        objects.append(
                            SchemaObject(
                                schema=schema,
                                name=str(name),
                                object_type="sequence",
                            )
                        )
                self._commit_after_select(conn)
                return objects
            except Exception as exc:
                self._rollback_quietly()
                raise DatabaseError(str(exc)) from exc

    def _ensure_semicolon(self, ddl: str) -> str:
        text = ddl.strip()
        return text if text.endswith(";") else f"{text};"

    def get_object_ddl(self, obj: SchemaObject) -> str:
        qualified = qualify_table(obj.schema, obj.name, self.dialect)
        with self._lock:
            conn = self._require_conn()
            try:
                if obj.object_type == "materialized_view":
                    with self._cursor(conn) as cur:
                        cur.execute(
                            "SELECT definition FROM pg_matviews "
                            "WHERE schemaname = %s AND matviewname = %s",
                            (obj.schema, obj.name),
                        )
                        row = cur.fetchone()
                    self._commit_after_select(conn)
                    if not row or not row[0]:
                        return f"-- No DDL available for {qualified}"
                    definition = str(row[0]).strip().rstrip(";")
                    return f"CREATE MATERIALIZED VIEW {qualified} AS\n{definition};"

                if obj.object_type in ("function", "procedure"):
                    oid = obj.specific_name
                    if not oid:
                        with self._cursor(conn) as cur:
                            cur.execute(
                                "SELECT p.oid::text FROM pg_proc p "
                                "JOIN pg_namespace n ON n.oid = p.pronamespace "
                                "WHERE n.nspname = %s AND p.proname = %s "
                                "ORDER BY p.oid LIMIT 1",
                                (obj.schema, obj.name),
                            )
                            oid_row = cur.fetchone()
                        self._commit_after_select(conn)
                        if not oid_row or not oid_row[0]:
                            return f"-- No DDL available for {qualified}"
                        oid = str(oid_row[0])
                    try:
                        with self._cursor(conn) as cur:
                            cur.execute("SELECT pg_get_functiondef(%s::oid)", (oid,))
                            row = cur.fetchone()
                        self._commit_after_select(conn)
                        if row and row[0]:
                            return self._ensure_semicolon(str(row[0]))
                    except Exception:
                        # C/internal routines raise in pg_get_functiondef; fall back to signature.
                        self._rollback_quietly()
                        with self._cursor(conn) as cur:
                            cur.execute(
                                "SELECT p.proname, p.prokind, l.lanname, "
                                "pg_get_function_arguments(p.oid), "
                                "pg_get_function_result(p.oid) "
                                "FROM pg_proc p "
                                "JOIN pg_language l ON l.oid = p.prolang "
                                "WHERE p.oid = %s::oid",
                                (oid,),
                            )
                            meta = cur.fetchone()
                        self._commit_after_select(conn)
                        if meta:
                            kind = "PROCEDURE" if str(meta[1]) == "p" else "FUNCTION"
                            args = str(meta[3] or "")
                            ret = f" RETURNS {meta[4]}" if meta[4] else ""
                            return f"-- {kind} {qualified}({args}){ret} [language: {meta[2]}]"
                    return f"-- No DDL available for {qualified}"

                if obj.object_type == "trigger":
                    with self._cursor(conn) as cur:
                        if obj.specific_name:
                            cur.execute(
                                "SELECT pg_get_triggerdef(%s::oid, true)",
                                (obj.specific_name,),
                            )
                        elif obj.table_name:
                            cur.execute(
                                "SELECT pg_get_triggerdef(t.oid, true) "
                                "FROM pg_trigger t "
                                "JOIN pg_class c ON c.oid = t.tgrelid "
                                "JOIN pg_namespace n ON n.oid = c.relnamespace "
                                "WHERE n.nspname = %s AND t.tgname = %s AND c.relname = %s "
                                "AND NOT t.tgisinternal LIMIT 1",
                                (obj.schema, obj.name, obj.table_name),
                            )
                        else:
                            cur.execute(
                                "SELECT pg_get_triggerdef(t.oid, true) "
                                "FROM pg_trigger t "
                                "JOIN pg_class c ON c.oid = t.tgrelid "
                                "JOIN pg_namespace n ON n.oid = c.relnamespace "
                                "WHERE n.nspname = %s AND t.tgname = %s "
                                "AND NOT t.tgisinternal LIMIT 1",
                                (obj.schema, obj.name),
                            )
                        row = cur.fetchone()
                    self._commit_after_select(conn)
                    if not row or not row[0]:
                        return f"-- No DDL available for {qualified}"
                    return self._ensure_semicolon(str(row[0]))

                if obj.object_type == "sequence":
                    with self._cursor(conn) as cur:
                        cur.execute(
                            "SELECT data_type, start_value, min_value, max_value, "
                            "increment_by, cycle, cache_size, last_value "
                            "FROM pg_sequences "
                            "WHERE schemaname = %s AND sequencename = %s",
                            (obj.schema, obj.name),
                        )
                        row = cur.fetchone()
                    self._commit_after_select(conn)
                    if not row:
                        return f"-- No DDL available for {qualified}"
                    dtype, start_v, min_v, max_v, inc, cycle, cache, last_v = row
                    ddl = (
                        f"CREATE SEQUENCE {qualified}\n"
                        f"    AS {dtype}\n"
                        f"    INCREMENT BY {inc}\n"
                        f"    MINVALUE {min_v}\n"
                        f"    MAXVALUE {max_v}\n"
                        f"    START WITH {start_v}\n"
                        f"    CACHE {cache}\n"
                        f"    {'CYCLE' if cycle else 'NO CYCLE'};"
                    )
                    if last_v is not None:
                        ddl += f"\n-- last_value: {last_v}"
                    return ddl
                return super().get_object_ddl(obj)
            except DatabaseError:
                raise
            except Exception as exc:
                self._rollback_quietly()
                raise DatabaseError(str(exc)) from exc

    def list_sessions(self) -> list[SessionInfo]:
        with self._lock:
            conn = self._require_conn()
            try:
                with self._cursor(conn) as cur:
                    cur.execute(
                        "SELECT pid, "
                        "COALESCE(usename, ''), "
                        "COALESCE(datname, ''), "
                        "COALESCE(state, ''), "
                        "COALESCE(date_trunc('second', clock_timestamp() - query_start)::text, ''), "
                        "COALESCE(query, ''), "
                        "COALESCE(client_addr::text, ''), "
                        "(pid = pg_backend_pid()) "
                        "FROM pg_stat_activity "
                        "WHERE backend_type = 'client backend' "
                        "ORDER BY (state = 'active') DESC, query_start ASC NULLS LAST, pid ASC"
                    )
                    sessions = [
                        SessionInfo(
                            pid=int(row[0]),
                            user=str(row[1]),
                            database=str(row[2]),
                            state=str(row[3]),
                            duration=str(row[4]),
                            query=str(row[5]),
                            client_addr=str(row[6]),
                            is_current=bool(row[7]),
                        )
                        for row in cur.fetchall()
                    ]
                self._commit_after_select(conn)
                return sessions
            except Exception as exc:
                self._rollback_quietly()
                raise DatabaseError(str(exc)) from exc

    def cancel_session(self, pid: int, *, terminate: bool = False) -> str:
        self._require_writable()
        sql, _ = build_cancel_session_statement(self.dialect, pid, terminate=terminate)
        session_id = int(pid)
        with self._lock:
            conn = self._require_conn()
            try:
                with self._cursor(conn) as cur:
                    cur.execute(sql, (session_id,))
                    row = cur.fetchone()
                self._commit_after_select(conn)
            except Exception as exc:
                self._rollback_quietly()
                raise DatabaseError(str(exc)) from exc
        ok = bool(row and row[0])
        if ok:
            return (
                f"Terminated session {session_id}."
                if terminate
                else f"Cancelled query on session {session_id}."
            )
        verb = "terminated" if terminate else "cancelled"
        return (
            f"Session {session_id} could not be {verb} "
            "(already finished or insufficient privileges)."
        )
