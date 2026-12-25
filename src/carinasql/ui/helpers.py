"""Shared UI helpers for SQL highlighting detection and CSV export."""

from __future__ import annotations

import csv
import importlib.util
from collections.abc import Sequence
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from textual.widget import Widget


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


def prompt_export_csv(
    widget: Widget,
    columns: Sequence[str],
    rows: Sequence[Sequence[Any]],
    default_filename: str,
) -> None:
    """Open ExportCsvModal and write rows on confirmation."""
    from carinasql.ui.modals import ExportCsvModal

    if not columns:
        widget.notify("No data loaded to export.", severity="warning")
        return
    default_path = Path.cwd() / default_filename

    def _on_export(path: Path | None) -> None:
        if path is None:
            return
        try:
            count = export_rows_to_csv(path, columns, rows)
        except OSError as exc:
            widget.notify(f"Export failed: {exc}", severity="error")
            return
        widget.notify(f"Exported {count} rows to {path}")

    widget.app.push_screen(ExportCsvModal(default_path), _on_export)
