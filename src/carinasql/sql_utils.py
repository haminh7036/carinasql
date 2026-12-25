"""SQL identifier quoting, statement builders, DOM IDs, and cell formatting."""

from __future__ import annotations

import hashlib
import re
from typing import Any

_NON_DOM_CHARS = re.compile(r"[^a-zA-Z0-9_-]+")


def quote_ident(name: str, dialect: str) -> str:
    """Quote a SQL identifier according to the target dialect."""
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


def build_update_statement(
    dialect: str,
    schema: str | None,
    table: str,
    column: str,
    new_value: Any,
    pk_values: dict[str, Any],
) -> tuple[str, list[Any], str]:
    """Build parameterized UPDATE SQL and a human-readable preview string."""
    if not pk_values:
        raise ValueError("Primary key values are required to build an UPDATE statement.")

    target = qualify_table(schema, table, dialect)
    q_col = quote_ident(column, dialect)
    ph = placeholder_for(dialect)

    where_parts: list[str] = []
    preview_where_parts: list[str] = []
    params: list[Any] = [new_value]

    for pk_col, pk_val in pk_values.items():
        q_pk = quote_ident(pk_col, dialect)
        if pk_val is None:
            where_parts.append(f"{q_pk} IS NULL")
            preview_where_parts.append(f"{q_pk} IS NULL")
        else:
            where_parts.append(f"{q_pk} = {ph}")
            preview_where_parts.append(f"{q_pk} = {format_sql_literal(pk_val)}")
            params.append(pk_val)

    sql = f"UPDATE {target} SET {q_col} = {ph} WHERE {' AND '.join(where_parts)}"
    preview = (
        f"UPDATE {target} SET {q_col} = {format_sql_literal(new_value)} "
        f"WHERE {' AND '.join(preview_where_parts)};"
    )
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
    ph = placeholder_for(dialect)

    where_parts: list[str] = []
    preview_where_parts: list[str] = []
    params: list[Any] = []

    for pk_col, pk_val in pk_values.items():
        q_pk = quote_ident(pk_col, dialect)
        if pk_val is None:
            where_parts.append(f"{q_pk} IS NULL")
            preview_where_parts.append(f"{q_pk} IS NULL")
        else:
            where_parts.append(f"{q_pk} = {ph}")
            preview_where_parts.append(f"{q_pk} = {format_sql_literal(pk_val)}")
            params.append(pk_val)

    sql = f"DELETE FROM {target} WHERE {' AND '.join(where_parts)}"
    preview = f"DELETE FROM {target} WHERE {' AND '.join(preview_where_parts)};"
    return sql, params, preview


def sanitize_dom_id(prefix: str, *parts: str) -> str:
    """Create a deterministic Textual-safe DOM ID with a short collision-resistant hash."""
    clean_prefix = _NON_DOM_CHARS.sub("-", prefix).strip("-") or "id"
    if not clean_prefix[0].isalpha() and clean_prefix[0] != "_":
        clean_prefix = f"id-{clean_prefix}"

    joined = "|".join(parts)
    slug = _NON_DOM_CHARS.sub("-", joined).strip("-")[:32]
    digest = hashlib.sha1(f"{prefix}|{joined}".encode("utf-8")).hexdigest()[:8]
    if slug:
        return f"{clean_prefix}-{slug}-{digest}"
    return f"{clean_prefix}-{digest}"


def format_cell(value: Any, max_len: int = 120) -> str:
    """Format a database cell value for compact DataTable rendering."""
    if value is None:
        return "NULL"
    if isinstance(value, (bytes, bytearray, memoryview)):
        return f"<{len(value)} bytes>"
    text = str(value).replace("\r\n", " ").replace("\n", " ").replace("\r", " ")
    if len(text) > max_len:
        return text[: max_len - 1] + "…"
    return text
