# Copyright (C) 2026 Minh Ha
# SPDX-License-Identifier: GPL-3.0-or-later
"""CSV inspection, column auto-mapping, value coercion, and streaming row iteration."""

from __future__ import annotations

import csv
import math
import re
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from carinasql.db import ColumnInfo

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


_BASE_TYPE_RE = re.compile(r"\(.*\)$")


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
    if t.startswith(("enum(", "set(")) or t.endswith("[]"):
        return raw
    if t == "tinyint(1)":
        lower = raw.strip().lower()
        if lower in _TINYINT_TRUE_TOKENS:
            return 1
        if lower in _TINYINT_FALSE_TOKENS:
            return 0
    base_t = _BASE_TYPE_RE.sub("", t).strip()
    if "bool" in base_t:
        lower = raw.strip().lower()
        if lower in _BOOL_TRUE_TOKENS:
            return True
        if lower in _BOOL_FALSE_TOKENS:
            return False
        raise ValueError(f"Invalid boolean {raw!r}")
    if any(tok in base_t for tok in ("int", "serial")) and "point" not in base_t and "interval" not in base_t:
        try:
            return int(raw.strip())
        except ValueError as exc:
            raise ValueError(f"Invalid integer {raw!r}") from exc
    if any(tok in base_t for tok in ("numeric", "decimal", "dec", "fixed")):
        try:
            dec = Decimal(raw.strip())
        except InvalidOperation as exc:
            raise ValueError(f"Invalid decimal {raw!r}") from exc
        if not dec.is_finite():
            raise ValueError(f"Non-finite decimal {raw!r}")
        # Python's sqlite3 driver rejects Decimal parameters directly.
        return str(dec) if dialect == "sqlite" else dec
    if any(tok in base_t for tok in ("real", "float", "double")):
        try:
            val = float(raw.strip())
        except ValueError as exc:
            raise ValueError(f"Invalid float {raw!r}") from exc
        if not math.isfinite(val):
            raise ValueError(f"Non-finite float {raw!r}")
        return val
    if any(tok in base_t for tok in ("blob", "bytea", "binary", "varbinary")):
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
            for row in reader:
                if row:
                    break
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
