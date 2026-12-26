# Copyright (C) 2026 Minh Ha
# SPDX-License-Identifier: GPL-3.0-or-later
"""Abstract database driver interface and shared metadata models."""

from __future__ import annotations

import csv
import io
import re
import threading
import time
from abc import ABC, abstractmethod
from collections.abc import Callable, Iterable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

from carinasql.config import ConnectionProfile
from carinasql.sql_script import (
    DDL_STATEMENT_RE,
    iter_sql_statements,
    split_sql_statements,
    strip_leading_comments,
    validate_where_clause,
)
from carinasql.sql_utils import (
    build_batch_insert_statement,
    build_delete_statement,
    build_insert_statement,
    build_row_update_statement,
    qualify_table,
    quote_ident,
)

DEFAULT_QUERY_ROW_LIMIT = 1000
TransactionState = Literal["idle", "active", "aborted"]
_TXN_END_RE = re.compile(r"^(?:COMMIT\b|END\b|ROLLBACK\b(?!\s+TO\b))", re.IGNORECASE)
_NO_EXPLICIT_BEGIN_RE = re.compile(r"^(?:BEGIN\b|PRAGMA\b|VACUUM\b)", re.IGNORECASE)
_ABORTED_TXN_HINT = (
    "\nTransaction is aborted — run ROLLBACK (Alt+R or Rollback) to recover."
)


class DatabaseError(Exception):
    """Normalized database error raised by drivers."""


class QueryCancelledError(DatabaseError):
    """Raised when an active query is cancelled by the user."""


class DriverNotInstalledError(DatabaseError):
    """Raised when an optional database driver package is missing."""


@dataclass(slots=True)
class ColumnInfo:
    name: str
    data_type: str
    nullable: bool
    default: str | None
    is_primary_key: bool


@dataclass(slots=True)
class IndexInfo:
    name: str
    unique: bool
    columns: list[str]


@dataclass(slots=True)
class ForeignKeyInfo:
    column: str
    ref_table: str
    ref_column: str
    on_update: str
    on_delete: str
    ref_schema: str = ""
    constraint_name: str = ""


ExtendedObjectType = Literal[
    "materialized_view",
    "trigger",
    "function",
    "procedure",
    "sequence",
]


@dataclass(slots=True)
class TableObject:
    schema: str
    name: str
    object_type: Literal["table", "view"]


@dataclass(slots=True)
class SchemaObject:
    schema: str
    name: str
    object_type: ExtendedObjectType
    table_name: str = ""
    signature: str = ""
    specific_name: str = ""


@dataclass(slots=True)
class SessionInfo:
    pid: int
    user: str
    database: str
    state: str
    duration: str
    query: str
    client_addr: str = ""
    is_current: bool = False


@dataclass(slots=True)
class PageResult:
    columns: list[str]
    rows: list[tuple[Any, ...]]
    total_rows: int
    page: int
    page_size: int
    elapsed_ms: float


@dataclass(slots=True)
class ResultSet:
    columns: list[str]
    rows: list[tuple[Any, ...]]
    row_count: int
    statement_index: int
    label: str = ""
    truncated: bool = False
    statement_sql: str = ""


@dataclass(slots=True)
class QueryResult:
    columns: list[str]
    rows: list[tuple[Any, ...]]
    row_count: int
    elapsed_ms: float
    message: str
    is_tabular: bool
    result_sets: list[ResultSet] = field(default_factory=list)
    truncated: bool = False
    transaction_state: TransactionState = "idle"


@dataclass(slots=True)
class ImportResult:
    rows_inserted: int
    batches_executed: int
    elapsed_ms: float


@dataclass(slots=True)
class ScriptResult:
    statements_executed: int
    rows_affected: int
    elapsed_ms: float
    has_ddl: bool = False


class DatabaseDriver(ABC):
    """Interface and shared query/mutation logic for SQL backend drivers."""

    dialect: str
    supports_multi_database: bool = False
    supports_sessions: bool = False

    def __init__(self, profile: ConnectionProfile) -> None:
        self.profile = profile
        self._conn: Any = None
        self._lock = threading.Lock()
        self._cancel_requested = threading.Event()
        self._tunnel: Any = None
        self._owns_tunnel = False
        self._effective_host = ""
        self._effective_port = 0
        self._manual_txn_active = False

    def _resolve_connect_target(self, default_port: int) -> tuple[str, int]:
        if self._tunnel is not None and self._tunnel.is_running:
            host, port = self._tunnel.local_address
            self._effective_host = host
            self._effective_port = port
            return host, port
        if self.profile.uses_ssh_tunnel:
            from carinasql.ssh import create_ssh_tunnel

            tunnel = create_ssh_tunnel(self.profile, default_remote_port=default_port)
            host, port = tunnel.start()
            self._tunnel = tunnel
            self._owns_tunnel = True
            self._effective_host = host
            self._effective_port = port
            return host, port
        host = self.profile.host or "127.0.0.1"
        port = self.profile.port or default_port
        self._effective_host = host
        self._effective_port = port
        return host, port

    def _close_owned_tunnel(self) -> None:
        if self._owns_tunnel and self._tunnel is not None:
            try:
                self._tunnel.close()
            finally:
                self._tunnel = None
                self._owns_tunnel = False
        self._effective_host = ""
        self._effective_port = 0
        self._manual_txn_active = False

    def adopt_tunnel(self, other: DatabaseDriver) -> None:
        """Transfer ownership of a shared SSH tunnel from another driver."""
        if other._owns_tunnel and other._tunnel is not None and self._tunnel is other._tunnel:
            self._owns_tunnel = True
            other._owns_tunnel = False

    @abstractmethod
    def connect(self) -> None:
        """Open connection to the database."""

    def close(self) -> None:
        """Close the active connection and any owned SSH tunnel."""
        with self._lock:
            try:
                if self._conn is not None:
                    try:
                        self._conn.close()
                    finally:
                        self._conn = None
            finally:
                self._manual_txn_active = False
                self._close_owned_tunnel()

    def _conn_is_open(self) -> bool:
        return self._conn is not None

    def is_connected(self) -> bool:
        """Return True if the connection is open."""
        return self._conn_is_open()

    def transaction_state(self) -> TransactionState:
        """Return the active transaction state ('idle', 'active', or 'aborted')."""
        if not self._conn_is_open():
            return "idle"
        return "active" if self._manual_txn_active else "idle"

    def commit_transaction(self) -> None:
        """Commit the open manual transaction."""
        with self._lock:
            conn = self._require_conn()
            if self.transaction_state() == "aborted":
                raise DatabaseError(
                    "Current transaction is aborted; roll back before committing."
                )
            try:
                conn.commit()
                self._manual_txn_active = False
            except Exception as exc:
                raise DatabaseError(str(exc)) from exc

    def rollback_transaction(self) -> None:
        """Roll back the open manual transaction."""
        with self._lock:
            conn = self._require_conn()
            try:
                conn.rollback()
                self._manual_txn_active = False
            except Exception as exc:
                raise DatabaseError(str(exc)) from exc

    def clone_session(self) -> DatabaseDriver:
        """Open a dedicated session driver for manual transactions when supported."""
        return self

    def _require_conn(self) -> Any:
        if not self._conn_is_open():
            raise DatabaseError("Database is not connected.")
        return self._conn

    def _require_writable(self) -> None:
        if self.profile.read_only:
            raise DatabaseError("Connection is read-only.")

    def _rollback_quietly(self) -> None:
        if self._conn is not None:
            try:
                self._conn.rollback()
            except Exception:
                pass

    @contextmanager
    def _cursor(self, conn: Any) -> Iterator[Any]:
        cur = conn.cursor()
        try:
            yield cur
        finally:
            cur.close()

    @contextmanager
    def _stream_cursor(
        self,
        conn: Any,
        *,
        sql: str = "",
        batch_size: int = 1000,
    ) -> Iterator[Any]:
        with self._cursor(conn) as cur:
            yield cur

    @contextmanager
    def _locked_read(self) -> Iterator[Any]:
        with self._lock:
            conn = self._require_conn()
            try:
                with self._cursor(conn) as cur:
                    yield cur
                self._commit_after_select(conn)
            except DatabaseError:
                self._rollback_quietly()
                raise
            except Exception as exc:
                self._rollback_quietly()
                raise DatabaseError(str(exc)) from exc

    def _begin_transaction(self, conn: Any) -> None:
        return None

    def _normalize_schema(self, schema: str) -> str:
        return schema

    def _desc_name(self, desc: Any) -> str:
        return str(desc[0])

    def _commit_after_select(self, conn: Any) -> None:
        conn.commit()

    @abstractmethod
    def _valid_column_names(self, cur: Any, schema: str, table: str) -> set[str]:
        """Return valid column names for sort-column validation."""

    @abstractmethod
    def list_schemas(self) -> list[str]:
        """List available schemas/databases."""

    @abstractmethod
    def list_objects(self, schema: str) -> list[TableObject]:
        """List tables and views in the given schema."""

    @abstractmethod
    def get_columns(self, schema: str, table: str) -> list[ColumnInfo]:
        """Return column metadata including primary key markers."""

    @abstractmethod
    def get_indexes(self, schema: str, table: str) -> list[IndexInfo]:
        """Return index metadata for the given table."""

    @abstractmethod
    def get_foreign_keys(self, schema: str, table: str) -> list[ForeignKeyInfo]:
        """Return foreign key metadata for the given table."""

    @abstractmethod
    def get_ddl(self, schema: str, table: str) -> str:
        """Return CREATE statement DDL for the given table or view."""

    def list_extended_objects(self, schema: str) -> list[SchemaObject]:
        """List dialect-supported routines, triggers, materialized views, and sequences."""
        return []

    def get_object_ddl(self, obj: SchemaObject) -> str:
        """Return read-only DDL/definition text for an extended schema object."""
        qualified = qualify_table(self._normalize_schema(obj.schema), obj.name, self.dialect)
        return f"-- No DDL available for {qualified}"

    def list_sessions(self) -> list[SessionInfo]:
        """Return active client sessions/processes when supported by the dialect."""
        raise DatabaseError(f"Active sessions are not supported for {self.dialect}.")

    def cancel_session(self, pid: int, *, terminate: bool = False) -> str:
        """Cancel a running query or terminate a backend session by ID."""
        raise DatabaseError(f"Session cancellation is not supported for {self.dialect}.")

    def list_all_columns(self, schema: str) -> dict[str, list[str]]:
        """Return mapping of object name -> ordered column names for a schema."""
        result: dict[str, list[str]] = {}
        for obj in self.list_objects(schema):
            result[obj.name] = [c.name for c in self.get_columns(schema, obj.name)]
        return result

    def list_all_foreign_keys(self, schema: str) -> dict[str, list[ForeignKeyInfo]]:
        """Return mapping of table name -> foreign keys for a schema."""
        result: dict[str, list[ForeignKeyInfo]] = {}
        for obj in self.list_objects(schema):
            if obj.object_type != "table":
                continue
            fks = self.get_foreign_keys(schema, obj.name)
            if fks:
                result[obj.name] = fks
        return result

    def list_databases(self) -> list[str]:
        """Return selectable databases on the server when supported."""
        return []

    def current_database(self) -> str:
        """Return the active database name for this connection."""
        return self.profile.database

    def open_database(self, database: str) -> DatabaseDriver:
        """Open a sibling connection to another database on the same server."""
        raise DatabaseError(f"Opening multiple databases is not supported for {self.dialect}.")

    def connection_summary(self) -> str:
        """Return a short human-readable summary of the open connection."""
        return "Connection succeeded."

    def fetch_page(
        self,
        schema: str,
        table: str,
        page: int = 1,
        page_size: int = 100,
        where: str = "",
        sort_col: str | None = None,
        sort_dir: str = "ASC",
        cached_total: int | None = None,
    ) -> PageResult:
        """Fetch a paginated slice of rows from a table or view."""
        page = max(1, int(page))
        page_size = max(1, int(page_size))
        norm_schema = self._normalize_schema(schema)
        qualified = qualify_table(norm_schema, table, self.dialect)
        try:
            cleaned_where = validate_where_clause(where, self.dialect)
        except ValueError as exc:
            raise DatabaseError(str(exc)) from exc
        where_sql = f" WHERE ({cleaned_where}\n)" if cleaned_where else ""
        order_sql = ""

        with self._lock:
            conn = self._require_conn()
            try:
                with self._cursor(conn) as cur:
                    if sort_col:
                        if sort_col not in self._valid_column_names(cur, norm_schema, table):
                            raise DatabaseError(f"Unknown column for sorting: {sort_col!r}")
                        direction = "DESC" if sort_dir.upper() == "DESC" else "ASC"
                        order_sql = f" ORDER BY {quote_ident(sort_col, self.dialect)} {direction}"

                    start = time.perf_counter()
                    if cached_total is not None:
                        total_rows = max(0, cached_total)
                    else:
                        cur.execute(f"SELECT COUNT(*) FROM {qualified}{where_sql}")
                        count_row = cur.fetchone()
                        total_rows = int(count_row[0]) if count_row else 0

                    offset = (page - 1) * page_size
                    # Interpolate validated ints directly so '%' in WHERE/identifiers is not parsed.
                    cur.execute(
                        f"SELECT * FROM {qualified}{where_sql}{order_sql} "
                        f"LIMIT {page_size} OFFSET {offset}"
                    )
                    columns = [self._desc_name(d) for d in (cur.description or [])]
                    rows = [tuple(r) for r in cur.fetchall()]
                    self._commit_after_select(conn)
                    elapsed_ms = (time.perf_counter() - start) * 1000.0
                    return PageResult(
                        columns=columns,
                        rows=rows,
                        total_rows=total_rows,
                        page=page,
                        page_size=page_size,
                        elapsed_ms=elapsed_ms,
                    )
            except DatabaseError:
                self._rollback_quietly()
                raise
            except Exception as exc:
                self._rollback_quietly()
                raise DatabaseError(str(exc)) from exc

    def _run_write(self, sql: str, params: list[Any]) -> int:
        with self._lock:
            conn = self._require_conn()
            try:
                with self._cursor(conn) as cur:
                    cur.execute(sql, params)
                    affected = cur.rowcount if cur.rowcount >= 0 else 0
                conn.commit()
                return int(affected)
            except Exception as exc:
                self._rollback_quietly()
                raise DatabaseError(str(exc)) from exc

    def insert_row(
        self,
        schema: str,
        table: str,
        values: dict[str, Any],
    ) -> int:
        """Insert a single row into a table."""
        self._require_writable()
        sql, params, _ = build_insert_statement(
            self.dialect, self._normalize_schema(schema), table, values
        )
        return self._run_write(sql, params)

    def execute_ddl(self, sql: str, *, autocommit: bool = False) -> None:
        """Execute a single DDL statement under the driver lock."""
        self._require_writable()
        with self._lock:
            conn = self._require_conn()
            if autocommit:
                self._execute_autocommit(conn, sql)
                return
            try:
                with self._cursor(conn) as cur:
                    cur.execute(sql)
                conn.commit()
            except Exception as exc:
                self._rollback_quietly()
                raise DatabaseError(str(exc)) from exc

    def _execute_autocommit(self, conn: Any, sql: str) -> None:
        try:
            with self._cursor(conn) as cur:
                cur.execute(sql)
            conn.commit()
        except Exception as exc:
            self._rollback_quietly()
            raise DatabaseError(str(exc)) from exc

    def apply_staged_changes(
        self,
        schema: str,
        table: str,
        updates: list[tuple[dict[str, Any], dict[str, Any]]],
        deletes: list[dict[str, Any]],
    ) -> int:
        """Apply staged UPDATE and DELETE statements atomically in one transaction."""
        self._require_writable()
        norm_schema = self._normalize_schema(schema)
        statements: list[tuple[str, list[Any]]] = []
        for col_updates, pk_values in updates:
            sql, params, _ = build_row_update_statement(
                self.dialect, norm_schema, table, col_updates, pk_values
            )
            statements.append((sql, params))
        for pk_values in deletes:
            sql, params, _ = build_delete_statement(
                self.dialect, norm_schema, table, pk_values
            )
            statements.append((sql, params))
        if not statements:
            return 0

        with self._lock:
            conn = self._require_conn()
            total_affected = 0
            try:
                for idx, (sql, params) in enumerate(statements, start=1):
                    try:
                        with self._cursor(conn) as cur:
                            cur.execute(sql, params)
                            total_affected += int(cur.rowcount) if cur.rowcount >= 0 else 0
                    except Exception as exc:
                        self._rollback_quietly()
                        if len(statements) == 1:
                            raise DatabaseError(str(exc)) from exc
                        raise DatabaseError(
                            f"Statement {idx}/{len(statements)}: {exc}"
                        ) from exc
                conn.commit()
                return total_affected
            except DatabaseError:
                raise
            except Exception as exc:
                self._rollback_quietly()
                raise DatabaseError(str(exc)) from exc

    def _is_cancel_error(self, exc: Exception) -> bool:
        return self._cancel_requested.is_set()

    def cancel_query(self) -> bool:
        """Request cancellation of the active query without acquiring _lock."""
        self._cancel_requested.set()
        return False

    def export_rows(
        self,
        schema: str,
        table: str,
        writer: Callable[[list[str], Iterator[tuple[Any, ...]]], int],
        *,
        where: str = "",
        sort_col: str | None = None,
        sort_dir: str = "ASC",
        batch_size: int = 1000,
    ) -> int:
        """Stream all matching rows from a table or view into writer."""
        batch_size = max(1, batch_size)
        norm_schema = self._normalize_schema(schema)
        qualified = qualify_table(norm_schema, table, self.dialect)
        try:
            cleaned_where = validate_where_clause(where, self.dialect)
        except ValueError as exc:
            raise DatabaseError(str(exc)) from exc
        where_sql = f" WHERE ({cleaned_where}\n)" if cleaned_where else ""
        order_sql = ""

        with self._lock:
            conn = self._require_conn()
            try:
                if sort_col:
                    with self._cursor(conn) as meta_cur:
                        if sort_col not in self._valid_column_names(meta_cur, norm_schema, table):
                            raise DatabaseError(f"Unknown column for sorting: {sort_col!r}")
                    direction = "DESC" if sort_dir.upper() == "DESC" else "ASC"
                    order_sql = f" ORDER BY {quote_ident(sort_col, self.dialect)} {direction}"
                select_sql = f"SELECT * FROM {qualified}{where_sql}{order_sql}"
                with self._stream_cursor(conn, sql=select_sql, batch_size=batch_size) as cur:
                    cur.execute(select_sql)
                    columns = [self._desc_name(d) for d in (cur.description or [])]

                    def _iter_rows() -> Iterator[tuple[Any, ...]]:
                        while True:
                            batch = cur.fetchmany(batch_size)
                            if not batch:
                                break
                            for row in batch:
                                yield tuple(row)

                    count = writer(columns, _iter_rows())
                self._commit_after_select(conn)
                return count
            except (OSError, DatabaseError):
                self._rollback_quietly()
                raise
            except Exception as exc:
                self._rollback_quietly()
                raise DatabaseError(str(exc)) from exc

    def export_query(
        self,
        sql: str,
        writer: Callable[[list[str], Iterator[tuple[Any, ...]]], int],
        *,
        batch_size: int = 1000,
        autocommit: bool = True,
    ) -> int:
        """Stream all rows returned by a single SQL query into writer."""
        batch_size = max(1, batch_size)
        self._cancel_requested.clear()
        with self._lock:
            conn = self._require_conn()
            try:
                if self._cancel_requested.is_set():
                    raise QueryCancelledError("Export cancelled.")
                with self._stream_cursor(conn, sql=sql, batch_size=batch_size) as cur:
                    cur.execute(sql)
                    if cur.description is None:
                        raise DatabaseError("Query did not return tabular rows.")
                    columns = [self._desc_name(d) for d in cur.description]

                    def _iter_rows() -> Iterator[tuple[Any, ...]]:
                        while True:
                            if self._cancel_requested.is_set():
                                raise QueryCancelledError("Export cancelled.")
                            batch = cur.fetchmany(batch_size)
                            if not batch:
                                break
                            for row in batch:
                                yield tuple(row)

                    count = writer(columns, _iter_rows())
                if autocommit:
                    self._commit_after_select(conn)
                else:
                    self._manual_txn_active = True
                return count
            except QueryCancelledError:
                if autocommit:
                    self._rollback_quietly()
                raise
            except (OSError, DatabaseError):
                if autocommit:
                    self._rollback_quietly()
                raise
            except Exception as exc:
                if autocommit:
                    self._rollback_quietly()
                if self._is_cancel_error(exc):
                    raise QueryCancelledError("Export cancelled.") from exc
                raise DatabaseError(str(exc)) from exc

    def _update_manual_txn_flag(self, statement: str) -> None:
        stripped = strip_leading_comments(statement, dialect=self.dialect)
        if _TXN_END_RE.match(stripped):
            self._manual_txn_active = False
        else:
            self._manual_txn_active = True

    @staticmethod
    def _format_query_message(
        stmt_count: int,
        result_sets: list[ResultSet],
        total_affected: int,
        elapsed_ms: float,
        effective_limit: int | None,
    ) -> str:
        any_truncated = any(rs.truncated for rs in result_sets)
        if not result_sets:
            if stmt_count == 1:
                return f"Affected {total_affected} rows in {elapsed_ms:.1f} ms"
            return f"{stmt_count} statements (affected {total_affected} rows) in {elapsed_ms:.1f} ms"
        if len(result_sets) == 1:
            first = result_sets[0]
            rows_label = (
                f"{first.row_count}+ rows (limit {effective_limit})"
                if first.truncated and effective_limit is not None
                else f"{first.row_count} rows"
            )
            if stmt_count == 1:
                return f"{rows_label} in {elapsed_ms:.1f} ms"
            return f"{stmt_count} statements ({rows_label}) in {elapsed_ms:.1f} ms"
        lim_suffix = f" (lim {effective_limit})" if any_truncated and effective_limit else ""
        if stmt_count == 1:
            return f"{len(result_sets)} result sets{lim_suffix} in {elapsed_ms:.1f} ms"
        return f"{stmt_count} stmts, {len(result_sets)} sets{lim_suffix} in {elapsed_ms:.1f} ms"

    def execute_query(
        self,
        sql: str,
        *,
        row_limit: int | None = DEFAULT_QUERY_ROW_LIMIT,
        autocommit: bool = True,
    ) -> QueryResult:
        """Execute one or more semicolon-separated SQL statements."""
        statements = [stmt for _, _, stmt in split_sql_statements(sql, dialect=self.dialect)]
        if not statements:
            return QueryResult(
                [], [], 0, 0.0, "Empty query.", False,
                transaction_state=self.transaction_state(),
            )
        effective_limit = row_limit if (row_limit is not None and row_limit > 0) else None
        self._cancel_requested.clear()
        with self._lock:
            conn = self._require_conn()
            start = time.perf_counter()
            result_sets: list[ResultSet] = []
            total_affected = 0
            try:
                for idx, statement in enumerate(statements, start=1):
                    if self._cancel_requested.is_set():
                        if autocommit:
                            self._rollback_quietly()
                        raise QueryCancelledError("Query cancelled.")
                    try:
                        with self._cursor(conn) as cur:
                            cur.execute(statement)
                            nextset = getattr(cur, "nextset", None)
                            while True:
                                if cur.description is not None:
                                    cols = [self._desc_name(d) for d in cur.description]
                                    if effective_limit is not None:
                                        fetched = cur.fetchmany(effective_limit + 1)
                                        rs_truncated = len(fetched) > effective_limit
                                        rows = [tuple(r) for r in fetched[:effective_limit]]
                                    else:
                                        rs_truncated = False
                                        rows = [tuple(r) for r in cur.fetchall()]
                                    result_sets.append(
                                        ResultSet(
                                            columns=cols,
                                            rows=rows,
                                            row_count=len(rows),
                                            statement_index=idx,
                                            label=f"Result {len(result_sets) + 1}",
                                            truncated=rs_truncated,
                                            statement_sql=statement,
                                        )
                                    )
                                else:
                                    affected = cur.rowcount if cur.rowcount >= 0 else 0
                                    total_affected += int(affected)
                                if nextset is None or not nextset():
                                    break
                        if not autocommit:
                            self._update_manual_txn_flag(statement)
                    except Exception as exc:
                        if autocommit:
                            self._rollback_quietly()
                        else:
                            self._manual_txn_active = True
                        if self._is_cancel_error(exc):
                            raise QueryCancelledError("Query cancelled.") from exc
                        msg = (
                            str(exc)
                            if len(statements) == 1
                            else f"Statement {idx}/{len(statements)}: {exc}"
                        )
                        if not autocommit and self.transaction_state() == "aborted":
                            msg += _ABORTED_TXN_HINT
                        raise DatabaseError(msg) from exc

                if self._cancel_requested.is_set():
                    if autocommit:
                        self._rollback_quietly()
                    raise QueryCancelledError("Query cancelled.")

                if autocommit:
                    if len(statements) > 1 or not result_sets:
                        conn.commit()
                    else:
                        self._commit_after_select(conn)

                txn_state = self.transaction_state()
                elapsed_ms = (time.perf_counter() - start) * 1000.0
                any_truncated = any(rs.truncated for rs in result_sets)
                message = self._format_query_message(
                    len(statements), result_sets, total_affected, elapsed_ms, effective_limit
                )

                if result_sets:
                    first = result_sets[0]
                    return QueryResult(
                        columns=first.columns,
                        rows=first.rows,
                        row_count=first.row_count,
                        elapsed_ms=elapsed_ms,
                        message=message,
                        is_tabular=True,
                        result_sets=result_sets,
                        truncated=any_truncated,
                        transaction_state=txn_state,
                    )
                return QueryResult(
                    columns=[],
                    rows=[],
                    row_count=total_affected,
                    elapsed_ms=elapsed_ms,
                    message=message,
                    is_tabular=False,
                    result_sets=[],
                    truncated=False,
                    transaction_state=txn_state,
                )
            except DatabaseError:
                raise
            except Exception as exc:
                if autocommit:
                    self._rollback_quietly()
                else:
                    self._manual_txn_active = True
                if self._is_cancel_error(exc):
                    raise QueryCancelledError("Query cancelled.") from exc
                msg = str(exc)
                if not autocommit and self.transaction_state() == "aborted":
                    msg += _ABORTED_TXN_HINT
                raise DatabaseError(msg) from exc

    def import_rows(
        self,
        schema: str,
        table: str,
        columns: list[str],
        rows: Iterable[tuple[int, tuple[Any, ...]]],
        *,
        batch_size: int = 500,
        on_progress: Callable[[int], None] | None = None,
    ) -> ImportResult:
        """Stream rows into a table in parameterized executemany batches inside one transaction."""
        self._require_writable()
        if not columns:
            raise DatabaseError("At least one target column is required for CSV import.")
        chunk_size = max(1, int(batch_size))
        sql, _ = build_batch_insert_statement(
            self.dialect, self._normalize_schema(schema), table, columns
        )

        self._cancel_requested.clear()
        with self._lock:
            conn = self._require_conn()
            start = time.perf_counter()
            rows_inserted = 0
            batches_executed = 0
            batch_params: list[tuple[Any, ...]] = []
            start_row = 0
            end_row = 0
            last_emit = 0.0

            def _flush_batch() -> None:
                nonlocal rows_inserted, batches_executed, batch_params, start_row, end_row
                nonlocal last_emit
                if not batch_params:
                    return
                if self._cancel_requested.is_set():
                    self._rollback_quietly()
                    raise QueryCancelledError("CSV import cancelled.")
                batch_idx = batches_executed + 1
                count = len(batch_params)
                first_r = start_row
                last_r = end_row
                try:
                    with self._cursor(conn) as cur:
                        cur.executemany(sql, batch_params)
                except Exception as exc:
                    self._rollback_quietly()
                    if self._is_cancel_error(exc):
                        raise QueryCancelledError("CSV import cancelled.") from exc
                    if count == 1:
                        raise DatabaseError(f"Row {first_r}: {exc}") from exc
                    raise DatabaseError(
                        f"Batch {batch_idx} (rows {first_r}-{last_r}): {exc}"
                    ) from exc
                rows_inserted += count
                batches_executed += 1
                batch_params = []
                start_row = 0
                end_row = 0
                if on_progress is not None:
                    now = time.monotonic()
                    if batches_executed == 1 or now - last_emit >= 0.1:
                        last_emit = now
                        on_progress(rows_inserted)

            try:
                for row_num, params in rows:
                    if not batch_params:
                        start_row = row_num
                    batch_params.append(params)
                    end_row = row_num
                    if len(batch_params) >= chunk_size:
                        _flush_batch()
                _flush_batch()
                if self._cancel_requested.is_set():
                    self._rollback_quietly()
                    raise QueryCancelledError("CSV import cancelled.")
                conn.commit()
                if on_progress is not None and rows_inserted > 0:
                    on_progress(rows_inserted)
                elapsed_ms = (time.perf_counter() - start) * 1000.0
                return ImportResult(
                    rows_inserted=rows_inserted,
                    batches_executed=batches_executed,
                    elapsed_ms=elapsed_ms,
                )
            except (QueryCancelledError, DatabaseError):
                raise
            except ValueError as exc:
                self._rollback_quietly()
                raise DatabaseError(str(exc)) from exc
            except (OSError, UnicodeDecodeError, csv.Error) as exc:
                self._rollback_quietly()
                raise DatabaseError(str(exc)) from exc
            except Exception as exc:
                self._rollback_quietly()
                if self._is_cancel_error(exc):
                    raise QueryCancelledError("CSV import cancelled.") from exc
                raise DatabaseError(str(exc)) from exc

    def execute_script(
        self,
        statements: Iterable[str],
        *,
        transactional: bool = True,
        on_progress: Callable[[int, int], None] | None = None,
    ) -> ScriptResult:
        """Execute a stream of SQL statements sequentially without buffering result rows."""
        self._require_writable()
        self._cancel_requested.clear()
        with self._lock:
            conn = self._require_conn()
            start = time.perf_counter()
            executed = 0
            total_affected = 0
            has_ddl = False
            current_idx = 0
            txn_started = False
            try:
                for idx, statement in enumerate(statements, start=1):
                    current_idx = idx
                    if self._cancel_requested.is_set():
                        if transactional:
                            self._rollback_quietly()
                        raise QueryCancelledError(f"Script cancelled before statement #{idx}.")
                    stripped = strip_leading_comments(statement, dialect=self.dialect)
                    if transactional and not txn_started:
                        if not _NO_EXPLICIT_BEGIN_RE.match(stripped):
                            self._begin_transaction(conn)
                        txn_started = True
                    if DDL_STATEMENT_RE.match(stripped):
                        has_ddl = True
                    try:
                        with self._cursor(conn) as cur:
                            cur.execute(statement)
                            nextset = getattr(cur, "nextset", None)
                            while True:
                                if cur.description is not None:
                                    while cur.fetchmany(1000):
                                        if self._cancel_requested.is_set():
                                            if transactional:
                                                self._rollback_quietly()
                                            raise QueryCancelledError(
                                                f"Script cancelled during statement #{idx}."
                                            )
                                else:
                                    affected = cur.rowcount if cur.rowcount >= 0 else 0
                                    total_affected += int(affected)
                                if nextset is None or not nextset():
                                    break
                        if not transactional:
                            conn.commit()
                    except QueryCancelledError:
                        raise
                    except Exception as exc:
                        self._rollback_quietly()
                        if self._is_cancel_error(exc):
                            raise QueryCancelledError(
                                f"Script cancelled at statement #{idx}."
                            ) from exc
                        snippet = " ".join(statement.split())[:80]
                        raise DatabaseError(
                            f"Statement #{idx}: {exc}\nSQL: {snippet}"
                        ) from exc
                    executed = idx
                    if on_progress is not None:
                        on_progress(executed, total_affected)

                if self._cancel_requested.is_set():
                    if transactional:
                        self._rollback_quietly()
                    raise QueryCancelledError(f"Script cancelled after {executed} statement(s).")
                if transactional and executed > 0:
                    conn.commit()
                elapsed_ms = (time.perf_counter() - start) * 1000.0
                return ScriptResult(
                    statements_executed=executed,
                    rows_affected=total_affected,
                    elapsed_ms=elapsed_ms,
                    has_ddl=has_ddl,
                )
            except (QueryCancelledError, DatabaseError):
                raise
            except (OSError, UnicodeDecodeError) as exc:
                if transactional:
                    self._rollback_quietly()
                raise DatabaseError(str(exc)) from exc
            except Exception as exc:
                if transactional:
                    self._rollback_quietly()
                if self._is_cancel_error(exc):
                    raise QueryCancelledError(
                        f"Script cancelled at statement #{current_idx}."
                    ) from exc
                raise DatabaseError(str(exc)) from exc

    def execute_script_file(
        self,
        path: Path,
        *,
        transactional: bool = True,
        on_progress: Callable[[int, int, int, int], None] | None = None,
    ) -> ScriptResult:
        """Stream and execute SQL statements from a file with throttled byte progress."""
        self._require_writable()
        try:
            total_bytes = path.stat().st_size
            raw_fh = path.open("rb")
        except OSError as exc:
            raise DatabaseError(str(exc)) from exc
        last_emit = 0.0
        with raw_fh, io.TextIOWrapper(raw_fh, encoding="utf-8-sig") as text_fh:
            wrapped: Callable[[int, int], None] | None = None
            if on_progress is not None:

                def _emit(stmts: int, affected: int) -> None:
                    nonlocal last_emit
                    now = time.monotonic()
                    if stmts == 1 or now - last_emit >= 0.1:
                        last_emit = now
                        on_progress(stmts, affected, min(raw_fh.tell(), total_bytes), total_bytes)

                wrapped = _emit
            return self.execute_script(
                iter_sql_statements(text_fh, dialect=self.dialect),
                transactional=transactional,
                on_progress=wrapped,
            )
