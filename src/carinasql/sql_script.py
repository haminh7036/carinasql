# Copyright (C) 2026 Minh Ha
# SPDX-License-Identifier: GPL-3.0-or-later
"""Dialect-aware SQL statement splitting, streaming lexing, EXPLAIN, and formatting."""

from __future__ import annotations

import re
from collections.abc import Iterator
from typing import TextIO

from carinasql.sql_utils import _IDENT_CONT_RE, sqlglot_dialect_name

DDL_STATEMENT_RE = re.compile(r"^(?:CREATE|ALTER|DROP|TRUNCATE|RENAME)\b", re.IGNORECASE)
_SQLITE_TRIGGER_RE = re.compile(r"^CREATE\s+(?:TEMP(?:ORARY)?\s+)?TRIGGER\b", re.IGNORECASE)
_WORD_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
LEADING_COMMENTS_RE = re.compile(r"^(?:\s+|--[^\n]*(?:\n|$)|/\*.*?\*/)*", re.DOTALL)
_EXPLAIN_START_RE = re.compile(r"^EXPLAIN\b", re.IGNORECASE)

_DOLLAR_TAG_RE = re.compile(r"\$[A-Za-z_][A-Za-z0-9_]*\$|\$\$")
_NORMAL_SPECIAL_BASE_RE = re.compile(r"[-/'\"`;]")
_NORMAL_SPECIAL_PG_RE = re.compile(r"[-/'\"`$;]")
_NORMAL_SPECIAL_MYSQL_RE = re.compile(r"[-/'\"`;#]")
_NORMAL_SPECIAL_SQLITE_RE = re.compile(r"[-/'\"`;A-Za-z_]")
_SQ_SPECIAL_RE = re.compile(r"'")
_SQ_SPECIAL_BS_RE = re.compile(r"[\\']")
_DQ_SPECIAL_MYSQL_RE = re.compile(r'[\\"]')


def _is_sqlite_trigger_prefix(parts: list[str], dialect: str) -> bool:
    if dialect != "sqlite" or not parts:
        return False
    prefix = "".join(parts[:6])
    return bool(_SQLITE_TRIGGER_RE.match(strip_leading_comments(prefix, dialect="sqlite")))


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
    prev_char = ""
    in_sqlite_trigger = False
    trigger_depth = 0
    mysql_mode = dialect == "mysql"
    pg_mode = dialect == "postgresql"
    sqlite_mode = dialect == "sqlite"
    if mysql_mode:
        special_re = _NORMAL_SPECIAL_MYSQL_RE
    elif pg_mode:
        special_re = _NORMAL_SPECIAL_PG_RE
    elif sqlite_mode:
        special_re = _NORMAL_SPECIAL_SQLITE_RE
    else:
        special_re = _NORMAL_SPECIAL_BASE_RE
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
        nonlocal has_code, prev_char
        if not segment:
            return
        if stmt_parts or has_code or code or not segment.isspace():
            stmt_parts.append(segment)
        if code:
            has_code = True
        prev_char = segment[-1]

    def _consume_line_comment() -> None:
        nonlocal pos, prev_char
        while True:
            _ensure(1)
            if pos >= len(buf):
                return
            nl = buf.find("\n", pos)
            if nl == -1:
                if has_code:
                    stmt_parts.append(buf[pos:])
                pos = len(buf)
                prev_char = " "
                if eof:
                    return
                continue
            if has_code:
                stmt_parts.append(buf[pos : nl + 1])
            pos = nl + 1
            prev_char = "\n"
            return

    def _consume_block_comment(*, keep_as_code: bool = False) -> None:
        nonlocal pos, has_code, prev_char
        if keep_as_code:
            has_code = True
        if has_code or keep_as_code:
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
                    if has_code or keep_as_code:
                        stmt_parts.append(buf[pos:end_pos])
                    pos = end_pos
                if eof:
                    return
                continue
            if has_code or keep_as_code:
                stmt_parts.append(buf[pos : end + 2])
            pos = end + 2
            prev_char = "/"
            return

    def _consume_single_quoted(*, allow_backslash: bool) -> None:
        nonlocal pos, has_code, prev_char
        has_code = True
        sq_re = _SQ_SPECIAL_BS_RE if allow_backslash else _SQ_SPECIAL_RE
        stmt_parts.append("'")
        pos += 1
        while True:
            _ensure(2)
            if pos >= len(buf):
                prev_char = "'"
                return
            match = sq_re.search(buf, pos)
            if match is None:
                stmt_parts.append(buf[pos:])
                pos = len(buf)
                if eof:
                    prev_char = "'"
                    return
                continue
            idx = match.start()
            if idx > pos:
                stmt_parts.append(buf[pos:idx])
                pos = idx
            ch = buf[pos]
            if ch == "\\" and allow_backslash:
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
            prev_char = "'"
            return

    def _consume_quoted_ident(quote: str) -> None:
        nonlocal pos, has_code, prev_char
        has_code = True
        allow_bs = mysql_mode and quote == '"'
        stmt_parts.append(quote)
        pos += 1
        while True:
            _ensure(2)
            if pos >= len(buf):
                prev_char = quote
                return
            if allow_bs:
                match = _DQ_SPECIAL_MYSQL_RE.search(buf, pos)
                if match is None:
                    stmt_parts.append(buf[pos:])
                    pos = len(buf)
                    if eof:
                        prev_char = quote
                        return
                    continue
                idx = match.start()
                if idx > pos:
                    stmt_parts.append(buf[pos:idx])
                    pos = idx
                if buf[pos] == "\\":
                    _ensure(2)
                    take = min(2, len(buf) - pos)
                    stmt_parts.append(buf[pos : pos + take])
                    pos += take
                    continue
                end = pos
            else:
                end = buf.find(quote, pos)
                if end == -1:
                    stmt_parts.append(buf[pos:])
                    pos = len(buf)
                    if eof:
                        prev_char = quote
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
            prev_char = quote
            return

    def _consume_dollar_quoted(tag: str) -> None:
        nonlocal pos, has_code, prev_char
        has_code = True
        tag_len = len(tag)
        stmt_parts.append(tag)
        pos += tag_len
        while True:
            _ensure(tag_len)
            if pos >= len(buf):
                prev_char = "$"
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
                    prev_char = "$"
                    return
                continue
            stmt_parts.append(buf[pos : end + tag_len])
            pos = end + tag_len
            prev_char = "$"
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
            if sqlite_mode and in_sqlite_trigger and trigger_depth > 0:
                _emit_segment(";", code=True)
                pos += 1
                continue
            if has_code:
                text = "".join(stmt_parts).strip()
                if text:
                    yield text
            stmt_parts.clear()
            has_code = False
            in_sqlite_trigger = False
            trigger_depth = 0
            prev_char = ";"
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
            _ensure(3)
            if pos + 1 < len(buf) and buf[pos + 1] == "*":
                keep_cond = mysql_mode and pos + 2 < len(buf) and buf[pos + 2] == "!"
                _consume_block_comment(keep_as_code=keep_cond)
            else:
                _emit_segment("/", code=True)
                pos += 1
            continue
        if ch == "'":
            is_pg_escape = pg_mode and prev_char in ("e", "E")
            if is_pg_escape:
                # Check the char immediately before the E/e prefix in stmt_parts.
                joined_tail = "".join(stmt_parts[-2:])[-2:-1]
                if joined_tail and _IDENT_CONT_RE.match(joined_tail):
                    is_pg_escape = False
            _consume_single_quoted(allow_backslash=mysql_mode or is_pg_escape)
            continue
        if ch in ('"', "`"):
            _consume_quoted_ident(ch)
            continue
        if ch == "$":
            _ensure(128)
            tag_match = _DOLLAR_TAG_RE.match(buf, pos) if pg_mode else None
            if tag_match:
                _consume_dollar_quoted(tag_match.group(0))
            else:
                _emit_segment("$", code=True)
                pos += 1
            continue
        if sqlite_mode:
            _ensure(128)
            word_match = _WORD_RE.match(buf, pos)
            if word_match:
                word = word_match.group(0)
                upper = word.upper()
                if not in_sqlite_trigger and upper == "TRIGGER":
                    _emit_segment(word, code=True)
                    if _is_sqlite_trigger_prefix(stmt_parts, dialect):
                        in_sqlite_trigger = True
                elif in_sqlite_trigger and upper in ("BEGIN", "CASE"):
                    trigger_depth += 1
                    _emit_segment(word, code=True)
                elif in_sqlite_trigger and upper == "END":
                    if trigger_depth > 0:
                        trigger_depth -= 1
                    _emit_segment(word, code=True)
                else:
                    _emit_segment(word, code=True)
                pos = word_match.end()
                continue
            _emit_segment(ch, code=True)
            pos += 1

    if has_code:
        text = "".join(stmt_parts).strip()
        if text:
            yield text


def strip_leading_comments(sql: str, *, dialect: str = "sqlite") -> str:
    """Strip leading whitespace and SQL comments (preserving MySQL /*! ... */ hints)."""
    mysql_mode = dialect == "mysql"
    i = 0
    n = len(sql)
    while i < n:
        ch = sql[i]
        if ch.isspace():
            i += 1
            continue
        if ch == "-" and i + 1 < n and sql[i + 1] == "-":
            newline = sql.find("\n", i + 2)
            if newline == -1:
                return ""
            i = newline + 1
            continue
        if mysql_mode and ch == "#":
            newline = sql.find("\n", i + 1)
            if newline == -1:
                return ""
            i = newline + 1
            continue
        if ch == "/" and i + 1 < n and sql[i + 1] == "*":
            if mysql_mode and i + 2 < n and sql[i + 2] == "!":
                return sql[i:]
            end = sql.find("*/", i + 2)
            if end == -1:
                return ""
            i = end + 2
            continue
        return sql[i:]
    return ""


def _has_sql_code(segment: str, *, dialect: str = "sqlite") -> bool:
    """Return True if segment contains anything other than whitespace and SQL comments."""
    return bool(strip_leading_comments(segment, dialect=dialect))


def split_sql_statements(sql: str, *, dialect: str = "sqlite") -> list[tuple[int, int, str]]:
    """Split SQL text into (start, end, text) tuples on top-level semicolons."""
    statements: list[tuple[int, int, str]] = []
    n = len(sql)
    stmt_start = 0
    i = 0
    mysql_mode = dialect == "mysql"
    pg_mode = dialect == "postgresql"
    sqlite_mode = dialect == "sqlite"
    in_sqlite_trigger = False
    trigger_depth = 0

    while i < n:
        ch = sql[i]
        if ch == "-" and i + 1 < n and sql[i + 1] == "-":
            newline = sql.find("\n", i + 2)
            i = n if newline == -1 else newline + 1
            continue
        if mysql_mode and ch == "#":
            newline = sql.find("\n", i + 1)
            i = n if newline == -1 else newline + 1
            continue
        if ch == "/" and i + 1 < n and sql[i + 1] == "*":
            if mysql_mode and i + 2 < n and sql[i + 2] == "!":
                end = sql.find("*/", i + 3)
                i = n if end == -1 else end + 2
                continue
            end = sql.find("*/", i + 2)
            i = n if end == -1 else end + 2
            continue
        if ch == "'":
            is_pg_escape = (
                pg_mode
                and i > 0
                and sql[i - 1] in ("e", "E")
                and (i < 2 or not _IDENT_CONT_RE.match(sql[i - 2]))
            )
            allow_bs = mysql_mode or is_pg_escape
            i += 1
            while i < n:
                if allow_bs and sql[i] == "\\" and i + 1 < n:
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
            allow_bs = mysql_mode and quote == '"'
            i += 1
            while i < n:
                if allow_bs and sql[i] == "\\" and i + 1 < n:
                    i += 2
                    continue
                if sql[i] == quote:
                    if i + 1 < n and sql[i + 1] == quote:
                        i += 2
                        continue
                    i += 1
                    break
                i += 1
            continue
        if pg_mode and ch == "$":
            tag_match = _DOLLAR_TAG_RE.match(sql, i)
            if tag_match:
                tag = tag_match.group(0)
                close = sql.find(tag, tag_match.end())
                i = n if close == -1 else close + len(tag)
                continue
        if sqlite_mode and (ch.isalpha() or ch == "_"):
            word_match = _WORD_RE.match(sql, i)
            if word_match:
                upper = word_match.group(0).upper()
                if not in_sqlite_trigger and upper == "TRIGGER":
                    prefix = strip_leading_comments(
                        sql[stmt_start : word_match.end()], dialect="sqlite"
                    )
                    if _SQLITE_TRIGGER_RE.match(prefix):
                        in_sqlite_trigger = True
                elif in_sqlite_trigger and upper in ("BEGIN", "CASE"):
                    trigger_depth += 1
                elif in_sqlite_trigger and upper == "END" and trigger_depth > 0:
                    trigger_depth -= 1
                i = word_match.end()
                continue
        if ch == ";":
            if sqlite_mode and in_sqlite_trigger and trigger_depth > 0:
                i += 1
                continue
            _append_statement(statements, sql, stmt_start, i, dialect=dialect)
            i += 1
            stmt_start = i
            in_sqlite_trigger = False
            trigger_depth = 0
            continue
        i += 1

    _append_statement(statements, sql, stmt_start, n, dialect=dialect)
    return statements


def _append_statement(
    out: list[tuple[int, int, str]],
    sql: str,
    raw_start: int,
    raw_end: int,
    *,
    dialect: str = "sqlite",
) -> None:
    start = raw_start
    end = raw_end
    while start < end and sql[start].isspace():
        start += 1
    while end > start and sql[end - 1].isspace():
        end -= 1
    if start < end:
        snippet = sql[start:end]
        if _has_sql_code(snippet, dialect=dialect):
            out.append((start, end, snippet))


def validate_where_clause(where: str, dialect: str = "sqlite") -> str:
    """Validate a table WHERE filter fragment and reject stacked statements."""
    cleaned = where.strip()
    if not cleaned:
        return ""
    if "\x00" in cleaned:
        raise ValueError("WHERE filter cannot contain NUL bytes.")
    statements = split_sql_statements(cleaned, dialect=dialect)
    if len(statements) > 1:
        raise ValueError("WHERE filter cannot contain multiple statements.")
    if statements:
        _, end, _ = statements[0]
        if ";" in cleaned[end:]:
            raise ValueError("WHERE filter cannot contain semicolons.")
    elif ";" in cleaned:
        raise ValueError("WHERE filter cannot contain semicolons.")
    return cleaned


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


def build_explain_statement(sql: str, dialect: str) -> str:
    """Build a dialect-appropriate EXPLAIN statement without double-wrapping."""
    body = strip_leading_comments(sql, dialect=dialect).strip()
    while body.endswith(";"):
        body = body[:-1].rstrip()
    if not body or not _has_sql_code(body, dialect=dialect):
        raise ValueError("Empty query.")
    if _EXPLAIN_START_RE.match(body):
        return body
    prefix = "EXPLAIN QUERY PLAN" if dialect == "sqlite" else "EXPLAIN"
    return f"{prefix} {body}"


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
