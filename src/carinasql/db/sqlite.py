"""SQLite database driver using stdlib sqlite3."""

from __future__ import annotations

import sqlite3
import threading
import time
from pathlib import Path
from typing import Any

from carinasql.config import ConnectionProfile
from carinasql.db.base import (
    ColumnInfo,
    DatabaseDriver,
    DatabaseError,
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


class SQLiteDriver(DatabaseDriver):
    dialect = "sqlite"

    def __init__(self, profile: ConnectionProfile) -> None:
        super().__init__(profile)
        self._conn: sqlite3.Connection | None = None
        self._lock = threading.Lock()

    def connect(self) -> None:
        with self._lock:
            target = self.profile.file_path or ":memory:"
            if target != ":memory:":
                target = str(Path(target).expanduser())
            try:
                conn = sqlite3.connect(target, check_same_thread=False)
                conn.execute("PRAGMA foreign_keys = ON")
                self._conn = conn
            except sqlite3.Error as exc:
                raise DatabaseError(f"SQLite connection failed: {exc}") from exc

    def close(self) -> None:
        with self._lock:
            if self._conn is not None:
                try:
                    self._conn.close()
                finally:
                    self._conn = None

    def is_connected(self) -> bool:
        return self._conn is not None

    def _require_conn(self) -> sqlite3.Connection:
        if self._conn is None:
            raise DatabaseError("Database is not connected.")
        return self._conn

    def list_schemas(self) -> list[str]:
        with self._lock:
            conn = self._require_conn()
            try:
                rows = conn.execute("PRAGMA database_list").fetchall()
                return [str(r[1]) for r in rows] or ["main"]
            except sqlite3.Error as exc:
                raise DatabaseError(str(exc)) from exc

    def list_objects(self, schema: str) -> list[TableObject]:
        with self._lock:
            conn = self._require_conn()
            q_schema = quote_ident(schema or "main", self.dialect)
            try:
                rows = conn.execute(
                    f"SELECT name, type FROM {q_schema}.sqlite_master "
                    "WHERE type IN ('table', 'view') AND name NOT LIKE 'sqlite_%' "
                    "ORDER BY type, name"
                ).fetchall()
                return [
                    TableObject(
                        schema=schema or "main",
                        name=str(name),
                        object_type="view" if obj_type == "view" else "table",
                    )
                    for name, obj_type in rows
                ]
            except sqlite3.Error as exc:
                raise DatabaseError(str(exc)) from exc

    def get_columns(self, schema: str, table: str) -> list[ColumnInfo]:
        with self._lock:
            conn = self._require_conn()
            q_schema = quote_ident(schema or "main", self.dialect)
            q_table = quote_ident(table, self.dialect)
            try:
                rows = conn.execute(f"PRAGMA {q_schema}.table_info({q_table})").fetchall()
                return [
                    ColumnInfo(
                        name=str(row[1]),
                        data_type=str(row[2] or "ANY"),
                        nullable=not bool(row[3]),
                        default=None if row[4] is None else str(row[4]),
                        is_primary_key=int(row[5]) > 0,
                    )
                    for row in rows
                ]
            except sqlite3.Error as exc:
                raise DatabaseError(str(exc)) from exc

    def get_indexes(self, schema: str, table: str) -> list[IndexInfo]:
        with self._lock:
            conn = self._require_conn()
            q_schema = quote_ident(schema or "main", self.dialect)
            q_table = quote_ident(table, self.dialect)
            try:
                idx_rows = conn.execute(f"PRAGMA {q_schema}.index_list({q_table})").fetchall()
                indexes: list[IndexInfo] = []
                for idx in idx_rows:
                    idx_name = str(idx[1])
                    is_unique = bool(idx[2])
                    q_idx = quote_ident(idx_name, self.dialect)
                    col_rows = conn.execute(f"PRAGMA {q_schema}.index_info({q_idx})").fetchall()
                    cols = [str(c[2]) for c in sorted(col_rows, key=lambda r: r[0]) if c[2] is not None]
                    indexes.append(IndexInfo(name=idx_name, unique=is_unique, columns=cols))
                return indexes
            except sqlite3.Error as exc:
                raise DatabaseError(str(exc)) from exc

    def get_foreign_keys(self, schema: str, table: str) -> list[ForeignKeyInfo]:
        with self._lock:
            conn = self._require_conn()
            q_schema = quote_ident(schema or "main", self.dialect)
            q_table = quote_ident(table, self.dialect)
            try:
                rows = conn.execute(f"PRAGMA {q_schema}.foreign_key_list({q_table})").fetchall()
                return [
                    ForeignKeyInfo(
                        column=str(row[3]),
                        ref_table=str(row[2]),
                        ref_column=str(row[4] or ""),
                        on_update=str(row[5] or ""),
                        on_delete=str(row[6] or ""),
                    )
                    for row in rows
                ]
            except sqlite3.Error as exc:
                raise DatabaseError(str(exc)) from exc

    def get_ddl(self, schema: str, table: str) -> str:
        with self._lock:
            conn = self._require_conn()
            q_schema = quote_ident(schema or "main", self.dialect)
            try:
                row = conn.execute(
                    f"SELECT sql FROM {q_schema}.sqlite_master WHERE name = ?",
                    (table,),
                ).fetchone()
                if not row or not row[0]:
                    return f"-- No DDL available for {schema}.{table}"
                return str(row[0]).strip() + ";"
            except sqlite3.Error as exc:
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
        with self._lock:
            conn = self._require_conn()
            page = max(1, page)
            page_size = max(1, page_size)
            q_schema = quote_ident(schema or "main", self.dialect)
            q_table_only = quote_ident(table, self.dialect)
            qualified = qualify_table(schema or "main", table, self.dialect)

            where_sql = f" WHERE {where.strip()}" if where.strip() else ""
            order_sql = ""
            try:
                if sort_col:
                    col_rows = conn.execute(
                        f"PRAGMA {q_schema}.table_info({q_table_only})"
                    ).fetchall()
                    valid_cols = {str(r[1]) for r in col_rows}
                    if sort_col not in valid_cols:
                        raise DatabaseError(f"Unknown column for sorting: {sort_col!r}")
                    direction = "DESC" if sort_dir.upper() == "DESC" else "ASC"
                    order_sql = f" ORDER BY {quote_ident(sort_col, self.dialect)} {direction}"

                start = time.perf_counter()
                count_row = conn.execute(f"SELECT COUNT(*) FROM {qualified}{where_sql}").fetchone()
                total_rows = int(count_row[0]) if count_row else 0

                offset = (page - 1) * page_size
                select_sql = f"SELECT * FROM {qualified}{where_sql}{order_sql} LIMIT ? OFFSET ?"
                cur = conn.execute(select_sql, (page_size, offset))
                columns = [str(d[0]) for d in (cur.description or [])]
                rows = [tuple(r) for r in cur.fetchall()]
                elapsed_ms = (time.perf_counter() - start) * 1000.0
                display_sql = f"SELECT * FROM {qualified}{where_sql}{order_sql} LIMIT {page_size} OFFSET {offset}"
                return PageResult(
                    columns=columns,
                    rows=rows,
                    total_rows=total_rows,
                    page=page,
                    page_size=page_size,
                    elapsed_ms=elapsed_ms,
                    executed_sql=display_sql,
                )
            except sqlite3.Error as exc:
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
            self.dialect, schema or "main", table, column, new_value, pk_values
        )
        with self._lock:
            conn = self._require_conn()
            try:
                cur = conn.execute(sql, params)
                conn.commit()
                return int(cur.rowcount)
            except sqlite3.Error as exc:
                conn.rollback()
                raise DatabaseError(str(exc)) from exc

    def delete_row(
        self,
        schema: str,
        table: str,
        pk_values: dict[str, Any],
    ) -> int:
        sql, params, _ = build_delete_statement(
            self.dialect, schema or "main", table, pk_values
        )
        with self._lock:
            conn = self._require_conn()
            try:
                cur = conn.execute(sql, params)
                conn.commit()
                return int(cur.rowcount)
            except sqlite3.Error as exc:
                conn.rollback()
                raise DatabaseError(str(exc)) from exc

    def execute_query(self, sql: str) -> QueryResult:
        statement = sql.strip()
        if not statement:
            return QueryResult([], [], 0, 0.0, "Empty query.", False)
        with self._lock:
            conn = self._require_conn()
            start = time.perf_counter()
            try:
                cur = conn.execute(statement)
                if cur.description is not None:
                    columns = [str(d[0]) for d in cur.description]
                    rows = [tuple(r) for r in cur.fetchall()]
                    if statement.upper().startswith(("INSERT", "UPDATE", "DELETE")):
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
                conn.commit()
                affected = cur.rowcount if cur.rowcount >= 0 else 0
                elapsed_ms = (time.perf_counter() - start) * 1000.0
                return QueryResult(
                    columns=[],
                    rows=[],
                    row_count=affected,
                    elapsed_ms=elapsed_ms,
                    message=f"Affected {affected} rows in {elapsed_ms:.1f} ms",
                    is_tabular=False,
                )
            except sqlite3.Error as exc:
                try:
                    conn.rollback()
                except sqlite3.Error:
                    pass
                raise DatabaseError(str(exc)) from exc
