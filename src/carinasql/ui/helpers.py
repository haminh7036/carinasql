"""Shared UI helpers for SQL highlighting detection and CSV export."""

from __future__ import annotations

import csv
import importlib.util
from pathlib import Path
from typing import Any, Sequence


def detect_sql_language() -> str | None:
    """Return 'sql' when tree-sitter SQL grammar is installed, else None."""
    if (
        importlib.util.find_spec("tree_sitter") is not None
        and importlib.util.find_spec("tree_sitter_sql") is not None
    ):
        return "sql"
    return None


def export_rows_to_csv(
    path: Path,
    columns: Sequence[str],
    rows: Sequence[Sequence[Any]],
) -> int:
    """Write tabular results to a UTF-8 CSV file and return row count written."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="") as fh:
        writer = csv.writer(fh)
        writer.writerow(columns)
        for row in rows:
            writer.writerow(["" if val is None else val for val in row])
    return len(rows)
