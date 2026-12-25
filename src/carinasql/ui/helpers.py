"""Shared UI helpers for SQL highlighting detection and tabular export."""

from __future__ import annotations

import csv
import importlib.util
import json
import math
from collections.abc import Callable, Iterable, Iterator, Sequence
from dataclasses import dataclass
from datetime import date, datetime, time
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

from carinasql.sql_utils import format_sql_export_literal, qualify_table, quote_ident

if TYPE_CHECKING:
    from textual.widget import Widget
    from textual.widgets import DataTable

    from carinasql.config import ConnectionProfile
    from carinasql.db import ColumnInfo
    from carinasql.ui.modals import ExportConfig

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


def export_rows_to_csv(
    path: Path,
    columns: Sequence[str],
    rows: Iterable[Sequence[Any]],
) -> int:
    """Write tabular results to a UTF-8 CSV file and return row count written."""
    path.parent.mkdir(parents=True, exist_ok=True)
    count = 0
    with path.open("w", encoding="utf-8", newline="") as fh:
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
    """Stream tabular results to a UTF-8 JSON array file and return row count written."""
    path.parent.mkdir(parents=True, exist_ok=True)
    keys = _unique_json_keys(columns)
    count = 0
    with path.open("w", encoding="utf-8") as fh:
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
    """Stream tabular results as dialect-quoted INSERT INTO statements."""
    path.parent.mkdir(parents=True, exist_ok=True)
    target = qualify_table(schema, table, dialect)
    col_list = ", ".join(quote_ident(col, dialect) for col in columns)
    count = 0
    with path.open("w", encoding="utf-8") as fh:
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


_CSV_MAX_EXACT_COUNT_BYTES = 1_048_576
_CSV_SNIFF_DELIMITERS = ",;\t|"
_BOOL_TRUE_TOKENS = frozenset({"true", "t", "1", "yes", "y"})
_BOOL_FALSE_TOKENS = frozenset({"false", "f", "0", "no", "n"})
_TINYINT_TRUE_TOKENS = frozenset({"true", "t", "yes", "y"})
_TINYINT_FALSE_TOKENS = frozenset({"false", "f", "no", "n"})


@dataclass(slots=True)
class CsvInspection:
    delimiter: str
    headers: list[str]
    preview_rows: list[list[str]]
    estimated_rows: int | None
    file_size: int


def inspect_csv_file(
    path: Path,
    *,
    delimiter: str = "auto",
    has_header: bool = True,
    preview_limit: int = 5,
) -> CsvInspection:
    """Inspect CSV delimiter, headers, preview rows, and row count without full buffering."""
    file_size = path.stat().st_size
    preview_rows: list[list[str]] = []
    headers: list[str] = []
    count_exact = file_size <= _CSV_MAX_EXACT_COUNT_BYTES
    row_count = 0

    with path.open("r", encoding="utf-8-sig", newline="") as fh:
        if delimiter == "auto":
            sample = fh.read(8192)
            fh.seek(0)
            if sample:
                try:
                    resolved = csv.Sniffer().sniff(sample, delimiters=_CSV_SNIFF_DELIMITERS).delimiter
                except csv.Error:
                    resolved = ","
            else:
                resolved = ","
        else:
            resolved = delimiter

        reader = csv.reader(fh, delimiter=resolved)
        first_row: list[str] | None = None
        for row in reader:
            if row:
                first_row = row
                break
        if first_row is None:
            return CsvInspection(
                delimiter=resolved,
                headers=[],
                preview_rows=[],
                estimated_rows=0,
                file_size=file_size,
            )

        if has_header:
            headers = [
                cell.strip() or f"Column {idx + 1}"
                for idx, cell in enumerate(first_row)
            ]
        else:
            headers = [f"Column {idx + 1}" for idx in range(len(first_row))]
            if len(preview_rows) < preview_limit:
                preview_rows.append(list(first_row))
            row_count += 1

        for row in reader:
            if not row:
                continue
            row_count += 1
            if len(preview_rows) < preview_limit:
                preview_rows.append(list(row))
            elif not count_exact:
                break

    return CsvInspection(
        delimiter=resolved,
        headers=headers,
        preview_rows=preview_rows,
        estimated_rows=row_count if count_exact else None,
        file_size=file_size,
    )


def auto_map_csv_columns(
    csv_headers: Sequence[str],
    table_columns: Sequence[ColumnInfo],
    *,
    has_header: bool = True,
) -> list[str]:
    """Return target column names (or '' to skip) mapped from CSV headers."""
    used: set[str] = set()
    mapped: list[str] = []
    if has_header:
        lookup = {col.name.lower(): col.name for col in table_columns}
        for header in csv_headers:
            target = lookup.get(header.strip().lower(), "")
            if target and target not in used:
                used.add(target)
                mapped.append(target)
            else:
                mapped.append("")
        return mapped
    for idx in range(len(csv_headers)):
        if idx < len(table_columns):
            mapped.append(table_columns[idx].name)
        else:
            mapped.append("")
    return mapped


def coerce_csv_value(
    raw: str,
    col: ColumnInfo,
    *,
    empty_as_null: bool = True,
    dialect: str = "sqlite",
) -> Any:
    """Coerce a raw CSV cell string to the appropriate DB parameter value."""
    if raw == "":
        return None if empty_as_null else ""
    t = col.data_type.lower().strip()
    if "bool" in t:
        lower = raw.strip().lower()
        if lower in _BOOL_TRUE_TOKENS:
            return True
        if lower in _BOOL_FALSE_TOKENS:
            return False
        raise ValueError(f"Invalid boolean {raw!r}")
    if t == "tinyint(1)":
        lower = raw.strip().lower()
        if lower in _TINYINT_TRUE_TOKENS:
            return 1
        if lower in _TINYINT_FALSE_TOKENS:
            return 0
    if any(tok in t for tok in ("int", "serial")) and "point" not in t and "interval" not in t:
        try:
            return int(raw.strip())
        except ValueError as exc:
            raise ValueError(f"Invalid integer {raw!r}") from exc
    if any(tok in t for tok in ("numeric", "decimal", "dec", "fixed")):
        try:
            dec = Decimal(raw.strip())
        except InvalidOperation as exc:
            raise ValueError(f"Invalid decimal {raw!r}") from exc
        if not dec.is_finite():
            raise ValueError(f"Non-finite decimal {raw!r}")
        # Python's sqlite3 driver rejects Decimal parameters directly.
        return str(dec) if dialect == "sqlite" else dec
    if any(tok in t for tok in ("real", "float", "double")):
        try:
            val = float(raw.strip())
        except ValueError as exc:
            raise ValueError(f"Invalid float {raw!r}") from exc
        if not math.isfinite(val):
            raise ValueError(f"Non-finite float {raw!r}")
        return val
    if any(tok in t for tok in ("blob", "bytea", "binary", "varbinary")):
        cleaned = raw.strip()
        if cleaned.startswith(("0x", "0X", "\\x")):
            cleaned = cleaned[2:]
        if cleaned and len(cleaned) % 2 == 0:
            try:
                return bytes.fromhex(cleaned)
            except ValueError:
                pass
        return raw.encode("utf-8")
    return raw


def iter_csv_import_rows(
    path: Path,
    *,
    delimiter: str,
    has_header: bool,
    column_mapping: Sequence[tuple[int, ColumnInfo]],
    empty_as_null: bool = True,
    dialect: str = "sqlite",
) -> Iterator[tuple[int, tuple[Any, ...]]]:
    """Stream coerced (1-based row_number, param_tuple) items from a CSV file."""
    with path.open("r", encoding="utf-8-sig", newline="") as fh:
        reader = csv.reader(fh, delimiter=delimiter)
        if has_header:
            next(reader, None)
        for row_num, raw_row in enumerate(reader, start=1):
            if not raw_row:
                continue
            vals: list[Any] = []
            for csv_idx, col in column_mapping:
                cell = raw_row[csv_idx] if csv_idx < len(raw_row) else ""
                try:
                    vals.append(
                        coerce_csv_value(
                            cell,
                            col,
                            empty_as_null=empty_as_null,
                            dialect=dialect,
                        )
                    )
                except ValueError as exc:
                    raise ValueError(f"Row {row_num} ({col.name}): {exc}") from exc
            yield (row_num, tuple(vals))
