# Copyright (C) 2026 Minh Ha
# SPDX-License-Identifier: GPL-3.0-or-later
"""SQL identifier quoting, literal escaping, and parameterized DML builders."""

from __future__ import annotations

import json
import math
import re
from collections.abc import Sequence
from datetime import date, datetime, time
from decimal import Decimal
from typing import Any

_IDENT_CONT_RE = re.compile(r"[A-Za-z0-9_$]")


def _escape_percent(sql_fragment: str, dialect: str) -> str:
    """Escape literal '%' for psycopg/PyMySQL format-style parameter execution."""
    if dialect in ("postgresql", "mysql"):
        return sql_fragment.replace("%", "%%")
    return sql_fragment


def quote_ident(name: str, dialect: str) -> str:
    """Quote a SQL identifier according to the target dialect."""
    if "\x00" in name:
        raise ValueError("Identifier cannot contain NUL bytes.")
    if dialect == "mysql":
        return "`" + name.replace("`", "``") + "`"
    return '"' + name.replace('"', '""') + '"'


def qualify_table(schema: str | None, table: str, dialect: str) -> str:
    """Return a safely quoted (schema.)table identifier."""
    q_table = quote_ident(table, dialect)
    if schema:
        return f"{quote_ident(schema, dialect)}.{q_table}"
    return q_table


def placeholder_for(dialect: str) -> str:
    """Return the DB-API parameter placeholder for the dialect."""
    return "?" if dialect == "sqlite" else "%s"


def format_sql_literal(value: Any) -> str:
    """Format a Python value as a human-readable SQL literal for previews."""
    if value is None:
        return "NULL"
    if isinstance(value, bool):
        return "TRUE" if value else "FALSE"
    if isinstance(value, (int, float)):
        return repr(value)
    if isinstance(value, (bytes, bytearray, memoryview)):
        return f"<BLOB {len(value)} bytes>"
    text = str(value).replace("'", "''")
    return f"'{text}'"


def _build_pk_where(
    dialect: str,
    pk_values: dict[str, Any],
) -> tuple[str, str, list[Any]]:
    ph = placeholder_for(dialect)
    where_parts: list[str] = []
    preview_parts: list[str] = []
    params: list[Any] = []
    for pk_col, pk_val in pk_values.items():
        q_pk = quote_ident(pk_col, dialect)
        exec_pk = _escape_percent(q_pk, dialect)
        if pk_val is None:
            where_parts.append(f"{exec_pk} IS NULL")
            preview_parts.append(f"{q_pk} IS NULL")
        else:
            where_parts.append(f"{exec_pk} = {ph}")
            preview_parts.append(f"{q_pk} = {format_sql_literal(pk_val)}")
            params.append(pk_val)
    return " AND ".join(where_parts), " AND ".join(preview_parts), params


def build_row_update_statement(
    dialect: str,
    schema: str | None,
    table: str,
    updates: dict[str, Any],
    pk_values: dict[str, Any],
) -> tuple[str, list[Any], str]:
    """Build parameterized multi-column UPDATE SQL and a human-readable preview string."""
    if not updates:
        raise ValueError("At least one column update is required to build an UPDATE statement.")
    if not pk_values:
        raise ValueError("Primary key values are required to build an UPDATE statement.")

    target = qualify_table(schema, table, dialect)
    exec_target = _escape_percent(target, dialect)
    ph = placeholder_for(dialect)

    set_parts: list[str] = []
    preview_set_parts: list[str] = []
    params: list[Any] = []
    for col, val in updates.items():
        q_col = quote_ident(col, dialect)
        set_parts.append(f"{_escape_percent(q_col, dialect)} = {ph}")
        preview_set_parts.append(f"{q_col} = {format_sql_literal(val)}")
        params.append(val)

    where_sql, preview_where, where_params = _build_pk_where(dialect, pk_values)
    params.extend(where_params)

    sql = f"UPDATE {exec_target} SET {', '.join(set_parts)} WHERE {where_sql}"
    preview = f"UPDATE {target} SET {', '.join(preview_set_parts)} WHERE {preview_where};"
    return sql, params, preview


def build_delete_statement(
    dialect: str,
    schema: str | None,
    table: str,
    pk_values: dict[str, Any],
) -> tuple[str, list[Any], str]:
    """Build parameterized DELETE SQL and a human-readable preview string."""
    if not pk_values:
        raise ValueError("Primary key values are required to build a DELETE statement.")

    target = qualify_table(schema, table, dialect)
    exec_target = _escape_percent(target, dialect)
    where_sql, preview_where, params = _build_pk_where(dialect, pk_values)
    sql = f"DELETE FROM {exec_target} WHERE {where_sql}"
    preview = f"DELETE FROM {target} WHERE {preview_where};"
    return sql, params, preview


def build_insert_statement(
    dialect: str,
    schema: str | None,
    table: str,
    values: dict[str, Any],
) -> tuple[str, list[Any], str]:
    """Build parameterized INSERT SQL and a human-readable preview string."""
    target = qualify_table(schema, table, dialect)
    exec_target = _escape_percent(target, dialect)
    if not values:
        if dialect == "mysql":
            sql = f"INSERT INTO {exec_target} () VALUES ()"
            preview = f"INSERT INTO {target} () VALUES ();"
        else:
            sql = f"INSERT INTO {exec_target} DEFAULT VALUES"
            preview = f"INSERT INTO {target} DEFAULT VALUES;"
        return sql, [], preview

    ph = placeholder_for(dialect)
    cols = [quote_ident(col, dialect) for col in values]
    exec_cols = [_escape_percent(c, dialect) for c in cols]
    params = list(values.values())
    placeholders = ", ".join(ph for _ in params)
    preview_vals = ", ".join(format_sql_literal(v) for v in params)
    sql = f"INSERT INTO {exec_target} ({', '.join(exec_cols)}) VALUES ({placeholders})"
    preview = f"INSERT INTO {target} ({', '.join(cols)}) VALUES ({preview_vals});"
    return sql, params, preview


def build_batch_insert_statement(
    dialect: str,
    schema: str | None,
    table: str,
    columns: Sequence[str],
) -> tuple[str, str]:
    """Build parameterized batch INSERT SQL and preview template for executemany."""
    if not columns:
        raise ValueError("At least one target column is required for batch INSERT.")
    target = qualify_table(schema, table, dialect)
    exec_target = _escape_percent(target, dialect)
    ph = placeholder_for(dialect)
    quoted_cols = [quote_ident(col, dialect) for col in columns]
    exec_cols = [_escape_percent(col, dialect) for col in quoted_cols]
    placeholders = ", ".join(ph for _ in columns)
    sql = f"INSERT INTO {exec_target} ({', '.join(exec_cols)}) VALUES ({placeholders})"
    preview = f"INSERT INTO {target} ({', '.join(quoted_cols)}) VALUES ({placeholders});"
    return sql, preview


_SQLGLOT_DIALECTS = {
    "sqlite": "sqlite",
    "postgresql": "postgres",
    "mysql": "mysql",
}


def sqlglot_dialect_name(dialect: str) -> str:
    """Map a CarinaSQL driver dialect name to the matching sqlglot dialect name."""
    return _SQLGLOT_DIALECTS.get(dialect, "sqlite")


def _quote_sql_string(text: str, dialect: str) -> str:
    if dialect == "mysql":
        text = (
            text.replace("\\", "\\\\")
            .replace("\0", "\\0")
            .replace("\r", "\\r")
            .replace("\n", "\\n")
            .replace("\x1a", "\\Z")
        )
        return "'" + text.replace("'", "''") + "'"
    if dialect == "postgresql":
        if "\x00" in text:
            raise ValueError("PostgreSQL string literals cannot contain NUL bytes.")
        if "\\" in text or "\r" in text or "\n" in text:
            escaped = (
                text.replace("\\", "\\\\")
                .replace("'", "''")
                .replace("\r", "\\r")
                .replace("\n", "\\n")
            )
            return f"E'{escaped}'"
        return "'" + text.replace("'", "''") + "'"
    if "\x00" in text:
        return f"CAST(X'{text.encode('utf-8').hex()}' AS TEXT)"
    return "'" + text.replace("'", "''") + "'"


def format_sql_export_literal(value: Any, dialect: str) -> str:
    """Format a Python value as an executable SQL literal for INSERT exports."""
    if value is None:
        return "NULL"
    if isinstance(value, bool):
        return "TRUE" if value else "FALSE"
    if isinstance(value, int):
        return str(value)
    if isinstance(value, Decimal):
        return str(value) if value.is_finite() else _quote_sql_string(str(value), dialect)
    if isinstance(value, float):
        return repr(value) if math.isfinite(value) else _quote_sql_string(str(value), dialect)
    if isinstance(value, (bytes, bytearray, memoryview)):
        hex_str = bytes(value).hex()
        if dialect == "postgresql":
            return f"E'\\\\x{hex_str}'::bytea"
        return f"X'{hex_str}'"
    if isinstance(value, (dict, list)):
        return _quote_sql_string(json.dumps(value, ensure_ascii=False), dialect)
    if isinstance(value, (date, datetime, time)):
        return _quote_sql_string(value.isoformat(), dialect)
    return _quote_sql_string(str(value), dialect)
