# Copyright (C) 2026 Minh Ha
# SPDX-License-Identifier: GPL-3.0-or-later
"""Schema-aware SQL autocomplete engine backed by sqlglot tokenization."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Literal

import sqlglot
from sqlglot import exp
from sqlglot.dialects.dialect import Dialect
from sqlglot.errors import SqlglotError, TokenError
from sqlglot.tokens import Token, TokenType

from carinasql.sql_script import split_sql_statements
from carinasql.sql_utils import sqlglot_dialect_name

CompletionKind = Literal["keyword", "table", "view", "cte", "column", "schema", "join"]

SQL_KEYWORDS: tuple[str, ...] = (
    "ADD",
    "ALL",
    "ALTER",
    "AND",
    "AS",
    "ASC",
    "BETWEEN",
    "BY",
    "CASE",
    "CAST",
    "COALESCE",
    "COLUMN",
    "COUNT",
    "CREATE",
    "CROSS",
    "CURRENT_TIMESTAMP",
    "DELETE",
    "DESC",
    "DISTINCT",
    "DROP",
    "ELSE",
    "END",
    "EXISTS",
    "EXPLAIN",
    "FALSE",
    "FROM",
    "FULL",
    "GROUP",
    "HAVING",
    "IN",
    "INDEX",
    "INNER",
    "INSERT",
    "INTO",
    "IS",
    "JOIN",
    "LEFT",
    "LIKE",
    "LIMIT",
    "NOT",
    "NULL",
    "OFFSET",
    "ON",
    "OR",
    "ORDER",
    "OUTER",
    "PRIMARY",
    "RETURNING",
    "RIGHT",
    "SELECT",
    "SET",
    "SUM",
    "TABLE",
    "THEN",
    "TRUE",
    "UNION",
    "UPDATE",
    "VALUES",
    "VIEW",
    "WHEN",
    "WHERE",
    "WITH",
)

WHERE_KEYWORDS: tuple[str, ...] = (
    "AND",
    "BETWEEN",
    "FALSE",
    "IN",
    "IS",
    "LIKE",
    "NOT",
    "NULL",
    "OR",
    "TRUE",
)

_NON_ALIAS_KEYWORDS = frozenset(
    {
        "WHERE",
        "ON",
        "JOIN",
        "LEFT",
        "RIGHT",
        "INNER",
        "OUTER",
        "CROSS",
        "FULL",
        "NATURAL",
        "SET",
        "ORDER",
        "GROUP",
        "HAVING",
        "LIMIT",
        "OFFSET",
        "UNION",
        "INTERSECT",
        "EXCEPT",
        "VALUES",
        "SELECT",
        "USING",
        "INTO",
        "WHEN",
        "THEN",
        "ELSE",
        "END",
        "AND",
        "OR",
        "RETURNING",
    }
)

_TABLE_TOKEN_TYPES = frozenset(
    {
        TokenType.FROM,
        TokenType.JOIN,
        TokenType.INTO,
        TokenType.UPDATE,
        TokenType.TABLE,
    }
)

_SOURCE_CLAUSE_TYPES = frozenset(
    {
        TokenType.FROM,
        TokenType.JOIN,
        TokenType.INTO,
        TokenType.UPDATE,
    }
)

_NON_IDENT_TYPES = frozenset(
    {
        TokenType.DOT,
        TokenType.COMMA,
        TokenType.L_PAREN,
        TokenType.R_PAREN,
        TokenType.L_BRACKET,
        TokenType.R_BRACKET,
        TokenType.SEMICOLON,
        TokenType.EQ,
        TokenType.NEQ,
        TokenType.LT,
        TokenType.GT,
        TokenType.LTE,
        TokenType.GTE,
        TokenType.PLUS,
        TokenType.DASH,
        TokenType.STAR,
        TokenType.SLASH,
        TokenType.STRING,
        TokenType.NUMBER,
        TokenType.PLACEHOLDER,
        TokenType.PARAMETER,
    }
)

_IDENT_TEXT_RE = re.compile(r"^[A-Za-z_]\w*$")
_BLOCK_COMMENT_RE = re.compile(r"/\*.*?\*/", re.DOTALL)


@dataclass(slots=True)
class CompletionItem:
    label: str
    kind: CompletionKind
    detail: str = ""


@dataclass(slots=True)
class ForeignKeyRef:
    table: str
    column: str
    ref_table: str
    ref_column: str
    schema: str = ""
    ref_schema: str = ""


@dataclass(slots=True)
class SchemaCatalog:
    tables: dict[str, list[str]]
    views: dict[str, list[str]]
    schemas: list[str] = field(default_factory=list)
    foreign_keys: list[ForeignKeyRef] = field(default_factory=list)
    schema_tables: dict[str, dict[str, list[str]]] = field(default_factory=dict)
    schema_views: dict[str, dict[str, list[str]]] = field(default_factory=dict)

    def canonical_name(self, name: str, schema: str = "") -> str | None:
        target = name.lower()
        if schema:
            s_low = schema.lower()
            for mapping in (self.schema_tables, self.schema_views):
                for s_name, objs in mapping.items():
                    if s_name.lower() == s_low:
                        for obj_name in objs:
                            if obj_name.lower() == target:
                                return obj_name
        for t in self.tables:
            if t.lower() == target:
                return t
        for v in self.views:
            if v.lower() == target:
                return v
        return None


@dataclass(slots=True)
class _TableSource:
    canonical: str
    qualifier: str
    schema: str
    token_index: int
    paren_depth: int
    is_cte: bool = False
    is_derived: bool = False


@dataclass(slots=True)
class _StatementContext:
    ctes: dict[str, list[str]]
    derived_columns: dict[str, list[str]]
    aliases: dict[str, str]
    referenced: list[str]
    sources: list[_TableSource]


def _sqlglot_dialect(dialect: str) -> tuple[str, Dialect]:
    sg_name = sqlglot_dialect_name(dialect)
    return sg_name, Dialect.get_or_raise(sg_name)


def _is_ident_token(tok: Token) -> bool:
    if tok.token_type == TokenType.IDENTIFIER:
        return True
    if tok.token_type in _NON_IDENT_TYPES:
        return False
    return bool(_IDENT_TEXT_RE.match(tok.text))


def _is_alias_token(tok: Token) -> bool:
    if tok.token_type == TokenType.IDENTIFIER:
        return True
    if not _is_ident_token(tok):
        return False
    return tok.text.upper() not in _NON_ALIAS_KEYWORDS


def _canonical_cte(ctes: dict[str, list[str]], name: str) -> str | None:
    target = name.lower()
    for cte_name in ctes:
        if cte_name.lower() == target:
            return cte_name
    return None


def _resolve_source_name(
    raw_name: str,
    catalog: SchemaCatalog,
    ctes: dict[str, list[str]],
) -> tuple[str | None, bool]:
    cte_match = _canonical_cte(ctes, raw_name)
    if cte_match is not None:
        return cte_match, True
    cat_match = catalog.canonical_name(raw_name)
    if cat_match is not None:
        return cat_match, False
    return None, False


def _columns_for(catalog: SchemaCatalog, object_name: str, schema: str = "") -> list[str]:
    if schema:
        s_low = schema.lower()
        for mapping in (catalog.schema_tables, catalog.schema_views):
            for s_name, objs in mapping.items():
                if s_name.lower() == s_low and object_name in objs:
                    return objs[object_name]
    if object_name in catalog.tables:
        return catalog.tables[object_name]
    if object_name in catalog.views:
        return catalog.views[object_name]
    return []


def _columns_for_source(
    name: str,
    catalog: SchemaCatalog,
    ctx: _StatementContext,
    schema: str = "",
) -> list[str]:
    cte_match = _canonical_cte(ctx.ctes, name)
    if cte_match is not None:
        return ctx.ctes[cte_match]
    derived = ctx.derived_columns.get(name.lower())
    if derived is not None:
        return derived
    return _columns_for(catalog, name, schema)


def _statement_slice(
    sql: str,
    cursor_offset: int,
    *,
    dialect: str,
) -> tuple[str, int]:
    """Return (statement_text, local_cursor_offset) scoped to the active statement."""
    statements = split_sql_statements(sql, dialect=dialect)
    seg_start = 0
    seg_end = len(sql)
    for s_start, s_end, _ in statements:
        if s_start <= cursor_offset <= s_end:
            seg_start = s_start
            next_semi = sql.find(";", s_end)
            seg_end = next_semi if next_semi != -1 else len(sql)
            break
        if s_end < cursor_offset:
            semi = sql.rfind(";", s_end, cursor_offset)
            if semi != -1:
                seg_start = semi + 1
            else:
                seg_start = s_start
                next_semi = sql.find(";", s_end)
                seg_end = next_semi if next_semi != -1 else len(sql)
                break
        elif s_start > cursor_offset:
            semi = sql.find(";", cursor_offset, s_start)
            if semi != -1:
                seg_end = semi
            else:
                next_semi = sql.find(";", s_end)
                seg_end = next_semi if next_semi != -1 else len(sql)
            break
    return sql[seg_start:seg_end], cursor_offset - seg_start


def _tokenize_before(before_cursor: str, dialect: str) -> list[Token] | None:
    """Tokenize text before cursor; return None when cursor is in a comment or string literal."""
    _, sg_dialect = _sqlglot_dialect(dialect)
    try:
        tokens = sg_dialect.tokenize(before_cursor)
    except TokenError:
        return None

    tail = before_cursor[tokens[-1].end + 1 :] if tokens else before_cursor
    cleaned_tail = _BLOCK_COMMENT_RE.sub("", tail)
    last_line = cleaned_tail.rsplit("\n", 1)[-1]
    if "--" in last_line:
        return None
    if dialect == "mysql" and "#" in last_line:
        return None
    if tokens and tokens[-1].token_type == TokenType.STRING and tokens[-1].end == len(before_cursor) - 1:
        return None
    return tokens


def _find_matching_rparen(tokens: list[Token], lparen_idx: int) -> int | None:
    depth = 0
    for idx in range(lparen_idx, len(tokens)):
        tt = tokens[idx].token_type
        if tt == TokenType.L_PAREN:
            depth += 1
        elif tt == TokenType.R_PAREN:
            depth -= 1
            if depth == 0:
                return idx
    return None


def _expand_star_columns(
    select_expr: exp.Select,
    target_alias: str | None,
    catalog: SchemaCatalog,
    ctes: dict[str, list[str]],
) -> list[str]:
    """Expand * or alias.* inside a parsed SELECT body using catalog and prior CTEs."""
    alias_map: dict[str, str] = {}
    ordered_tables: list[str] = []
    for tbl in select_expr.find_all(exp.Table):
        name = tbl.name
        if not name:
            continue
        canonical, _ = _resolve_source_name(name, catalog, ctes)
        if canonical is None:
            continue
        if canonical not in ordered_tables:
            ordered_tables.append(canonical)
        alias_map[name.lower()] = canonical
        if tbl.alias:
            alias_map[tbl.alias.lower()] = canonical

    def _cols_of(source_name: str) -> list[str]:
        cte_match = _canonical_cte(ctes, source_name)
        if cte_match is not None:
            return ctes[cte_match]
        return _columns_for(catalog, source_name)

    if target_alias:
        resolved = alias_map.get(target_alias.lower())
        return list(_cols_of(resolved)) if resolved else []
    cols: list[str] = []
    for source_name in ordered_tables:
        for col in _cols_of(source_name):
            if col not in cols:
                cols.append(col)
    return cols


def _extract_query_columns(
    body_sql: str,
    catalog: SchemaCatalog,
    ctes: dict[str, list[str]],
    sg_name: str,
) -> list[str]:
    if not body_sql.strip():
        return []
    try:
        parsed = sqlglot.parse_one(body_sql, read=sg_name)
    except SqlglotError:
        return []

    while isinstance(parsed, exp.Union):
        parsed = parsed.this
    if not isinstance(parsed, exp.Select):
        return [c for c in getattr(parsed, "named_selects", []) if c and c != "*"]

    cols: list[str] = []
    for proj in parsed.selects:
        if isinstance(proj, exp.Star):
            for c in _expand_star_columns(parsed, None, catalog, ctes):
                if c not in cols:
                    cols.append(c)
        elif isinstance(proj, exp.Column) and proj.is_star:
            for c in _expand_star_columns(parsed, proj.table or None, catalog, ctes):
                if c not in cols:
                    cols.append(c)
        else:
            name = proj.alias_or_name
            if name and name != "*" and name not in cols:
                cols.append(name)
    return cols


def _parse_ctes(
    tokens: list[Token],
    stmt_sql: str,
    catalog: SchemaCatalog,
    sg_name: str,
) -> tuple[dict[str, list[str]], set[int]]:
    """Extract CTE names, output columns, and token indices occupied by CTE headers."""
    ctes: dict[str, list[str]] = {}
    header_indices: set[int] = set()
    n = len(tokens)
    i = 0
    while i < n:
        if tokens[i].token_type != TokenType.WITH:
            i += 1
            continue
        i += 1
        if i < n and tokens[i].text.upper() == "RECURSIVE":
            i += 1
        while i < n:
            if not _is_ident_token(tokens[i]):
                break
            cte_name = tokens[i].text
            header_indices.add(i)
            i += 1

            explicit_cols: list[str] = []
            if i < n and tokens[i].token_type == TokenType.L_PAREN:
                col_end = _find_matching_rparen(tokens, i)
                if col_end is None:
                    ctes.setdefault(cte_name, [])
                    break
                for j in range(i + 1, col_end):
                    if _is_ident_token(tokens[j]):
                        explicit_cols.append(tokens[j].text)
                    header_indices.add(j)
                header_indices.add(i)
                header_indices.add(col_end)
                i = col_end + 1

            if i >= n or tokens[i].text.upper() != "AS":
                ctes.setdefault(cte_name, explicit_cols)
                break
            i += 1

            # Skip optional PostgreSQL [NOT] MATERIALIZED modifier.
            if i < n and tokens[i].text.upper() == "NOT":
                i += 1
            if i < n and tokens[i].text.upper() == "MATERIALIZED":
                i += 1

            if i >= n or tokens[i].token_type != TokenType.L_PAREN:
                ctes.setdefault(cte_name, explicit_cols)
                break
            lp = i
            rp = _find_matching_rparen(tokens, lp)
            if rp is None:
                ctes[cte_name] = explicit_cols
                break
            if explicit_cols:
                ctes[cte_name] = explicit_cols
            else:
                body_sql = stmt_sql[tokens[lp].end + 1 : tokens[rp].start]
                ctes[cte_name] = _extract_query_columns(body_sql, catalog, ctes, sg_name)
            i = rp + 1
            if i < n and tokens[i].token_type == TokenType.COMMA:
                i += 1
                continue
            break
    return ctes, header_indices


def _analyze_statement(
    stmt_sql: str,
    before_tokens: list[Token],
    catalog: SchemaCatalog,
    dialect: str,
    *,
    at_end: bool = False,
) -> _StatementContext:
    sg_name, sg_dialect = _sqlglot_dialect(dialect)
    if at_end:
        tokens = before_tokens
    else:
        try:
            tokens = sg_dialect.tokenize(stmt_sql)
        except TokenError:
            tokens = before_tokens

    ctes, header_indices = _parse_ctes(tokens, stmt_sql, catalog, sg_name)
    derived_columns: dict[str, list[str]] = {}
    aliases: dict[str, str] = {}
    referenced: list[str] = []
    seen_refs: set[str] = set()
    sources: list[_TableSource] = []

    def _add_ref(name: str) -> None:
        key = name.lower()
        if key not in seen_refs:
            referenced.append(name)
            seen_refs.add(key)

    depths: list[int] = []
    depth = 0
    for tok in tokens:
        if tok.token_type == TokenType.L_PAREN:
            depths.append(depth)
            depth += 1
        elif tok.token_type == TokenType.R_PAREN:
            depth = max(0, depth - 1)
            depths.append(depth)
        else:
            depths.append(depth)

    n = len(tokens)
    def _scan_range(start_idx: int, end_idx: int) -> None:
        i = start_idx
        while i < end_idx:
            if i in header_indices or tokens[i].token_type not in _SOURCE_CLAUSE_TYPES:
                i += 1
                continue
            clause_type = tokens[i].token_type
            clause_depth = depths[i]
            i += 1
            while i < end_idx:
                if tokens[i].token_type == TokenType.L_PAREN:
                    rp = _find_matching_rparen(tokens, i)
                    if rp is None or rp >= end_idx:
                        _scan_range(i + 1, end_idx)
                        return
                    _scan_range(i + 1, rp)
                    body_sql = stmt_sql[tokens[i].end + 1 : tokens[rp].start]
                    sub_cols = _extract_query_columns(body_sql, catalog, ctes, sg_name)
                    j = rp + 1
                    alias_name = ""
                    if j < end_idx and tokens[j].text.upper() == "AS":
                        j += 1
                    if j < end_idx and _is_alias_token(tokens[j]):
                        alias_name = tokens[j].text
                        j += 1
                    if alias_name:
                        derived_columns[alias_name.lower()] = sub_cols
                        aliases[alias_name.lower()] = alias_name
                        sources.append(
                            _TableSource(
                                canonical=alias_name,
                                qualifier=alias_name,
                                schema="",
                                token_index=j - 1,
                                paren_depth=clause_depth,
                                is_derived=True,
                            )
                        )
                    i = j
                elif _is_ident_token(tokens[i]):
                    schema_name = ""
                    raw_name = tokens[i].text
                    src_idx = i
                    j = i + 1
                    if (
                        j + 1 < end_idx
                        and tokens[j].token_type == TokenType.DOT
                        and _is_ident_token(tokens[j + 1])
                    ):
                        schema_name = raw_name
                        raw_name = tokens[j + 1].text
                        src_idx = j + 1
                        j += 2
                    alias_name = ""
                    if j < end_idx and tokens[j].text.upper() == "AS":
                        if j + 1 < end_idx and _is_alias_token(tokens[j + 1]):
                            alias_name = tokens[j + 1].text
                            src_idx = j + 1
                            j += 2
                    elif j < end_idx and _is_alias_token(tokens[j]):
                        alias_name = tokens[j].text
                        src_idx = j
                        j += 1

                    if schema_name:
                        canonical = catalog.canonical_name(raw_name, schema=schema_name)
                        is_cte = False
                    else:
                        canonical, is_cte = _resolve_source_name(raw_name, catalog, ctes)
                    if canonical is not None:
                        _add_ref(canonical)
                        if alias_name:
                            aliases[alias_name.lower()] = canonical
                        sources.append(
                            _TableSource(
                                canonical=canonical,
                                qualifier=alias_name or canonical,
                                schema=schema_name,
                                token_index=src_idx,
                                paren_depth=clause_depth,
                                is_cte=is_cte,
                            )
                        )
                    i = j
                else:
                    break

                if (
                    clause_type == TokenType.FROM
                    and i < end_idx
                    and tokens[i].token_type == TokenType.COMMA
                ):
                    i += 1
                    continue
                break

    _scan_range(0, n)

    return _StatementContext(
        ctes=ctes,
        derived_columns=derived_columns,
        aliases=aliases,
        referenced=referenced,
        sources=sources,
    )


def _match_rank(label: str, prefix_lower: str, *, allow_substring: bool) -> int | None:
    if not prefix_lower:
        return 0
    low = label.lower()
    if low == prefix_lower:
        return None
    if low.startswith(prefix_lower):
        return 0
    if allow_substring and prefix_lower in low:
        return 1
    return None


def _dedupe_and_limit(items: list[tuple[int, CompletionItem]], limit: int) -> list[CompletionItem]:
    items.sort(key=lambda pair: (pair[0], pair[1].label.lower()))
    out: list[CompletionItem] = []
    seen: set[tuple[str, CompletionKind]] = set()
    for _, item in items:
        key = (item.label.lower(), item.kind)
        if key in seen:
            continue
        seen.add(key)
        out.append(item)
        if len(out) >= limit:
            break
    return out


def _object_items(
    catalog: SchemaCatalog,
    prefix_lower: str,
    base_priority: int,
    *,
    allow_substring: bool,
    ctes: dict[str, list[str]] | None = None,
    schema: str = "",
) -> list[tuple[int, CompletionItem]]:
    out: list[tuple[int, CompletionItem]] = []
    if ctes:
        for cte_name in ctes:
            rank = _match_rank(cte_name, prefix_lower, allow_substring=allow_substring)
            if rank is not None:
                out.append((base_priority + rank, CompletionItem(cte_name, "cte")))
    tables = catalog.tables
    views = catalog.views
    if schema:
        s_low = schema.lower()
        s_tables = next((v for k, v in catalog.schema_tables.items() if k.lower() == s_low), None)
        s_views = next((v for k, v in catalog.schema_views.items() if k.lower() == s_low), None)
        if s_tables is not None or s_views is not None:
            tables = s_tables or {}
            views = s_views or {}
    for name in tables:
        rank = _match_rank(name, prefix_lower, allow_substring=allow_substring)
        if rank is not None:
            out.append((base_priority + rank, CompletionItem(name, "table")))
    for name in views:
        rank = _match_rank(name, prefix_lower, allow_substring=allow_substring)
        if rank is not None:
            out.append((base_priority + rank, CompletionItem(name, "view")))
    return out


def _schema_matches(source_schema: str, fk_schema: str) -> bool:
    if not source_schema or not fk_schema:
        return True
    return source_schema.lower() == fk_schema.lower()


def _fk_pairs(
    joined: _TableSource,
    earlier: list[_TableSource],
    catalog: SchemaCatalog,
) -> list[tuple[str, str, str]]:
    """Return (joined_col, other_qualifier, other_col) tuples matching cached FKs."""
    if joined.is_cte or joined.is_derived or not catalog.foreign_keys:
        return []
    pairs: list[tuple[str, str, str]] = []
    seen: set[tuple[str, str, str]] = set()
    joined_low = joined.canonical.lower()
    for other in reversed(earlier):
        if other.is_cte or other.is_derived:
            continue
        other_low = other.canonical.lower()
        for fk in catalog.foreign_keys:
            if not fk.ref_column:
                continue
            fk_tbl = fk.table.lower()
            fk_ref = fk.ref_table.lower()
            if (
                fk_tbl == joined_low
                and fk_ref == other_low
                and _schema_matches(joined.schema, fk.schema)
                and _schema_matches(other.schema, fk.ref_schema)
            ):
                triple = (fk.column, other.qualifier, fk.ref_column)
                if triple not in seen:
                    seen.add(triple)
                    pairs.append(triple)
            elif (
                fk_tbl == other_low
                and fk_ref == joined_low
                and _schema_matches(other.schema, fk.schema)
                and _schema_matches(joined.schema, fk.ref_schema)
            ):
                triple = (fk.ref_column, other.qualifier, fk.column)
                if triple not in seen:
                    seen.add(triple)
                    pairs.append(triple)
    return pairs


def _active_depth(tokens: list[Token]) -> int:
    depth = 0
    for tok in tokens:
        if tok.token_type == TokenType.L_PAREN:
            depth += 1
        elif tok.token_type == TokenType.R_PAREN:
            depth = max(0, depth - 1)
    return depth


def _join_sources_at(
    sources: list[_TableSource],
    on_token_index: int,
    on_depth: int,
) -> tuple[_TableSource | None, list[_TableSource]]:
    scoped = [s for s in sources if s.paren_depth == on_depth and s.token_index < on_token_index]
    if len(scoped) < 2:
        return None, []
    return scoped[-1], scoped[:-1]


def _resolve_qualifier_target(
    qualifier: str,
    catalog: SchemaCatalog,
    ctx: _StatementContext,
) -> str | None:
    low = qualifier.lower()
    if low in ctx.aliases:
        return ctx.aliases[low]
    cte_match = _canonical_cte(ctx.ctes, qualifier)
    if cte_match is not None:
        return cte_match
    if low in ctx.derived_columns:
        return qualifier
    return catalog.canonical_name(qualifier)


def _matching_fk_columns(
    lhs_table: str,
    lhs_col: str,
    rhs_table: str,
    catalog: SchemaCatalog,
) -> set[str]:
    lhs_low = lhs_table.lower()
    lhs_col_low = lhs_col.lower()
    rhs_low = rhs_table.lower()
    matched: set[str] = set()
    for fk in catalog.foreign_keys:
        if not fk.ref_column:
            continue
        if (
            fk.table.lower() == lhs_low
            and fk.column.lower() == lhs_col_low
            and fk.ref_table.lower() == rhs_low
        ):
            matched.add(fk.ref_column.lower())
        elif (
            fk.ref_table.lower() == lhs_low
            and fk.ref_column.lower() == lhs_col_low
            and fk.table.lower() == rhs_low
        ):
            matched.add(fk.column.lower())
    return matched


def _cursor_position_info(
    sql: str,
    cursor_row: int,
    cursor_col: int,
) -> tuple[int, int] | None:
    raw_lines = sql.splitlines(keepends=True)
    if not raw_lines or sql.endswith(("\n", "\r")):
        raw_lines.append("")
    if cursor_row < 0 or cursor_row >= len(raw_lines):
        return None
    line_text = raw_lines[cursor_row].rstrip("\r\n")
    clamped_col = max(0, min(cursor_col, len(line_text)))
    offset = sum(len(raw_lines[i]) for i in range(cursor_row)) + clamped_col
    return clamped_col, offset


def _extract_dot_context(
    before_tokens: list[Token],
    local_len: int,
) -> tuple[int, str] | None:
    if (
        len(before_tokens) >= 2
        and before_tokens[-1].token_type == TokenType.DOT
        and before_tokens[-1].end == local_len - 1
        and _is_ident_token(before_tokens[-2])
    ):
        return len(before_tokens) - 2, ""
    if (
        len(before_tokens) >= 3
        and before_tokens[-2].token_type == TokenType.DOT
        and before_tokens[-1].end == local_len - 1
        and before_tokens[-2].end + 1 == before_tokens[-1].start
        and _is_ident_token(before_tokens[-3])
        and _is_ident_token(before_tokens[-1])
    ):
        return len(before_tokens) - 3, before_tokens[-1].text
    return None


def _resolve_qualifier_schema(qualifier: str, ctx: _StatementContext) -> str:
    low = qualifier.lower()
    for src in reversed(ctx.sources):
        if src.qualifier.lower() == low or src.canonical.lower() == low:
            return src.schema
    return ""


def _complete_dot_context(
    before_tokens: list[Token],
    dot_qual_idx: int,
    dot_prefix: str,
    clamped_col: int,
    catalog: SchemaCatalog,
    ctx: _StatementContext,
    *,
    explicit: bool,
    limit: int,
) -> tuple[int, list[CompletionItem]]:
    qualifier = before_tokens[dot_qual_idx].text
    replace_start = clamped_col - len(dot_prefix)
    prefix_lower = dot_prefix.lower()
    target = _resolve_qualifier_target(qualifier, catalog, ctx)
    if target is None:
        if any(s.lower() == qualifier.lower() for s in catalog.schemas):
            return replace_start, _dedupe_and_limit(
                _object_items(
                    catalog,
                    prefix_lower,
                    0,
                    allow_substring=explicit,
                    schema=qualifier,
                ),
                limit,
            )
        return replace_start, []

    target_schema = _resolve_qualifier_schema(qualifier, ctx)
    scored: list[tuple[int, CompletionItem]] = []
    boosted_cols: set[str] = set()
    if dot_qual_idx >= 1 and before_tokens[dot_qual_idx - 1].token_type == TokenType.ON:
        on_idx = dot_qual_idx - 1
        on_depth = _active_depth(before_tokens[:on_idx])
        joined, earlier = _join_sources_at(ctx.sources, on_idx, on_depth)
        if joined is not None:
            qual_low = qualifier.lower()
            for j_col, other_q, other_col in _fk_pairs(joined, earlier, catalog):
                if qual_low in (joined.qualifier.lower(), joined.canonical.lower()):
                    label = f"{j_col} = {other_q}.{other_col}"
                elif qual_low == other_q.lower() or any(
                    src.qualifier.lower() == other_q.lower() and src.canonical.lower() == qual_low
                    for src in earlier
                ):
                    label = f"{other_col} = {joined.qualifier}.{j_col}"
                else:
                    continue
                rank = _match_rank(label, prefix_lower, allow_substring=explicit)
                if rank is not None:
                    scored.append((-1 + rank, CompletionItem(label, "join", detail="FK")))
    elif (
        dot_qual_idx >= 4
        and before_tokens[dot_qual_idx - 1].token_type == TokenType.EQ
        and before_tokens[dot_qual_idx - 3].token_type == TokenType.DOT
        and _is_ident_token(before_tokens[dot_qual_idx - 4])
        and _is_ident_token(before_tokens[dot_qual_idx - 2])
    ):
        lhs_q = before_tokens[dot_qual_idx - 4].text
        lhs_col = before_tokens[dot_qual_idx - 2].text
        lhs_target = _resolve_qualifier_target(lhs_q, catalog, ctx)
        if lhs_target is not None:
            boosted_cols = _matching_fk_columns(lhs_target, lhs_col, target, catalog)

    for col in _columns_for_source(target, catalog, ctx, schema=target_schema):
        rank = _match_rank(col, prefix_lower, allow_substring=explicit)
        if rank is not None:
            prio = (-1 + rank) if col.lower() in boosted_cols else rank
            scored.append((prio, CompletionItem(col, "column", detail=target)))
    return replace_start, _dedupe_and_limit(scored, limit)


def _complete_table_context(
    prefix: str,
    replace_start: int,
    catalog: SchemaCatalog,
    ctx: _StatementContext,
    *,
    explicit: bool,
    limit: int,
) -> tuple[int, list[CompletionItem]]:
    if not explicit and len(prefix) < 1:
        return replace_start, []
    prefix_lower = prefix.lower()
    scored = _object_items(catalog, prefix_lower, 0, allow_substring=explicit, ctes=ctx.ctes)
    for schema in catalog.schemas:
        rank = _match_rank(schema, prefix_lower, allow_substring=explicit)
        if rank is not None:
            scored.append((4 + rank, CompletionItem(schema, "schema")))
    return replace_start, _dedupe_and_limit(scored, limit)


def _complete_join_on_context(
    context_tokens: list[Token],
    prefix: str,
    replace_start: int,
    catalog: SchemaCatalog,
    ctx: _StatementContext,
    *,
    explicit: bool,
    limit: int,
) -> tuple[int, list[CompletionItem]]:
    prefix_lower = prefix.lower()
    on_idx = len(context_tokens) - 1
    on_depth = _active_depth(context_tokens[:on_idx])
    joined, earlier = _join_sources_at(ctx.sources, on_idx, on_depth)
    scored: list[tuple[int, CompletionItem]] = []
    if joined is not None:
        for j_col, other_q, other_col in _fk_pairs(joined, earlier, catalog):
            primary = f"{joined.qualifier}.{j_col} = {other_q}.{other_col}"
            reverse = f"{other_q}.{other_col} = {joined.qualifier}.{j_col}"
            p_rank = _match_rank(primary, prefix_lower, allow_substring=explicit)
            if p_rank is not None:
                scored.append((p_rank, CompletionItem(primary, "join", detail="FK")))
            r_rank = _match_rank(reverse, prefix_lower, allow_substring=explicit)
            if r_rank is not None and reverse != primary:
                scored.append((1 + r_rank, CompletionItem(reverse, "join", detail="FK")))
    if scored and not prefix and not explicit:
        return replace_start, _dedupe_and_limit(scored, limit)
    if not explicit and len(prefix) < 2:
        return replace_start, _dedupe_and_limit(scored, limit)
    for src_name in ctx.referenced:
        for col in _columns_for_source(src_name, catalog, ctx):
            rank = _match_rank(col, prefix_lower, allow_substring=explicit)
            if rank is not None:
                scored.append((3 + rank, CompletionItem(col, "column", detail=src_name)))
    return replace_start, _dedupe_and_limit(scored, limit)


def _complete_general_context(
    prefix: str,
    replace_start: int,
    catalog: SchemaCatalog,
    ctx: _StatementContext,
    *,
    explicit: bool,
    limit: int,
) -> tuple[int, list[CompletionItem]]:
    if not explicit and len(prefix) < 2:
        return replace_start, []
    prefix_lower = prefix.lower()
    scored: list[tuple[int, CompletionItem]] = []
    ref_set = {name.lower() for name in ctx.referenced}
    for source_name in ctx.referenced:
        for col in _columns_for_source(source_name, catalog, ctx):
            rank = _match_rank(col, prefix_lower, allow_substring=explicit)
            if rank is not None:
                scored.append((rank, CompletionItem(col, "column", detail=source_name)))
    scored.extend(
        _object_items(catalog, prefix_lower, 2, allow_substring=explicit, ctes=ctx.ctes)
    )
    for source in (catalog.tables, catalog.views):
        for table_name, cols in source.items():
            if table_name.lower() in ref_set:
                continue
            for col in cols:
                rank = _match_rank(col, prefix_lower, allow_substring=explicit)
                if rank is not None:
                    scored.append((4 + rank, CompletionItem(col, "column", detail=table_name)))
    for kw in SQL_KEYWORDS:
        rank = _match_rank(kw, prefix_lower, allow_substring=explicit)
        if rank is not None:
            scored.append((6 + rank, CompletionItem(kw, "keyword")))
    return replace_start, _dedupe_and_limit(scored, limit)


def get_completions(
    sql: str,
    cursor_row: int,
    cursor_col: int,
    catalog: SchemaCatalog,
    *,
    dialect: str = "sqlite",
    explicit: bool = False,
    limit: int = 12,
) -> tuple[int, list[CompletionItem]]:
    """Return (replace_start_col, ranked completion items) for the cursor position."""
    pos = _cursor_position_info(sql, cursor_row, cursor_col)
    if pos is None:
        return cursor_col, []
    clamped_col, cursor_offset = pos

    stmt_sql, local_offset = _statement_slice(sql, cursor_offset, dialect=dialect)
    before_cursor = stmt_sql[:local_offset]
    before_tokens = _tokenize_before(before_cursor, dialect)
    if before_tokens is None:
        return clamped_col, []

    ctx = _analyze_statement(
        stmt_sql,
        before_tokens,
        catalog,
        dialect,
        at_end=(local_offset == len(stmt_sql)),
    )
    local_len = len(before_cursor)

    dot = _extract_dot_context(before_tokens, local_len)
    if dot is not None:
        return _complete_dot_context(
            before_tokens, dot[0], dot[1], clamped_col, catalog, ctx,
            explicit=explicit, limit=limit,
        )

    if (
        before_tokens
        and before_tokens[-1].end == local_len - 1
        and before_tokens[-1].token_type != TokenType.IDENTIFIER
        and _IDENT_TEXT_RE.match(before_tokens[-1].text)
    ):
        prefix = before_tokens[-1].text
        context_tokens = before_tokens[:-1]
    else:
        prefix = ""
        context_tokens = before_tokens

    replace_start = clamped_col - len(prefix)
    prev_tok = context_tokens[-1] if context_tokens else None
    if prev_tok is not None and prev_tok.token_type in _TABLE_TOKEN_TYPES:
        return _complete_table_context(
            prefix, replace_start, catalog, ctx, explicit=explicit, limit=limit
        )
    if prev_tok is not None and prev_tok.token_type == TokenType.ON:
        return _complete_join_on_context(
            context_tokens, prefix, replace_start, catalog, ctx,
            explicit=explicit, limit=limit,
        )
    return _complete_general_context(
        prefix, replace_start, catalog, ctx, explicit=explicit, limit=limit
    )


def get_filter_completions(
    text: str,
    cursor_pos: int,
    columns: list[str],
    *,
    dialect: str = "sqlite",
    explicit: bool = False,
    limit: int = 10,
) -> tuple[int, list[CompletionItem]]:
    """Return (replace_start, ranked completion items) for a WHERE filter input."""
    cursor_pos = max(0, min(cursor_pos, len(text)))
    before = text[:cursor_pos]
    tokens = _tokenize_before(before, dialect)
    if tokens is None:
        return cursor_pos, []

    if (
        tokens
        and tokens[-1].end == len(before) - 1
        and tokens[-1].token_type != TokenType.IDENTIFIER
        and _IDENT_TEXT_RE.match(tokens[-1].text)
    ):
        prefix = tokens[-1].text
    else:
        prefix = ""
    replace_start = cursor_pos - len(prefix)
    prefix_lower = prefix.lower()

    if not explicit and len(prefix) < 1:
        return replace_start, []

    scored: list[tuple[int, CompletionItem]] = []
    for col in columns:
        rank = _match_rank(col, prefix_lower, allow_substring=explicit)
        if rank is not None:
            scored.append((rank, CompletionItem(col, "column")))
    for kw in WHERE_KEYWORDS:
        rank = _match_rank(kw, prefix_lower, allow_substring=explicit)
        if rank is not None:
            scored.append((2 + rank, CompletionItem(kw, "keyword")))

    return replace_start, _dedupe_and_limit(scored, limit)
