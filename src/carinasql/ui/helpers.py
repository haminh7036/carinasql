# Copyright (C) 2026 Minh Ha
# SPDX-License-Identifier: GPL-3.0-or-later
"""Shared UI helpers for DOM IDs, cell formatting, SQL highlighting, and tabular export."""

from __future__ import annotations

import csv
import hashlib
import importlib.util
import json
import math
import os
import re
from collections.abc import Callable, Iterable, Sequence
from datetime import date, datetime, time
from decimal import Decimal
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

from carinasql.sql_utils import format_sql_export_literal, qualify_table, quote_ident

if TYPE_CHECKING:
    from textual.widget import Widget
    from textual.widgets import DataTable

    from carinasql.config import ConnectionProfile
    from carinasql.ui.modals import ExportConfig

_NON_DOM_CHARS = re.compile(r"[^a-zA-Z0-9_-]+")
_CONTROL_CHARS_RE = re.compile(
    r"\x1b\[[0-?]*[ -/]*[@-~]|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)|[\x00-\x1f\x7f-\x9f]+"
)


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
    text = _CONTROL_CHARS_RE.sub(" ", str(value))
    if len(text) > max_len:
        return text[: max_len - 1] + "…"
    return text


ExportFormat = Literal["csv", "json", "sql"]
_ENV_SHORT_LABELS: dict[str, tuple[str, str]] = {
    "development": ("[DEV]", "env-dev"),
    "staging": ("[STG]", "env-stg"),
    "production": ("[PROD]", "env-prod"),
}


def format_env_tags(profile: ConnectionProfile) -> list[tuple[str, str]]:
    """Return (label, css_class) badge pairs for a connection profile."""
    tags: list[tuple[str, str]] = []
    env_entry = _ENV_SHORT_LABELS.get(profile.environment)
    if env_entry is not None:
        tags.append(env_entry)
    if profile.read_only:
        tags.append(("[RO]", "env-ro"))
    return tags


def detect_sql_language() -> str | None:
    """Return 'sql' when tree-sitter SQL grammar is installed, else None."""
    if (
        importlib.util.find_spec("tree_sitter") is not None
        and importlib.util.find_spec("tree_sitter_sql") is not None
    ):
        return "sql"
    return None


def _csv_value(value: Any) -> Any:
    if value is None:
        return ""
    if isinstance(value, (bytes, bytearray, memoryview)):
        return bytes(value).hex()
    if isinstance(value, (dict, list)):
        return json.dumps(value, ensure_ascii=False)
    return value


def _json_value(value: Any) -> Any:
    if value is None or isinstance(value, (bool, int, str)):
        return value
    if isinstance(value, float):
        return value if math.isfinite(value) else str(value)
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, (date, datetime, time)):
        return value.isoformat()
    if isinstance(value, (bytes, bytearray, memoryview)):
        return bytes(value).hex()
    if isinstance(value, dict):
        return {str(k): _json_value(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_json_value(v) for v in value]
    return str(value)


def _unique_json_keys(columns: Sequence[str]) -> list[str]:
    seen: dict[str, int] = {}
    keys: list[str] = []
    for col in columns:
        count = seen.get(col, 0) + 1
        seen[col] = count
        keys.append(col if count == 1 else f"{col}_{count}")
    return keys


def _open_private_write(path: Path, *, newline: str | None = None):
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        os.fchmod(fd, 0o600)
        return os.fdopen(fd, "w", encoding="utf-8", newline=newline)
    except Exception:
        os.close(fd)
        raise


def export_rows_to_csv(
    path: Path,
    columns: Sequence[str],
    rows: Iterable[Sequence[Any]],
) -> int:
    """Write tabular results to a UTF-8 CSV file (mode 0o600) and return row count written."""
    count = 0
    with _open_private_write(path, newline="") as fh:
        writer = csv.writer(fh)
        writer.writerow(columns)
        for row in rows:
            writer.writerow([_csv_value(val) for val in row])
            count += 1
    return count


def export_rows_to_json(
    path: Path,
    columns: Sequence[str],
    rows: Iterable[Sequence[Any]],
) -> int:
    """Stream tabular results to a UTF-8 JSON array file (mode 0o600) and return row count."""
    keys = _unique_json_keys(columns)
    count = 0
    with _open_private_write(path) as fh:
        fh.write("[")
        for row in rows:
            record = {key: _json_value(val) for key, val in zip(keys, row, strict=True)}
            serialized = json.dumps(record, ensure_ascii=False, allow_nan=False)
            if count == 0:
                fh.write("\n  ")
            else:
                fh.write(",\n  ")
            fh.write(serialized)
            count += 1
        if count > 0:
            fh.write("\n")
        fh.write("]\n")
    return count


def export_rows_to_sql_insert(
    path: Path,
    columns: Sequence[str],
    rows: Iterable[Sequence[Any]],
    *,
    dialect: str,
    table: str,
    schema: str | None = None,
) -> int:
    """Stream tabular results as dialect-quoted INSERT INTO statements (mode 0o600)."""
    target = qualify_table(schema, table, dialect)
    col_list = ", ".join(quote_ident(col, dialect) for col in columns)
    count = 0
    with _open_private_write(path) as fh:
        for row in rows:
            vals = ", ".join(format_sql_export_literal(val, dialect) for val in row)
            fh.write(f"INSERT INTO {target} ({col_list}) VALUES ({vals});\n")
            count += 1
    return count


def export_rows(
    path: Path,
    columns: Sequence[str],
    rows: Iterable[Sequence[Any]],
    *,
    fmt: ExportFormat,
    dialect: str = "sqlite",
    table: str = "query_result",
    schema: str | None = None,
) -> int:
    """Dispatch export writing to CSV, JSON, or SQL INSERT format."""
    if fmt == "csv":
        return export_rows_to_csv(path, columns, rows)
    if fmt == "json":
        return export_rows_to_json(path, columns, rows)
    if fmt == "sql":
        return export_rows_to_sql_insert(
            path, columns, rows, dialect=dialect, table=table, schema=schema
        )
    raise ValueError(f"Unsupported export format: {fmt!r}")


def prompt_export(
    widget: Widget,
    *,
    columns: Sequence[str],
    default_stem: str,
    default_table: str,
    allow_full_table: bool,
    page_row_count: int,
    total_row_count: int,
    on_confirm: Callable[[ExportConfig], None],
    subtitle: str = "",
    all_scope_label: str = "",
    page_scope_label: str = "",
) -> None:
    """Open ExportModal and invoke on_confirm with the selected ExportConfig."""
    from carinasql.ui.modals import ExportModal

    if not columns:
        widget.notify("No data loaded to export.", severity="warning")
        return

    def _on_done(config: ExportConfig | None) -> None:
        if config is not None:
            on_confirm(config)

    widget.app.push_screen(
        ExportModal(
            default_stem=default_stem,
            default_table=default_table,
            allow_full_table=allow_full_table,
            page_row_count=page_row_count,
            total_row_count=total_row_count,
            subtitle=subtitle,
            all_scope_label=all_scope_label,
            page_scope_label=page_scope_label,
        ),
        _on_done,
    )


def selected_grid_cell(
    grid: DataTable,
    columns: Sequence[str],
    rows: Sequence[Sequence[Any]],
) -> tuple[str, Any] | None:
    """Return (column_name, raw_value) for the currently selected DataTable cell."""
    if not rows:
        return None
    row_idx = grid.cursor_row
    col_idx = grid.cursor_column
    if row_idx < 0 or row_idx >= len(rows) or col_idx < 0 or col_idx >= len(columns):
        return None
    return columns[col_idx], rows[row_idx][col_idx]


def raw_cell_text(value: Any) -> str:
    """Return un-truncated text representation for clipboard copy."""
    if value is None:
        return "NULL"
    if isinstance(value, (bytes, bytearray, memoryview)):
        return bytes(value).hex()
    return str(value)


def format_full_cell(value: Any) -> tuple[str, str | None]:
    """Return (display_text, optional_language) for full cell inspection."""
    if value is None:
        return "NULL", None
    if isinstance(value, (bytes, bytearray, memoryview)):
        return f"<BLOB {len(value)} bytes>\n{bytes(value).hex()}", None
    if isinstance(value, str):
        stripped = value.strip()
        if stripped.startswith(("{", "[")):
            try:
                parsed = json.loads(stripped)
            except json.JSONDecodeError:
                return value, None
            if isinstance(parsed, (dict, list)):
                return json.dumps(parsed, indent=2, ensure_ascii=False), "json"
        return value, None
    return str(value), None


def copy_cell_value(widget: Widget, value: Any) -> None:
    """Copy a cell's raw value to the system clipboard."""
    widget.app.copy_to_clipboard(raw_cell_text(value))
    widget.notify("Copied cell to clipboard.")
