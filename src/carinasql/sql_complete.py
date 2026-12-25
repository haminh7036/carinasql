"""Schema-aware SQL autocomplete engine."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Literal

CompletionKind = Literal["keyword", "table", "view", "column", "schema"]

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
    }
)

_TABLE_REF_RE = re.compile(
    r"""\b(?:FROM|JOIN|UPDATE|INTO)\s+(?:["`\[]?\w+["`\]]?\.)?["`\[]?(\w+)["`\]]?(?:\s+(?:AS\s+)?(\w+))?""",
    re.IGNORECASE,
)
_DOT_CONTEXT_RE = re.compile(r"([A-Za-z_]\w*)\.([A-Za-z_]\w*)?$")
_WORD_PREFIX_RE = re.compile(r"([A-Za-z_]\w*)$")
_PREV_KEYWORD_RE = re.compile(r"\b([A-Za-z_]+)\s+(?:[A-Za-z_]\w*)?$")
_TABLE_KEYWORDS = frozenset({"FROM", "JOIN", "INTO", "UPDATE", "TABLE"})


@dataclass(slots=True)
class CompletionItem:
    label: str
    kind: CompletionKind
    detail: str = ""


@dataclass(slots=True)
class SchemaCatalog:
    tables: dict[str, list[str]]
    views: dict[str, list[str]]
    schemas: list[str] = field(default_factory=list)

    def canonical_name(self, name: str) -> str | None:
        target = name.lower()
        for t in self.tables:
            if t.lower() == target:
                return t
        for v in self.views:
            if v.lower() == target:
                return v
        return None


def _extract_table_refs(sql: str, catalog: SchemaCatalog) -> tuple[dict[str, str], list[str]]:
    aliases: dict[str, str] = {}
    referenced: list[str] = []
    seen: set[str] = set()
    for match in _TABLE_REF_RE.finditer(sql):
        raw_table = match.group(1)
        raw_alias = match.group(2)
        canonical = catalog.canonical_name(raw_table)
        if canonical is None:
            continue
        if canonical.lower() not in seen:
            referenced.append(canonical)
            seen.add(canonical.lower())
        if raw_alias and raw_alias.upper() not in _NON_ALIAS_KEYWORDS:
            aliases[raw_alias.lower()] = canonical
    return aliases, referenced


def extract_aliases(sql: str, catalog: SchemaCatalog) -> dict[str, str]:
    """Extract lowercase table alias -> canonical table/view name mappings."""
    aliases, _ = _extract_table_refs(sql, catalog)
    return aliases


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
) -> list[tuple[int, CompletionItem]]:
    out: list[tuple[int, CompletionItem]] = []
    for name in catalog.tables:
        rank = _match_rank(name, prefix_lower, allow_substring=allow_substring)
        if rank is not None:
            out.append((base_priority + rank, CompletionItem(name, "table")))
    for name in catalog.views:
        rank = _match_rank(name, prefix_lower, allow_substring=allow_substring)
        if rank is not None:
            out.append((base_priority + rank, CompletionItem(name, "view")))
    return out


def _columns_for(catalog: SchemaCatalog, object_name: str) -> list[str]:
    if object_name in catalog.tables:
        return catalog.tables[object_name]
    if object_name in catalog.views:
        return catalog.views[object_name]
    return []


def get_completions(
    sql: str,
    cursor_row: int,
    cursor_col: int,
    catalog: SchemaCatalog,
    *,
    explicit: bool = False,
    limit: int = 12,
) -> tuple[int, list[CompletionItem]]:
    """Return (replace_start_col, ranked completion items) for the cursor position."""
    lines = sql.splitlines()
    if cursor_row < 0 or cursor_row >= len(lines):
        line_before = ""
        cursor_col = 0
    else:
        line = lines[cursor_row]
        cursor_col = max(0, min(cursor_col, len(line)))
        line_before = line[:cursor_col]

    aliases, referenced = _extract_table_refs(sql, catalog)

    dot_match = _DOT_CONTEXT_RE.search(line_before)
    if dot_match:
        qualifier = dot_match.group(1)
        prefix = dot_match.group(2) or ""
        replace_start = cursor_col - len(prefix)
        prefix_lower = prefix.lower()

        target = aliases.get(qualifier.lower()) or catalog.canonical_name(qualifier)
        if target is not None:
            scored: list[tuple[int, CompletionItem]] = []
            for col in _columns_for(catalog, target):
                rank = _match_rank(col, prefix_lower, allow_substring=explicit)
                if rank is not None:
                    scored.append((rank, CompletionItem(col, "column", detail=target)))
            return replace_start, _dedupe_and_limit(scored, limit)

        if any(s.lower() == qualifier.lower() for s in catalog.schemas):
            return replace_start, _dedupe_and_limit(
                _object_items(catalog, prefix_lower, 0, allow_substring=explicit),
                limit,
            )

        return replace_start, []

    word_match = _WORD_PREFIX_RE.search(line_before)
    prefix = word_match.group(1) if word_match else ""
    replace_start = cursor_col - len(prefix)
    prefix_lower = prefix.lower()

    prev_kw_match = _PREV_KEYWORD_RE.search(line_before)
    prev_kw = prev_kw_match.group(1).upper() if prev_kw_match else ""

    if prev_kw in _TABLE_KEYWORDS:
        if not explicit and len(prefix) < 1:
            return replace_start, []
        scored = _object_items(catalog, prefix_lower, 0, allow_substring=explicit)
        for schema in catalog.schemas:
            rank = _match_rank(schema, prefix_lower, allow_substring=explicit)
            if rank is not None:
                scored.append((4 + rank, CompletionItem(schema, "schema")))
        return replace_start, _dedupe_and_limit(scored, limit)

    if not explicit and len(prefix) < 2:
        return replace_start, []

    scored = []
    ref_set = {name.lower() for name in referenced}

    # Referenced table columns first
    for table_name in referenced:
        for col in _columns_for(catalog, table_name):
            rank = _match_rank(col, prefix_lower, allow_substring=explicit)
            if rank is not None:
                scored.append((rank, CompletionItem(col, "column", detail=table_name)))

    # Tables and views second
    scored.extend(_object_items(catalog, prefix_lower, 2, allow_substring=explicit))

    # Remaining columns third
    for source in (catalog.tables, catalog.views):
        for table_name, cols in source.items():
            if table_name.lower() in ref_set:
                continue
            for col in cols:
                rank = _match_rank(col, prefix_lower, allow_substring=explicit)
                if rank is not None:
                    scored.append((4 + rank, CompletionItem(col, "column", detail=table_name)))

    # SQL keywords fourth
    for kw in SQL_KEYWORDS:
        rank = _match_rank(kw, prefix_lower, allow_substring=explicit)
        if rank is not None:
            scored.append((6 + rank, CompletionItem(kw, "keyword")))

    return replace_start, _dedupe_and_limit(scored, limit)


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


def get_filter_completions(
    text: str,
    cursor_pos: int,
    columns: list[str],
    *,
    explicit: bool = False,
    limit: int = 10,
) -> tuple[int, list[CompletionItem]]:
    """Return (replace_start, ranked completion items) for a WHERE filter input."""
    cursor_pos = max(0, min(cursor_pos, len(text)))
    before = text[:cursor_pos]

    # Skip autocomplete inside unclosed single-quoted string literals ('' keeps parity).
    if before.count("'") % 2 == 1:
        return cursor_pos, []

    word_match = _WORD_PREFIX_RE.search(before)
    prefix = word_match.group(1) if word_match else ""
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
