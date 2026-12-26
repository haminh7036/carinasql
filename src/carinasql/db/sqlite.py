# Copyright (C) 2026 Minh Ha
# SPDX-License-Identifier: GPL-3.0-or-later
"""SQLite database driver using stdlib sqlite3."""

from __future__ import annotations

import sqlite3
from dataclasses import replace
from pathlib import Path
from typing import Any

from carinasql.db.base import (
    ColumnInfo,
    DatabaseDriver,
    DatabaseError,
    ForeignKeyInfo,
    IndexInfo,
    SchemaObject,
    TableObject,
    TransactionState,
)
from carinasql.sql_utils import quote_ident


class SQLiteDriver(DatabaseDriver):
    dialect = "sqlite"

    def connect(self) -> None:
        with self._lock:
            target = self.profile.file_path or ":memory:"
            conn: sqlite3.Connection | None = None
            try:
                if target != ":memory:":
                    resolved = Path(target).expanduser()
                    if self.profile.read_only:
                        conn = sqlite3.connect(
                            f"{resolved.resolve().as_uri()}?mode=ro",
                            uri=True,
                            check_same_thread=False,
                        )
                    else:
                        conn = sqlite3.connect(str(resolved), check_same_thread=False)
                else:
                    conn = sqlite3.connect(target, check_same_thread=False)
                conn.execute("PRAGMA trusted_schema = OFF")
                conn.execute("PRAGMA foreign_keys = ON")
                if self.profile.read_only:
                    conn.execute("PRAGMA query_only = ON")
                self._conn = conn
            except sqlite3.Error as exc:
                if conn is not None:
                    try:
                        conn.close()
                    except sqlite3.Error:
                        pass
                raise DatabaseError(f"SQLite connection failed: {exc}") from exc

    def _begin_transaction(self, conn: Any) -> None:
        if not getattr(conn, "in_transaction", False):
            conn.execute("BEGIN")

    def _normalize_schema(self, schema: str) -> str:
        return schema or "main"

    def _commit_after_select(self, conn: Any) -> None:
        # Commit comment-prefixed DML or WITH ... RETURNING when SQLite opened a write txn.
        if conn.in_transaction:
            conn.commit()

    def transaction_state(self) -> TransactionState:
        if self._conn is None:
            return "idle"
        return "active" if bool(getattr(self._conn, "in_transaction", False)) else "idle"

    def clone_session(self) -> SQLiteDriver:
        target = self.profile.file_path or ":memory:"
        if target == ":memory:":
            # shortcut: :memory: SQLite shares one DB connection; file-backed SQLite isolates sessions.
            return self
        driver = SQLiteDriver(replace(self.profile))
        driver.connect()
        return driver

    def _is_cancel_error(self, exc: Exception) -> bool:
        return super()._is_cancel_error(exc) or (
            isinstance(exc, sqlite3.OperationalError) and "interrupted" in str(exc).lower()
        )

    def cancel_query(self) -> bool:
        self._cancel_requested.set()
        conn = self._conn
        if conn is None:
            return False
        try:
            conn.interrupt()
            return True
        except sqlite3.Error:
            return False

    def _valid_column_names(self, cur: Any, schema: str, table: str) -> set[str]:
        q_schema = quote_ident(schema, self.dialect)
        q_table = quote_ident(table, self.dialect)
        rows = cur.execute(f"PRAGMA {q_schema}.table_xinfo({q_table})").fetchall()
        # Exclude internal hidden columns (1); retain normal (0) and generated columns (2/3).
        return {str(r[1]) for r in rows if int(r[6]) != 1}

    def list_schemas(self) -> list[str]:
        with self._lock:
            conn = self._require_conn()
            try:
                rows = conn.execute("PRAGMA database_list").fetchall()
                return [str(r[1]) for r in rows] or ["main"]
            except sqlite3.Error as exc:
                raise DatabaseError(str(exc)) from exc

    def connection_summary(self) -> str:
        objs = self.list_objects("main")
        target = self.profile.file_path or ":memory:"
        return f"Connected: {target} ({len(objs)} objects)"

    def list_objects(self, schema: str) -> list[TableObject]:
        norm_schema = self._normalize_schema(schema)
        with self._lock:
            conn = self._require_conn()
            q_schema = quote_ident(norm_schema, self.dialect)
            try:
                rows = conn.execute(
                    f"SELECT name, type FROM {q_schema}.sqlite_master "
                    "WHERE type IN ('table', 'view') AND name NOT LIKE 'sqlite_%' "
                    "ORDER BY type, name"
                ).fetchall()
                return [
                    TableObject(
                        schema=norm_schema,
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
            q_schema = quote_ident(self._normalize_schema(schema), self.dialect)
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
            q_schema = quote_ident(self._normalize_schema(schema), self.dialect)
            q_table = quote_ident(table, self.dialect)
            try:
                idx_rows = conn.execute(f"PRAGMA {q_schema}.index_list({q_table})").fetchall()
                indexes: list[IndexInfo] = []
                for idx in idx_rows:
                    idx_name = str(idx[1])
                    is_unique = bool(idx[2])
                    q_idx = quote_ident(idx_name, self.dialect)
                    col_rows = conn.execute(f"PRAGMA {q_schema}.index_info({q_idx})").fetchall()
                    cols = [
                        str(c[2]) for c in sorted(col_rows, key=lambda r: r[0]) if c[2] is not None
                    ]
                    indexes.append(IndexInfo(name=idx_name, unique=is_unique, columns=cols))
                return indexes
            except sqlite3.Error as exc:
                raise DatabaseError(str(exc)) from exc

    def get_foreign_keys(self, schema: str, table: str) -> list[ForeignKeyInfo]:
        with self._lock:
            conn = self._require_conn()
            q_schema = quote_ident(self._normalize_schema(schema), self.dialect)
            q_table = quote_ident(table, self.dialect)
            try:
                norm_schema = self._normalize_schema(schema)
                rows = conn.execute(f"PRAGMA {q_schema}.foreign_key_list({q_table})").fetchall()
                return [
                    ForeignKeyInfo(
                        column=str(row[3]),
                        ref_table=str(row[2]),
                        ref_column=str(row[4] or ""),
                        on_update=str(row[5] or ""),
                        on_delete=str(row[6] or ""),
                        ref_schema=norm_schema,
                    )
                    for row in rows
                ]
            except sqlite3.Error as exc:
                raise DatabaseError(str(exc)) from exc

    def get_ddl(self, schema: str, table: str) -> str:
        norm_schema = self._normalize_schema(schema)
        with self._lock:
            conn = self._require_conn()
            q_schema = quote_ident(norm_schema, self.dialect)
            try:
                row = conn.execute(
                    f"SELECT sql FROM {q_schema}.sqlite_master "
                    "WHERE type IN ('table', 'view') AND name = ?",
                    (table,),
                ).fetchone()
                if not row or not row[0]:
                    return f"-- No DDL available for {norm_schema}.{table}"
                return str(row[0]).strip() + ";"
            except sqlite3.Error as exc:
                raise DatabaseError(str(exc)) from exc

    def list_extended_objects(self, schema: str) -> list[SchemaObject]:
        norm_schema = self._normalize_schema(schema)
        with self._lock:
            conn = self._require_conn()
            q_schema = quote_ident(norm_schema, self.dialect)
            try:
                rows = conn.execute(
                    f"SELECT name, tbl_name FROM {q_schema}.sqlite_master "
                    "WHERE type = 'trigger' AND name NOT LIKE 'sqlite_%' "
                    "ORDER BY name"
                ).fetchall()
                return [
                    SchemaObject(
                        schema=norm_schema,
                        name=str(name),
                        object_type="trigger",
                        table_name=str(tbl or ""),
                    )
                    for name, tbl in rows
                ]
            except sqlite3.Error as exc:
                raise DatabaseError(str(exc)) from exc

    def get_object_ddl(self, obj: SchemaObject) -> str:
        if obj.object_type != "trigger":
            return super().get_object_ddl(obj)
        norm_schema = self._normalize_schema(obj.schema)
        with self._lock:
            conn = self._require_conn()
            q_schema = quote_ident(norm_schema, self.dialect)
            try:
                row = conn.execute(
                    f"SELECT sql FROM {q_schema}.sqlite_master "
                    "WHERE type = 'trigger' AND name = ?",
                    (obj.name,),
                ).fetchone()
                if not row or not row[0]:
                    return f"-- No DDL available for {norm_schema}.{obj.name}"
                return str(row[0]).strip() + ";"
            except sqlite3.Error as exc:
                raise DatabaseError(str(exc)) from exc
