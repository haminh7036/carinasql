"""MySQL/MariaDB database driver using PyMySQL (optional dependency)."""

from __future__ import annotations

import ssl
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
from carinasql.sql_utils import build_cancel_session_statement, qualify_table

_MYSQL_SYSTEM_SCHEMAS = frozenset(
    {"information_schema", "mysql", "performance_schema", "sys"}
)


def _import_pymysql() -> Any:
    try:
        import pymysql  # type: ignore[import-not-found]
    except ImportError as exc:
        raise DriverNotInstalledError(
            'MySQL driver not installed. Install with: pip install "carinasql[mysql]"'
        ) from exc
    return pymysql


class MySQLDriver(DatabaseDriver):
    dialect = "mysql"
    supports_sessions = True

    def __init__(self, profile: Any, *, tunnel: Any = None) -> None:
        super().__init__(profile)
        self._thread_id: int | None = None
        if tunnel is not None:
            self._tunnel = tunnel
            self._owns_tunnel = False

    def transaction_state(self) -> TransactionState:
        if not self._conn_is_open():
            return "idle"
        server_status = getattr(self._conn, "server_status", None)
        if server_status is None:
            return super().transaction_state()
        # SERVER_STATUS_IN_TRANS bit is 0x0001 in the MySQL protocol.
        return "active" if (int(server_status) & 1) else "idle"

    def clone_session(self) -> MySQLDriver:
        driver = MySQLDriver(replace(self.profile), tunnel=self._tunnel)
        driver.connect()
        return driver

    def _connect_kwargs(
        self,
        *,
        include_database: bool = True,
        connect_timeout: int | None = None,
    ) -> dict[str, Any]:
        kwargs: dict[str, Any] = {
            "host": self._effective_host or self.profile.host or "127.0.0.1",
            "port": self._effective_port or self.profile.port or 3306,
            "user": self.profile.username or None,
            "password": self.profile.password or "",
            "database": (self.profile.database or None) if include_database else None,
            "charset": "utf8mb4",
            "autocommit": False,
        }
        if connect_timeout is not None:
            kwargs["connect_timeout"] = connect_timeout
        ssl_mode = (self.profile.ssl_mode or "").lower()
        if ssl_mode in ("require", "prefer"):
            ctx = ssl.create_default_context()
            ctx.check_hostname = False
            ctx.verify_mode = ssl.CERT_NONE
            kwargs["ssl"] = ctx
        elif ssl_mode == "verify-ca":
            ctx = ssl.create_default_context()
            ctx.check_hostname = False
            ctx.verify_mode = ssl.CERT_REQUIRED
            kwargs["ssl"] = ctx
        elif ssl_mode == "verify-full":
            kwargs["ssl"] = ssl.create_default_context()
        return kwargs

    def connect(self) -> None:
        pymysql = _import_pymysql()
        with self._lock:
            self._resolve_connect_target(3306)
            kwargs = self._connect_kwargs()
            try:
                conn = pymysql.connect(**kwargs)
                if self.profile.read_only:
                    try:
                        with conn.cursor() as cur:
                            cur.execute("SET SESSION TRANSACTION READ ONLY")
                        conn.commit()
                    except Exception:
                        try:
                            conn.close()
                        except Exception:
                            pass
                        raise
                self._conn = conn
                self._thread_id = int(conn.thread_id()) if hasattr(conn, "thread_id") else None
            except Exception as exc:
                self._conn = None
                self._close_owned_tunnel()
                raise DatabaseError(f"MySQL connection failed: {exc}") from exc

    def close(self) -> None:
        try:
            super().close()
        finally:
            self._thread_id = None

    def _is_cancel_error(self, exc: Exception) -> bool:
        args = getattr(exc, "args", None)
        return super()._is_cancel_error(exc) or (bool(args) and args[0] in (1317, 3024, 1028))

    def cancel_query(self) -> bool:
        self._cancel_requested.set()
        tid = self._thread_id
        conn = self._conn
        if tid is None or conn is None or not bool(getattr(conn, "open", False)):
            return False
        aux: Any = None
        try:
            pymysql = _import_pymysql()
            kwargs = self._connect_kwargs(include_database=False, connect_timeout=5)
            kwargs["autocommit"] = True
            aux = pymysql.connect(**kwargs)
            with aux.cursor() as cur:
                try:
                    cur.execute(f"KILL QUERY {int(tid)}")
                except Exception as exc:
                    args = getattr(exc, "args", None)
                    # Error 1094 (Unknown thread id) means the target session already ended.
                    if not (args and args[0] == 1094):
                        raise
            return True
        except Exception:
            return False
        finally:
            if aux is not None:
                try:
                    aux.close()
                except Exception:
                    pass

    def _conn_is_open(self) -> bool:
        return self._conn is not None and bool(getattr(self._conn, "open", False))

    def _valid_column_names(self, cur: Any, schema: str, table: str) -> set[str]:
        cur.execute(
            "SELECT COLUMN_NAME FROM information_schema.COLUMNS "
            "WHERE TABLE_SCHEMA = %s AND TABLE_NAME = %s",
            (schema, table),
        )
        return {str(r[0]) for r in cur.fetchall()}

    def list_schemas(self) -> list[str]:
        with self._lock:
            conn = self._require_conn()
            try:
                with conn.cursor() as cur:
                    cur.execute("SHOW DATABASES")
                    raw = [str(r[0]) for r in cur.fetchall()]
                self._commit_after_select(conn)
            except Exception as exc:
                self._rollback_quietly()
                raise DatabaseError(str(exc)) from exc
        return sorted(
            db
            for db in raw
            if db not in _MYSQL_SYSTEM_SCHEMAS or db == self.profile.database
        )

    def connection_summary(self) -> str:
        with self._lock:
            conn = self._require_conn()
            try:
                with conn.cursor() as cur:
                    cur.execute("SELECT CURRENT_USER(), DATABASE()")
                    row = cur.fetchone()
                self._commit_after_select(conn)
            except Exception as exc:
                self._rollback_quietly()
                raise DatabaseError(str(exc)) from exc
        user = str(row[0]) if row else ""
        db = str(row[1]) if row and row[1] else "server"
        schemas = self.list_schemas()
        return f"Connected: {db} as {user} ({len(schemas)} databases)"

    def list_objects(self, schema: str) -> list[TableObject]:
        with self._lock:
            conn = self._require_conn()
            try:
                with conn.cursor() as cur:
                    cur.execute(
                        "SELECT TABLE_NAME, TABLE_TYPE FROM information_schema.TABLES "
                        "WHERE TABLE_SCHEMA = %s "
                        "ORDER BY TABLE_TYPE, TABLE_NAME",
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
                        "SELECT TABLE_NAME, COLUMN_NAME FROM information_schema.COLUMNS "
                        "WHERE TABLE_SCHEMA = %s "
                        "ORDER BY TABLE_NAME, ORDINAL_POSITION",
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
            "SELECT kcu.TABLE_NAME, kcu.COLUMN_NAME, kcu.REFERENCED_TABLE_SCHEMA, "
            "kcu.REFERENCED_TABLE_NAME, kcu.REFERENCED_COLUMN_NAME, "
            "rc.UPDATE_RULE, rc.DELETE_RULE, kcu.CONSTRAINT_NAME "
            "FROM information_schema.KEY_COLUMN_USAGE kcu "
            "LEFT JOIN information_schema.REFERENTIAL_CONSTRAINTS rc "
            "  ON rc.CONSTRAINT_SCHEMA = kcu.TABLE_SCHEMA "
            "  AND rc.CONSTRAINT_NAME = kcu.CONSTRAINT_NAME "
            "  AND rc.TABLE_NAME = kcu.TABLE_NAME "
            "WHERE kcu.TABLE_SCHEMA = %s "
            "  AND kcu.REFERENCED_TABLE_NAME IS NOT NULL "
        )
        params: tuple[str, ...] = (schema,)
        if table is not None:
            sql += "  AND kcu.TABLE_NAME = %s "
            params = (schema, table)
        sql += "ORDER BY kcu.TABLE_NAME, kcu.ORDINAL_POSITION"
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
                                on_update=str(on_upd or ""),
                                on_delete=str(on_del or ""),
                                ref_schema=str(ref_sch or ""),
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
                        "SELECT COLUMN_NAME, COLUMN_TYPE, IS_NULLABLE, COLUMN_DEFAULT, COLUMN_KEY "
                        "FROM information_schema.COLUMNS "
                        "WHERE TABLE_SCHEMA = %s AND TABLE_NAME = %s "
                        "ORDER BY ORDINAL_POSITION",
                        (schema, table),
                    )
                    cols = [
                        ColumnInfo(
                            name=str(name),
                            data_type=str(ctype),
                            nullable=str(nullable).upper() == "YES",
                            default=None if default is None else str(default),
                            is_primary_key=str(col_key).upper() == "PRI",
                        )
                        for name, ctype, nullable, default, col_key in cur.fetchall()
                    ]
                self._commit_after_select(conn)
                return cols
            except Exception as exc:
                self._rollback_quietly()
                raise DatabaseError(str(exc)) from exc

    def get_indexes(self, schema: str, table: str) -> list[IndexInfo]:
        with self._lock:
            conn = self._require_conn()
            qualified = qualify_table(schema, table, self.dialect)
            try:
                with conn.cursor() as cur:
                    cur.execute(f"SHOW INDEX FROM {qualified}")
                    grouped: dict[str, tuple[bool, list[tuple[int, str]]]] = {}
                    for row in cur.fetchall():
                        non_unique = int(row[1])
                        key_name = str(row[2])
                        seq_in_index = int(row[3])
                        col_name = str(row[4])
                        if key_name not in grouped:
                            grouped[key_name] = (non_unique == 0, [])
                        grouped[key_name][1].append((seq_in_index, col_name))
                    idxs = [
                        IndexInfo(
                            name=name,
                            unique=is_unique,
                            columns=[c for _, c in sorted(cols)],
                        )
                        for name, (is_unique, cols) in grouped.items()
                    ]
                self._commit_after_select(conn)
                return idxs
            except Exception as exc:
                self._rollback_quietly()
                raise DatabaseError(str(exc)) from exc

    def get_foreign_keys(self, schema: str, table: str) -> list[ForeignKeyInfo]:
        return self._query_foreign_keys(schema, table).get(table, [])

    def get_ddl(self, schema: str, table: str) -> str:
        with self._lock:
            conn = self._require_conn()
            qualified = qualify_table(schema, table, self.dialect)
            try:
                with conn.cursor() as cur:
                    cur.execute(f"SHOW CREATE TABLE {qualified}")
                    row = cur.fetchone()
                self._commit_after_select(conn)
                if not row or len(row) < 2:
                    return f"-- No DDL available for {qualified}"
                return str(row[1]).strip() + ";"
            except Exception as exc:
                self._rollback_quietly()
                raise DatabaseError(str(exc)) from exc

    def list_extended_objects(self, schema: str) -> list[SchemaObject]:
        with self._lock:
            conn = self._require_conn()
            try:
                objects: list[SchemaObject] = []
                with conn.cursor() as cur:
                    cur.execute(
                        "SELECT TRIGGER_NAME, EVENT_OBJECT_TABLE "
                        "FROM information_schema.TRIGGERS "
                        "WHERE TRIGGER_SCHEMA = %s "
                        "ORDER BY TRIGGER_NAME",
                        (schema,),
                    )
                    for name, tbl_name in cur.fetchall():
                        objects.append(
                            SchemaObject(
                                schema=schema,
                                name=str(name),
                                object_type="trigger",
                                table_name=str(tbl_name or ""),
                            )
                        )
                    cur.execute(
                        "SELECT ROUTINE_NAME, ROUTINE_TYPE "
                        "FROM information_schema.ROUTINES "
                        "WHERE ROUTINE_SCHEMA = %s "
                        "AND ROUTINE_TYPE IN ('FUNCTION', 'PROCEDURE') "
                        "ORDER BY ROUTINE_TYPE, ROUTINE_NAME",
                        (schema,),
                    )
                    for name, rtype in cur.fetchall():
                        is_proc = str(rtype).upper() == "PROCEDURE"
                        objects.append(
                            SchemaObject(
                                schema=schema,
                                name=str(name),
                                object_type="procedure" if is_proc else "function",
                            )
                        )
                self._commit_after_select(conn)
                return objects
            except Exception as exc:
                self._rollback_quietly()
                raise DatabaseError(str(exc)) from exc

    def get_object_ddl(self, obj: SchemaObject) -> str:
        kind_map = {
            "trigger": "TRIGGER",
            "function": "FUNCTION",
            "procedure": "PROCEDURE",
        }
        kind = kind_map.get(obj.object_type)
        if kind is None:
            return super().get_object_ddl(obj)
        qualified = qualify_table(obj.schema, obj.name, self.dialect)
        with self._lock:
            conn = self._require_conn()
            try:
                with conn.cursor() as cur:
                    cur.execute(f"SHOW CREATE {kind} {qualified}")
                    row = cur.fetchone()
                self._commit_after_select(conn)
            except Exception as exc:
                self._rollback_quietly()
                raise DatabaseError(str(exc)) from exc
        if not row or len(row) < 3 or not row[2]:
            return (
                f"-- DDL not accessible for {qualified} "
                "(insufficient privileges or missing object)"
            )
        text = str(row[2]).strip()
        return text if text.endswith(";") else f"{text};"

    def list_sessions(self) -> list[SessionInfo]:
        with self._lock:
            conn = self._require_conn()
            try:
                current_tid = self._thread_id
                with conn.cursor() as cur:
                    if current_tid is None:
                        cur.execute("SELECT CONNECTION_ID()")
                        cid_row = cur.fetchone()
                        current_tid = int(cid_row[0]) if cid_row and cid_row[0] is not None else None
                    cur.execute("SHOW FULL PROCESSLIST")
                    raw_rows = cur.fetchall()
                self._commit_after_select(conn)
            except Exception as exc:
                self._rollback_quietly()
                raise DatabaseError(str(exc)) from exc

        entries: list[tuple[bool, int, int, SessionInfo]] = []
        for row in raw_rows:
            pid = int(row[0])
            user = str(row[1] or "")
            host = str(row[2] or "")
            db = str(row[3] or "")
            command = str(row[4] or "")
            seconds = int(row[5] or 0)
            state_val = str(row[6] or command or "")
            query = str(row[7] or "")
            if seconds >= 60:
                hours, rem = divmod(seconds, 3600)
                minutes, secs = divmod(rem, 60)
                duration = f"{hours:02d}:{minutes:02d}:{secs:02d}"
            else:
                duration = f"{seconds}s"
            is_active = command.lower() != "sleep"
            entries.append(
                (
                    is_active,
                    seconds,
                    pid,
                    SessionInfo(
                        pid=pid,
                        user=user,
                        database=db,
                        state=state_val,
                        duration=duration,
                        query=query,
                        client_addr=host,
                        is_current=(current_tid is not None and pid == current_tid),
                    ),
                )
            )
        entries.sort(key=lambda item: (not item[0], -item[1], item[2]))
        return [item[3] for item in entries]

    def cancel_session(self, pid: int, *, terminate: bool = False) -> str:
        self._require_writable()
        sql, _ = build_cancel_session_statement(self.dialect, pid, terminate=terminate)
        session_id = int(pid)
        with self._lock:
            conn = self._require_conn()
            try:
                with conn.cursor() as cur:
                    cur.execute(sql)
                conn.commit()
            except Exception as exc:
                self._rollback_quietly()
                args = getattr(exc, "args", None)
                if args and args[0] == 1094:
                    raise DatabaseError(f"Session {session_id} no longer exists.") from exc
                raise DatabaseError(str(exc)) from exc
        return (
            f"Terminated session {session_id}."
            if terminate
            else f"Cancelled query on session {session_id}."
        )
