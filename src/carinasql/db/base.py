"""Abstract database driver interface and shared metadata models."""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import Any, Literal

from carinasql.config import ConnectionProfile


class DatabaseError(Exception):
    """Normalized database error raised by drivers."""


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


@dataclass(slots=True)
class TableObject:
    schema: str
    name: str
    object_type: Literal["table", "view"]


@dataclass(slots=True)
class PageResult:
    columns: list[str]
    rows: list[tuple[Any, ...]]
    total_rows: int
    page: int
    page_size: int
    elapsed_ms: float
    executed_sql: str


@dataclass(slots=True)
class QueryResult:
    columns: list[str]
    rows: list[tuple[Any, ...]]
    row_count: int
    elapsed_ms: float
    message: str
    is_tabular: bool


class DatabaseDriver(ABC):
    """Interface implemented by all SQL backend drivers."""

    dialect: str

    def __init__(self, profile: ConnectionProfile) -> None:
        self.profile = profile

    @abstractmethod
    def connect(self) -> None:
        """Open connection to the database."""

    @abstractmethod
    def close(self) -> None:
        """Close the active connection."""

    @abstractmethod
    def is_connected(self) -> bool:
        """Return True if the connection is open."""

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

    @abstractmethod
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
        """Fetch a paginated slice of rows from a table or view."""

    @abstractmethod
    def update_cell(
        self,
        schema: str,
        table: str,
        column: str,
        new_value: Any,
        pk_values: dict[str, Any],
    ) -> int:
        """Update a single column value identified by primary key values."""

    @abstractmethod
    def delete_row(
        self,
        schema: str,
        table: str,
        pk_values: dict[str, Any],
    ) -> int:
        """Delete a single row identified by primary key values."""

    @abstractmethod
    def execute_query(self, sql: str) -> QueryResult:
        """Execute an arbitrary SQL statement."""
