"""MySQL/MariaDB database driver using PyMySQL (optional dependency)."""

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

    def __init__(self, profile: ConnectionProfile) -> None:
        super().__init__(profile)
        self._conn: Any = None
        self._lock = threading.Lock()

    def connect(self) -> None:
        pymysql = _import_pymysql()
        with self._lock:
            kwargs: dict[str, Any] = {
                "host": self.profile.host or "127.0.0.1",
                "port": self.profile.port or 3306,
                "user": self.profile.username or None,
                "password": self.profile.password or "",
                "database": self.profile.database or None,
                "charset": "utf8mb4",
                "autocommit": False,
            }
            try:
                self._conn = pymysql.connect(**kwargs)
            except Exception as exc:
                raise DatabaseError(f"MySQL connection failed: {exc}") from exc

    def close(self) -> None:
        with self._lock:
            if self._conn is not None:
                try:
                    self._conn.close()
                finally:
                    self._conn = None

    def is_connected(self) -> bool:
        return self._conn is not None and bool(getattr(self._conn, "open", False))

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
        if self.profile.database:
            return [self.profile.database]
        with self._lock:
            conn = self._require_conn()
            try:
                with conn.cursor() as cur:
                    cur.execute("SHOW DATABASES")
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
                        "SELECT TABLE_NAME, TABLE_TYPE FROM information_schema.TABLES "
                        "WHERE TABLE_SCHEMA = %s "
                        "ORDER BY TABLE_TYPE, TABLE_NAME",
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
                        "SELECT COLUMN_NAME, COLUMN_TYPE, IS_NULLABLE, COLUMN_DEFAULT, COLUMN_KEY "
                        "FROM information_schema.COLUMNS "
                        "WHERE TABLE_SCHEMA = %s AND TABLE_NAME = %s "
                        "ORDER BY ORDINAL_POSITION",
                        (schema, table),
                    )
                    return [
                        ColumnInfo(
                            name=str(name),
                            data_type=str(ctype),
                            nullable=str(nullable).upper() == "YES",
                            default=None if default is None else str(default),
                            is_primary_key=str(col_key).upper() == "PRI",
                        )
                        for name, ctype, nullable, default, col_key in cur.fetchall()
                    ]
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
                    return [
                        IndexInfo(
                            name=name,
                            unique=is_unique,
                            columns=[c for _, c in sorted(cols)],
                        )
                        for name, (is_unique, cols) in grouped.items()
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
                        "SELECT kcu.COLUMN_NAME, kcu.REFERENCED_TABLE_NAME, "
                        "kcu.REFERENCED_COLUMN_NAME, rc.UPDATE_RULE, rc.DELETE_RULE "
                        "FROM information_schema.KEY_COLUMN_USAGE kcu "
                        "LEFT JOIN information_schema.REFERENTIAL_CONSTRAINTS rc "
                        "  ON rc.CONSTRAINT_SCHEMA = kcu.TABLE_SCHEMA "
                        "  AND rc.CONSTRAINT_NAME = kcu.CONSTRAINT_NAME "
                        "  AND rc.TABLE_NAME = kcu.TABLE_NAME "
                        "WHERE kcu.TABLE_SCHEMA = %s AND kcu.TABLE_NAME = %s "
                        "  AND kcu.REFERENCED_TABLE_NAME IS NOT NULL "
                        "ORDER BY kcu.ORDINAL_POSITION",
                        (schema, table),
                    )
                    return [
                        ForeignKeyInfo(
                            column=str(col),
                            ref_table=str(ref_tbl),
                            ref_column=str(ref_col),
                            on_update=str(on_upd or ""),
                            on_delete=str(on_del or ""),
                        )
                        for col, ref_tbl, ref_col, on_upd, on_del in cur.fetchall()
                    ]
            except Exception as exc:
                self._rollback_quietly()
                raise DatabaseError(str(exc)) from exc

    def get_ddl(self, schema: str, table: str) -> str:
        with self._lock:
            conn = self._require_conn()
            qualified = qualify_table(schema, table, self.dialect)
            try:
                with conn.cursor() as cur:
                    cur.execute(f"SHOW CREATE TABLE {qualified}")
                    row = cur.fetchone()
                    if not row or len(row) < 2:
                        return f"-- No DDL available for {qualified}"
                    return str(row[1]).strip() + ";"
            except Exception as exc:
                self._rollback_quietly()
                raise DatabaseError(str(exc)) from exc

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
                            "SELECT COLUMN_NAME FROM information_schema.COLUMNS "
                            "WHERE TABLE_SCHEMA = %s AND TABLE_NAME = %s",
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
                    columns = [str(d[0]) for d in (cur.description or [])]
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
                        columns = [str(d[0]) for d in cur.description]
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
