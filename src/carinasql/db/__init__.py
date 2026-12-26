# Copyright (C) 2026 Minh Ha
# SPDX-License-Identifier: GPL-3.0-or-later
"""Database driver factory and exports."""

from __future__ import annotations

from carinasql.config import ConnectionProfile
from carinasql.db.base import (
    DEFAULT_QUERY_ROW_LIMIT,
    ColumnInfo,
    DatabaseDriver,
    DatabaseError,
    DriverNotInstalledError,
    ExtendedObjectType,
    ForeignKeyInfo,
    ImportResult,
    IndexInfo,
    PageResult,
    QueryCancelledError,
    QueryResult,
    ResultSet,
    SchemaObject,
    ScriptResult,
    SessionInfo,
    TableObject,
    TransactionState,
)
from carinasql.db.mysql import MySQLDriver
from carinasql.db.postgres import PostgresDriver
from carinasql.db.sqlite import SQLiteDriver


def create_driver(profile: ConnectionProfile) -> DatabaseDriver:
    """Instantiate the matching DatabaseDriver for a ConnectionProfile."""
    if profile.dialect == "sqlite":
        return SQLiteDriver(profile)
    if profile.dialect == "postgresql":
        return PostgresDriver(profile)
    if profile.dialect == "mysql":
        return MySQLDriver(profile)
    raise DatabaseError(f"Unsupported dialect: {profile.dialect!r}")


__all__ = [
    "DEFAULT_QUERY_ROW_LIMIT",
    "ColumnInfo",
    "DatabaseDriver",
    "DatabaseError",
    "DriverNotInstalledError",
    "ExtendedObjectType",
    "ForeignKeyInfo",
    "ImportResult",
    "IndexInfo",
    "MySQLDriver",
    "PageResult",
    "PostgresDriver",
    "QueryCancelledError",
    "QueryResult",
    "ResultSet",
    "SQLiteDriver",
    "SchemaObject",
    "ScriptResult",
    "SessionInfo",
    "TableObject",
    "TransactionState",
    "create_driver",
]
