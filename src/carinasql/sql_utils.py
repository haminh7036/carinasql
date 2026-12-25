"""SQL identifier quoting, statement builders, DOM IDs, and cell formatting."""

from __future__ import annotations

import hashlib
import json
import math
import re
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from datetime import date, datetime, time
from decimal import Decimal
from typing import Any, Literal, TextIO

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
    ph = placeholder_for(dialect)

    set_parts: list[str] = []
    preview_set_parts: list[str] = []
    params: list[Any] = []
    for col, val in updates.items():
        q_col = quote_ident(col, dialect)
        set_parts.append(f"{q_col} = {ph}")
        preview_set_parts.append(f"{q_col} = {format_sql_literal(val)}")
        params.append(val)

    where_parts: list[str] = []
    preview_where_parts: list[str] = []
    for pk_col, pk_val in pk_values.items():
        q_pk = quote_ident(pk_col, dialect)
        if pk_val is None:
            where_parts.append(f"{q_pk} IS NULL")
            preview_where_parts.append(f"{q_pk} IS NULL")
        else:
            where_parts.append(f"{q_pk} = {ph}")
            preview_where_parts.append(f"{q_pk} = {format_sql_literal(pk_val)}")
            params.append(pk_val)

    sql = f"UPDATE {target} SET {', '.join(set_parts)} WHERE {' AND '.join(where_parts)}"
    preview = (
        f"UPDATE {target} SET {', '.join(preview_set_parts)} "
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


def build_insert_statement(
    dialect: str,
    schema: str | None,
    table: str,
    values: dict[str, Any],
) -> tuple[str, list[Any], str]:
    """Build parameterized INSERT SQL and a human-readable preview string."""
    target = qualify_table(schema, table, dialect)
    if not values:
        if dialect == "mysql":
            sql = f"INSERT INTO {target} () VALUES ()"
        else:
            sql = f"INSERT INTO {target} DEFAULT VALUES"
        return sql, [], f"{sql};"

    ph = placeholder_for(dialect)
    cols = [quote_ident(col, dialect) for col in values]
    params = list(values.values())
    placeholders = ", ".join(ph for _ in params)
    preview_vals = ", ".join(format_sql_literal(v) for v in params)
    sql = f"INSERT INTO {target} ({', '.join(cols)}) VALUES ({placeholders})"
    preview = f"INSERT INTO {target} ({', '.join(cols)}) VALUES ({preview_vals});"
    return sql, params, preview


_DOLLAR_TAG_RE = re.compile(r"\$[A-Za-z_][A-Za-z0-9_]*\$|\$\$")
_NORMAL_SPECIAL_RE = re.compile(r"[-/'\"`$;]")
_NORMAL_SPECIAL_MYSQL_RE = re.compile(r"[-/'\"`$;#]")
_SQ_SPECIAL_RE = re.compile(r"'")
_SQ_SPECIAL_MYSQL_RE = re.compile(r"[\\']")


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
    ph = placeholder_for(dialect)
    quoted_cols = ", ".join(quote_ident(col, dialect) for col in columns)
    placeholders = ", ".join(ph for _ in columns)
    sql = f"INSERT INTO {target} ({quoted_cols}) VALUES ({placeholders})"
    return sql, f"{sql};"


def iter_sql_statements(
    stream: TextIO,
    *,
    dialect: str = "sqlite",
    chunk_size: int = 65536,
) -> Iterator[str]:
    """Yield SQL statements incrementally from a text stream on top-level semicolons."""
    buf = ""
    pos = 0
    eof = False
    stmt_parts: list[str] = []
    has_code = False
    backslash_escape = dialect == "mysql"
    mysql_hash_comment = dialect == "mysql"
    special_re = _NORMAL_SPECIAL_MYSQL_RE if mysql_hash_comment else _NORMAL_SPECIAL_RE
    sq_re = _SQ_SPECIAL_MYSQL_RE if backslash_escape else _SQ_SPECIAL_RE
    read_size = max(1, chunk_size)

    def _ensure(min_chars: int) -> None:
        nonlocal buf, pos, eof
        while not eof and len(buf) - pos < min_chars:
            chunk = stream.read(read_size)
            if not chunk:
                eof = True
                break
            buf = (buf[pos:] if pos else buf) + chunk
            pos = 0

    def _emit_segment(segment: str, *, code: bool) -> None:
        nonlocal has_code
        if not segment:
            return
        if stmt_parts or has_code or code or not segment.isspace():
            stmt_parts.append(segment)
        if code:
            has_code = True

    def _consume_line_comment() -> None:
        nonlocal pos
        while True:
            _ensure(1)
            if pos >= len(buf):
                return
            nl = buf.find("\n", pos)
            if nl == -1:
                if has_code:
                    stmt_parts.append(buf[pos:])
                pos = len(buf)
                if eof:
                    return
                continue
            if has_code:
                stmt_parts.append(buf[pos : nl + 1])
            pos = nl + 1
            return

    def _consume_block_comment() -> None:
        nonlocal pos
        if has_code:
            stmt_parts.append("/*")
        pos += 2
        while True:
            _ensure(2)
            if pos >= len(buf):
                return
            end = buf.find("*/", pos)
            if end == -1:
                keep = 1 if (not eof and buf.endswith("*")) else 0
                end_pos = len(buf) - keep
                if end_pos > pos:
                    if has_code:
                        stmt_parts.append(buf[pos:end_pos])
                    pos = end_pos
                if eof:
                    return
                continue
            if has_code:
                stmt_parts.append(buf[pos : end + 2])
            pos = end + 2
            return

    def _consume_single_quoted() -> None:
        nonlocal pos, has_code
        has_code = True
        stmt_parts.append("'")
        pos += 1
        while True:
            _ensure(2)
            if pos >= len(buf):
                return
            match = sq_re.search(buf, pos)
            if match is None:
                stmt_parts.append(buf[pos:])
                pos = len(buf)
                if eof:
                    return
                continue
            idx = match.start()
            if idx > pos:
                stmt_parts.append(buf[pos:idx])
                pos = idx
            ch = buf[pos]
            if ch == "\\" and backslash_escape:
                _ensure(2)
                take = min(2, len(buf) - pos)
                stmt_parts.append(buf[pos : pos + take])
                pos += take
                continue
            _ensure(2)
            if pos + 1 < len(buf) and buf[pos + 1] == "'":
                stmt_parts.append("''")
                pos += 2
                continue
            stmt_parts.append("'")
            pos += 1
            return

    def _consume_quoted_ident(quote: str) -> None:
        nonlocal pos, has_code
        has_code = True
        stmt_parts.append(quote)
        pos += 1
        while True:
            _ensure(2)
            if pos >= len(buf):
                return
            end = buf.find(quote, pos)
            if end == -1:
                stmt_parts.append(buf[pos:])
                pos = len(buf)
                if eof:
                    return
                continue
            if end > pos:
                stmt_parts.append(buf[pos:end])
                pos = end
            _ensure(2)
            if pos + 1 < len(buf) and buf[pos + 1] == quote:
                stmt_parts.append(quote + quote)
                pos += 2
                continue
            stmt_parts.append(quote)
            pos += 1
            return

    def _consume_dollar_quoted(tag: str) -> None:
        nonlocal pos, has_code
        has_code = True
        tag_len = len(tag)
        stmt_parts.append(tag)
        pos += tag_len
        while True:
            _ensure(tag_len)
            if pos >= len(buf):
                return
            end = buf.find(tag, pos)
            if end == -1:
                keep = min(tag_len - 1, len(buf) - pos) if not eof else 0
                end_pos = len(buf) - keep
                if end_pos > pos:
                    stmt_parts.append(buf[pos:end_pos])
                    pos = end_pos
                if eof:
                    if pos < len(buf):
                        stmt_parts.append(buf[pos:])
                        pos = len(buf)
                    return
                continue
            stmt_parts.append(buf[pos : end + tag_len])
            pos = end + tag_len
            return

    while True:
        _ensure(2)
        if pos >= len(buf):
            break
        match = special_re.search(buf, pos)
        if match is None:
            seg = buf[pos:]
            _emit_segment(seg, code=not seg.isspace())
            pos = len(buf)
            continue
        idx = match.start()
        if idx > pos:
            seg = buf[pos:idx]
            _emit_segment(seg, code=not seg.isspace())
            pos = idx
        ch = buf[pos]
        if ch == ";":
            if has_code:
                text = "".join(stmt_parts).strip()
                if text:
                    yield text
            stmt_parts.clear()
            has_code = False
            pos += 1
            continue
        if ch == "-":
            _ensure(2)
            if pos + 1 < len(buf) and buf[pos + 1] == "-":
                if has_code:
                    stmt_parts.append("--")
                pos += 2
                _consume_line_comment()
            else:
                _emit_segment("-", code=True)
                pos += 1
            continue
        if ch == "#":
            if has_code:
                stmt_parts.append("#")
            pos += 1
            _consume_line_comment()
            continue
        if ch == "/":
            _ensure(2)
            if pos + 1 < len(buf) and buf[pos + 1] == "*":
                _consume_block_comment()
            else:
                _emit_segment("/", code=True)
                pos += 1
            continue
        if ch == "'":
            _consume_single_quoted()
            continue
        if ch in ('"', "`"):
            _consume_quoted_ident(ch)
            continue
        if ch == "$":
            _ensure(128)
            tag_match = _DOLLAR_TAG_RE.match(buf, pos)
            if tag_match:
                _consume_dollar_quoted(tag_match.group(0))
            else:
                _emit_segment("$", code=True)
                pos += 1
            continue

    if has_code:
        text = "".join(stmt_parts).strip()
        if text:
            yield text


def _has_sql_code(segment: str) -> bool:
    """Return True if segment contains anything other than whitespace and SQL comments."""
    i = 0
    n = len(segment)
    while i < n:
        ch = segment[i]
        if ch.isspace():
            i += 1
            continue
        if ch == "-" and i + 1 < n and segment[i + 1] == "-":
            newline = segment.find("\n", i + 2)
            if newline == -1:
                return False
            i = newline + 1
            continue
        if ch == "/" and i + 1 < n and segment[i + 1] == "*":
            end = segment.find("*/", i + 2)
            if end == -1:
                return False
            i = end + 2
            continue
        return True
    return False


def split_sql_statements(sql: str, *, dialect: str = "sqlite") -> list[tuple[int, int, str]]:
    """Split SQL text into (start, end, text) tuples on top-level semicolons."""
    statements: list[tuple[int, int, str]] = []
    n = len(sql)
    stmt_start = 0
    i = 0
    backslash_escape = dialect == "mysql"

    while i < n:
        ch = sql[i]
        if ch == "-" and i + 1 < n and sql[i + 1] == "-":
            newline = sql.find("\n", i + 2)
            i = n if newline == -1 else newline + 1
            continue
        if ch == "/" and i + 1 < n and sql[i + 1] == "*":
            end = sql.find("*/", i + 2)
            i = n if end == -1 else end + 2
            continue
        if ch == "'":
            i += 1
            while i < n:
                if backslash_escape and sql[i] == "\\" and i + 1 < n:
                    i += 2
                    continue
                if sql[i] == "'":
                    if i + 1 < n and sql[i + 1] == "'":
                        i += 2
                        continue
                    i += 1
                    break
                i += 1
            continue
        if ch in ('"', "`"):
            quote = ch
            i += 1
            while i < n:
                if sql[i] == quote:
                    if i + 1 < n and sql[i + 1] == quote:
                        i += 2
                        continue
                    i += 1
                    break
                i += 1
            continue
        if ch == "$":
            tag_match = _DOLLAR_TAG_RE.match(sql, i)
            if tag_match:
                tag = tag_match.group(0)
                close = sql.find(tag, tag_match.end())
                i = n if close == -1 else close + len(tag)
                continue
        if ch == ";":
            _append_statement(statements, sql, stmt_start, i)
            i += 1
            stmt_start = i
            continue
        i += 1

    _append_statement(statements, sql, stmt_start, n)
    return statements


def _append_statement(
    out: list[tuple[int, int, str]],
    sql: str,
    raw_start: int,
    raw_end: int,
) -> None:
    start = raw_start
    end = raw_end
    while start < end and sql[start].isspace():
        start += 1
    while end > start and sql[end - 1].isspace():
        end -= 1
    if start < end:
        snippet = sql[start:end]
        if _has_sql_code(snippet):
            out.append((start, end, snippet))


def statement_at_offset(sql: str, offset: int, *, dialect: str = "sqlite") -> str:
    """Return the SQL statement containing character offset (or nearest preceding)."""
    statements = split_sql_statements(sql, dialect=dialect)
    if not statements:
        return ""
    preceding = ""
    for start, end, text in statements:
        if start <= offset <= end + 1:
            return text
        if end < offset:
            preceding = text
    return preceding if preceding else statements[0][2]


def sanitize_dom_id(prefix: str, *parts: str) -> str:
    """Create a deterministic Textual-safe DOM ID with a short collision-resistant hash."""
    clean_prefix = _NON_DOM_CHARS.sub("-", prefix).strip("-") or "id"
    if not clean_prefix[0].isalpha() and clean_prefix[0] != "_":
        clean_prefix = f"id-{clean_prefix}"

    joined = "|".join(parts)
    slug = _NON_DOM_CHARS.sub("-", joined).strip("-")[:32]
    digest = hashlib.sha1(f"{prefix}|{joined}".encode()).hexdigest()[:8]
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


_NUMERIC_TYPE_TOKENS = (
    "int",
    "serial",
    "numeric",
    "decimal",
    "real",
    "float",
    "double",
    "dec",
    "fixed",
    "number",
)


def build_rename_table_statement(
    dialect: str,
    schema: str | None,
    table: str,
    new_name: str,
) -> tuple[str, str]:
    """Build dialect-quoted table rename SQL and preview."""
    cleaned = new_name.strip()
    if not cleaned:
        raise ValueError("New table name is required.")
    source = qualify_table(schema, table, dialect)
    if dialect == "mysql":
        dest = qualify_table(schema, cleaned, dialect)
        sql = f"RENAME TABLE {source} TO {dest}"
    else:
        sql = f"ALTER TABLE {source} RENAME TO {quote_ident(cleaned, dialect)}"
    return sql, f"{sql};"


def build_truncate_table_statement(
    dialect: str,
    schema: str | None,
    table: str,
) -> tuple[str, str]:
    """Build dialect-quoted truncate SQL (DELETE FROM on SQLite) and preview."""
    target = qualify_table(schema, table, dialect)
    sql = f"DELETE FROM {target}" if dialect == "sqlite" else f"TRUNCATE TABLE {target}"
    return sql, f"{sql};"


def build_drop_object_statement(
    dialect: str,
    schema: str | None,
    name: str,
    object_type: Literal["table", "view"],
) -> tuple[str, str]:
    """Build dialect-quoted DROP TABLE / DROP VIEW SQL and preview."""
    kind = "VIEW" if object_type == "view" else "TABLE"
    sql = f"DROP {kind} {qualify_table(schema, name, dialect)}"
    return sql, f"{sql};"


def build_create_database_statement(dialect: str, database: str) -> tuple[str, str]:
    """Build dialect-quoted CREATE DATABASE SQL and preview for PostgreSQL/MySQL."""
    if dialect not in ("postgresql", "mysql"):
        raise ValueError(f"Creating databases is not supported for {dialect}.")
    cleaned = database.strip()
    if not cleaned:
        raise ValueError("Database name is required.")
    sql = f"CREATE DATABASE {quote_ident(cleaned, dialect)}"
    return sql, f"{sql};"


def build_drop_database_statement(dialect: str, database: str) -> tuple[str, str]:
    """Build dialect-quoted DROP DATABASE SQL and preview for PostgreSQL/MySQL."""
    if dialect not in ("postgresql", "mysql"):
        raise ValueError(f"Dropping databases is not supported for {dialect}.")
    cleaned = database.strip()
    if not cleaned:
        raise ValueError("Database name is required.")
    sql = f"DROP DATABASE {quote_ident(cleaned, dialect)}"
    return sql, f"{sql};"


VALID_FK_ACTIONS = frozenset(
    {"NO ACTION", "RESTRICT", "CASCADE", "SET NULL", "SET DEFAULT"}
)


@dataclass(slots=True)
class ColumnDef:
    name: str
    data_type: str
    nullable: bool = True
    default: str = ""
    is_primary_key: bool = False


@dataclass(slots=True)
class IndexDef:
    name: str
    columns: list[str]
    unique: bool = False


@dataclass(slots=True)
class ForeignKeyDef:
    column: str
    ref_table: str
    ref_column: str
    on_update: str = ""
    on_delete: str = ""
    name: str = ""
    ref_schema: str = ""


def _format_column_def_sql(dialect: str, col: ColumnDef) -> str:
    col_name = col.name.strip()
    dtype = col.data_type.strip()
    if not col_name:
        raise ValueError("Column name is required.")
    if not dtype:
        raise ValueError(f"Data type is required for column {col_name!r}.")
    parts = [quote_ident(col_name, dialect), dtype]
    if not col.nullable:
        parts.append("NOT NULL")
    default_expr = col.default.strip()
    if default_expr:
        parts.append(f"DEFAULT {default_expr}")
    return " ".join(parts)


def _format_fk_clause(dialect: str, fk: ForeignKeyDef) -> str:
    col_name = fk.column.strip()
    ref_table = fk.ref_table.strip()
    ref_col = fk.ref_column.strip()
    if not col_name or not ref_table or not ref_col:
        raise ValueError("Foreign key column, referenced table, and referenced column are required.")
    on_update = fk.on_update.strip().upper()
    on_delete = fk.on_delete.strip().upper()
    if on_update and on_update not in VALID_FK_ACTIONS:
        raise ValueError(f"Unsupported ON UPDATE action: {fk.on_update!r}")
    if on_delete and on_delete not in VALID_FK_ACTIONS:
        raise ValueError(f"Unsupported ON DELETE action: {fk.on_delete!r}")

    prefix = f"CONSTRAINT {quote_ident(fk.name.strip(), dialect)} " if fk.name.strip() else ""
    ref_target = qualify_table(fk.ref_schema.strip() or None, ref_table, dialect)
    clause = (
        f"{prefix}FOREIGN KEY ({quote_ident(col_name, dialect)}) "
        f"REFERENCES {ref_target} ({quote_ident(ref_col, dialect)})"
    )
    if on_update:
        clause += f" ON UPDATE {on_update}"
    if on_delete:
        clause += f" ON DELETE {on_delete}"
    return clause


def build_create_index_statement(
    dialect: str,
    schema: str | None,
    table: str,
    index: IndexDef,
) -> tuple[str, str]:
    """Build dialect-aware CREATE [UNIQUE] INDEX SQL and preview."""
    tbl = table.strip()
    idx_name = index.name.strip()
    cols = [c.strip() for c in index.columns if c.strip()]
    if not tbl:
        raise ValueError("Table name is required.")
    if not idx_name:
        raise ValueError("Index name is required.")
    if not cols:
        raise ValueError("At least one column is required for an index.")
    unique_kw = "UNIQUE " if index.unique else ""
    cols_sql = ", ".join(quote_ident(c, dialect) for c in cols)
    if dialect == "sqlite":
        # SQLite qualifies the index name with the schema, not the ON table target.
        sql = (
            f"CREATE {unique_kw}INDEX {qualify_table(schema, idx_name, dialect)} "
            f"ON {quote_ident(tbl, dialect)} ({cols_sql})"
        )
    else:
        sql = (
            f"CREATE {unique_kw}INDEX {quote_ident(idx_name, dialect)} "
            f"ON {qualify_table(schema, tbl, dialect)} ({cols_sql})"
        )
    return sql, f"{sql};"


def build_drop_index_statement(
    dialect: str,
    schema: str | None,
    table: str,
    index_name: str,
) -> tuple[str, str]:
    """Build dialect-aware DROP INDEX SQL and preview."""
    idx_name = index_name.strip()
    if not idx_name:
        raise ValueError("Index name is required.")
    if dialect == "mysql":
        tbl = table.strip()
        if not tbl:
            raise ValueError("Table name is required for MySQL DROP INDEX.")
        sql = f"DROP INDEX {quote_ident(idx_name, dialect)} ON {qualify_table(schema, tbl, dialect)}"
    else:
        sql = f"DROP INDEX {qualify_table(schema, idx_name, dialect)}"
    return sql, f"{sql};"


def build_create_table_statements(
    dialect: str,
    schema: str | None,
    table: str,
    columns: Sequence[ColumnDef],
    *,
    indexes: Sequence[IndexDef] = (),
    foreign_keys: Sequence[ForeignKeyDef] = (),
) -> tuple[list[str], str]:
    """Build dialect-aware CREATE TABLE and secondary CREATE INDEX statements."""
    tbl = table.strip()
    if not tbl:
        raise ValueError("Table name is required.")
    if not columns:
        raise ValueError("At least one column is required.")
    seen_cols: set[str] = set()
    body_lines: list[str] = []
    pk_cols: list[str] = []
    for col in columns:
        norm = col.name.strip().lower()
        if norm in seen_cols:
            raise ValueError(f"Duplicate column name: {col.name.strip()!r}")
        if norm:
            seen_cols.add(norm)
        body_lines.append(_format_column_def_sql(dialect, col))
        if col.is_primary_key and "primary key" not in col.data_type.lower():
            pk_cols.append(col.name.strip())
    if pk_cols:
        pk_sql = ", ".join(quote_ident(c, dialect) for c in pk_cols)
        body_lines.append(f"PRIMARY KEY ({pk_sql})")
    for fk in foreign_keys:
        body_lines.append(_format_fk_clause(dialect, fk))

    create_sql = (
        f"CREATE TABLE {qualify_table(schema, tbl, dialect)} (\n"
        + ",\n".join(f"    {line}" for line in body_lines)
        + "\n)"
    )
    statements = [create_sql]
    for idx in indexes:
        idx_sql, _ = build_create_index_statement(dialect, schema, tbl, idx)
        statements.append(idx_sql)
    preview = "\n\n".join(f"{stmt};" for stmt in statements)
    return statements, preview


def build_add_column_statement(
    dialect: str,
    schema: str | None,
    table: str,
    column: ColumnDef,
) -> tuple[str, str]:
    """Build dialect-aware ALTER TABLE ADD COLUMN SQL and preview."""
    tbl = table.strip()
    if not tbl:
        raise ValueError("Table name is required.")
    sql = (
        f"ALTER TABLE {qualify_table(schema, tbl, dialect)} "
        f"ADD COLUMN {_format_column_def_sql(dialect, column)}"
    )
    return sql, f"{sql};"


def build_drop_column_statement(
    dialect: str,
    schema: str | None,
    table: str,
    column: str,
) -> tuple[str, str]:
    """Build dialect-aware ALTER TABLE DROP COLUMN SQL and preview."""
    tbl = table.strip()
    col = column.strip()
    if not tbl:
        raise ValueError("Table name is required.")
    if not col:
        raise ValueError("Column name is required.")
    sql = f"ALTER TABLE {qualify_table(schema, tbl, dialect)} DROP COLUMN {quote_ident(col, dialect)}"
    return sql, f"{sql};"


def build_rename_column_statement(
    dialect: str,
    schema: str | None,
    table: str,
    old_name: str,
    new_name: str,
) -> tuple[str, str]:
    """Build dialect-aware ALTER TABLE RENAME COLUMN SQL and preview."""
    tbl = table.strip()
    old = old_name.strip()
    new = new_name.strip()
    if not tbl:
        raise ValueError("Table name is required.")
    if not old or not new:
        raise ValueError("Old and new column names are required.")
    if old == new:
        raise ValueError("New column name must be different.")
    sql = (
        f"ALTER TABLE {qualify_table(schema, tbl, dialect)} "
        f"RENAME COLUMN {quote_ident(old, dialect)} TO {quote_ident(new, dialect)}"
    )
    return sql, f"{sql};"


def build_add_foreign_key_statement(
    dialect: str,
    schema: str | None,
    table: str,
    fk: ForeignKeyDef,
) -> tuple[str, str]:
    """Build dialect-aware ALTER TABLE ADD FOREIGN KEY SQL and preview."""
    if dialect == "sqlite":
        raise ValueError("SQLite does not support ALTER TABLE ADD FOREIGN KEY.")
    tbl = table.strip()
    if not tbl:
        raise ValueError("Table name is required.")
    sql = f"ALTER TABLE {qualify_table(schema, tbl, dialect)} ADD {_format_fk_clause(dialect, fk)}"
    return sql, f"{sql};"


def build_drop_foreign_key_statement(
    dialect: str,
    schema: str | None,
    table: str,
    constraint_name: str,
) -> tuple[str, str]:
    """Build dialect-aware ALTER TABLE DROP FOREIGN KEY/CONSTRAINT SQL and preview."""
    if dialect == "sqlite":
        raise ValueError("SQLite does not support ALTER TABLE DROP FOREIGN KEY.")
    tbl = table.strip()
    cname = constraint_name.strip()
    if not tbl:
        raise ValueError("Table name is required.")
    if not cname:
        raise ValueError("Foreign key constraint name is required.")
    if dialect == "mysql":
        sql = (
            f"ALTER TABLE {qualify_table(schema, tbl, dialect)} "
            f"DROP FOREIGN KEY {quote_ident(cname, dialect)}"
        )
    else:
        sql = (
            f"ALTER TABLE {qualify_table(schema, tbl, dialect)} "
            f"DROP CONSTRAINT {quote_ident(cname, dialect)}"
        )
    return sql, f"{sql};"


def build_cancel_session_statement(
    dialect: str,
    pid: int,
    *,
    terminate: bool = False,
) -> tuple[str, str]:
    """Build dialect-specific query cancel or session termination SQL and preview."""
    if isinstance(pid, bool):
        raise ValueError("Session ID must be a positive integer.")
    try:
        session_id = int(pid)
    except (TypeError, ValueError) as exc:
        raise ValueError("Session ID must be a positive integer.") from exc
    if session_id <= 0:
        raise ValueError("Session ID must be a positive integer.")
    if dialect == "postgresql":
        func = "pg_terminate_backend" if terminate else "pg_cancel_backend"
        return (f"SELECT {func}(%s)", f"SELECT {func}({session_id});")
    if dialect == "mysql":
        kind = "CONNECTION" if terminate else "QUERY"
        return (f"KILL {kind} {session_id}", f"KILL {kind} {session_id};")
    raise ValueError(f"Session cancellation is not supported for {dialect}.")


def build_select_template(
    dialect: str,
    schema: str | None,
    table: str,
    columns: Sequence[str],
) -> str:
    """Build a SELECT template for a table or view."""
    target = qualify_table(schema, table, dialect)
    if not columns:
        return f"SELECT *\nFROM {target}\nLIMIT 100;"
    quoted = [quote_ident(c, dialect) for c in columns]
    if len(quoted) <= 4:
        return f"SELECT {', '.join(quoted)}\nFROM {target}\nLIMIT 100;"
    col_lines = ",\n    ".join(quoted)
    return f"SELECT\n    {col_lines}\nFROM {target}\nLIMIT 100;"


def _template_placeholder(data_type: str, nullable: bool) -> str:
    if nullable:
        return "NULL"
    lower = data_type.lower()
    if any(token in lower for token in _NUMERIC_TYPE_TOKENS):
        return "0"
    if "bool" in lower:
        return "FALSE"
    return "''"


def build_insert_template(
    dialect: str,
    schema: str | None,
    table: str,
    columns: Sequence[tuple[str, str, bool]],
) -> str:
    """Build an INSERT template from (name, data_type, nullable) column tuples."""
    target = qualify_table(schema, table, dialect)
    if not columns:
        if dialect == "mysql":
            return f"INSERT INTO {target} () VALUES ();"
        return f"INSERT INTO {target} DEFAULT VALUES;"
    col_list = ", ".join(quote_ident(name, dialect) for name, _, _ in columns)
    val_list = ", ".join(_template_placeholder(dtype, nullable) for _, dtype, nullable in columns)
    return f"INSERT INTO {target} ({col_list})\nVALUES ({val_list});"


LEADING_COMMENTS_RE = re.compile(r"^(?:\s+|--[^\n]*(?:\n|$)|/\*.*?\*/)*", re.DOTALL)
_EXPLAIN_START_RE = re.compile(r"^EXPLAIN\b", re.IGNORECASE)
_SQLGLOT_DIALECTS = {
    "sqlite": "sqlite",
    "postgresql": "postgres",
    "mysql": "mysql",
}


def sqlglot_dialect_name(dialect: str) -> str:
    """Map a CarinaSQL driver dialect name to the matching sqlglot dialect name."""
    return _SQLGLOT_DIALECTS.get(dialect, "sqlite")


def build_explain_statement(sql: str, dialect: str) -> str:
    """Build a dialect-appropriate EXPLAIN statement without double-wrapping."""
    body = LEADING_COMMENTS_RE.sub("", sql).strip()
    while body.endswith(";"):
        body = body[:-1].rstrip()
    if not body or not _has_sql_code(body):
        raise ValueError("Empty query.")
    if _EXPLAIN_START_RE.match(body):
        return body
    prefix = "EXPLAIN QUERY PLAN" if dialect == "sqlite" else "EXPLAIN"
    return f"{prefix} {body}"


def _quote_sql_string(text: str, dialect: str) -> str:
    if dialect == "mysql":
        text = (
            text.replace("\\", "\\\\")
            .replace("\0", "\\0")
            .replace("\r", "\\r")
            .replace("\n", "\\n")
        )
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
            return f"'\\x{hex_str}'::bytea"
        return f"X'{hex_str}'"
    if isinstance(value, (dict, list)):
        return _quote_sql_string(json.dumps(value, ensure_ascii=False), dialect)
    if isinstance(value, (date, datetime, time)):
        return _quote_sql_string(value.isoformat(), dialect)
    return _quote_sql_string(str(value), dialect)


def format_sql(sql: str, *, dialect: str = "sqlite") -> str:
    """Format one or more SQL statements via sqlglot using the target dialect."""
    stripped = sql.strip()
    if not stripped:
        return ""
    import sqlglot
    from sqlglot.errors import SqlglotError

    sg_dialect = sqlglot_dialect_name(dialect)
    try:
        statements = sqlglot.transpile(
            sql,
            read=sg_dialect,
            write=sg_dialect,
            pretty=True,
        )
    except SqlglotError as exc:
        raise ValueError(str(exc)) from exc

    non_empty = [stmt.strip() for stmt in statements if stmt and stmt.strip()]
    if not non_empty:
        return ""
    joined = ";\n\n".join(non_empty)
    if stripped.endswith(";") or len(non_empty) > 1:
        return joined + ";"
    return joined
