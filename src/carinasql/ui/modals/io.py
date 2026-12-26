# Copyright (C) 2026 Minh Ha
# SPDX-License-Identifier: GPL-3.0-or-later
"""Export, streaming SQL script runner, and CSV batch import dialogs."""

from __future__ import annotations

import asyncio
import csv
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from rich.text import Text
from textual.app import ComposeResult
from textual.containers import Horizontal, Vertical
from textual.widgets import Button, Checkbox, DataTable, Input, Label, Select, Static

from carinasql.csv_import import (
    CsvInspection,
    auto_map_csv_columns,
    inspect_csv_file,
    iter_csv_import_rows,
)
from carinasql.db import (
    ColumnInfo,
    DatabaseDriver,
    DatabaseError,
    ImportResult,
    QueryCancelledError,
)
from carinasql.sql_utils import build_batch_insert_statement, qualify_table
from carinasql.ui.helpers import ExportFormat, format_cell
from carinasql.ui.modals.base import BaseModal, sanitize_filename_stem, validate_file_path
from carinasql.ui.modals.common import ConfirmSqlModal

_CSV_MAX_COLUMNS = 500


@dataclass(slots=True)
class ExportConfig:
    path: Path
    fmt: ExportFormat
    scope: Literal["all", "page"]
    table_name: str


class ExportModal(BaseModal[ExportConfig | None]):
    """Dialog to choose export format, scope, target table, and output path."""

    def __init__(
        self,
        *,
        default_stem: str,
        default_table: str,
        allow_full_table: bool = False,
        page_row_count: int = 0,
        total_row_count: int = 0,
        subtitle: str = "",
        all_scope_label: str = "",
        page_scope_label: str = "",
    ) -> None:
        super().__init__("Export Data")
        self._default_stem = default_stem
        self._default_table = default_table
        self._allow_full_table = allow_full_table
        self._page_row_count = page_row_count
        self._total_row_count = total_row_count
        self._subtitle = subtitle
        self._all_scope_label = all_scope_label
        self._page_scope_label = page_scope_label

    def compose_body(self) -> ComposeResult:
        if self._subtitle:
            yield Static(Text(self._subtitle), classes="modal-meta")
        yield Label("Format", classes="modal-label")
        yield Select[str](
            [
                ("CSV (.csv)", "csv"),
                ("JSON (.json)", "json"),
                ("SQL INSERT (.sql)", "sql"),
            ],
            value="csv",
            allow_blank=False,
            id="export-format",
        )
        if self._allow_full_table:
            all_label = (
                self._all_scope_label
                or f"All matching rows ({self._total_row_count} rows)"
            )
            page_label = (
                self._page_scope_label
                or f"Current page only ({self._page_row_count} rows)"
            )
            yield Label("Scope", classes="modal-label")
            yield Select[str](
                [
                    (all_label, "all"),
                    (page_label, "page"),
                ],
                value="all",
                allow_blank=False,
                id="export-scope",
            )
        with Vertical(id="export-table-field", classes="hidden"):
            yield Label("Target table", classes="modal-label")
            yield Input(value=self._default_table, id="export-table-input")
        yield Label("File path", classes="modal-label")
        safe_stem = sanitize_filename_stem(self._default_stem)
        yield Input(
            value=str(Path.cwd() / f"{safe_stem}.csv"),
            id="export-path-input",
        )
        yield Static("", id="export-status", classes="modal-status")

    def compose_buttons(self) -> ComposeResult:
        yield Button("Cancel", id="btn-export-cancel")
        yield Button("Export", id="btn-export-ok", classes="btn-primary")

    def on_mount(self) -> None:
        self.query_one("#export-path-input", Input).focus()

    def on_select_changed(self, event: Select.Changed) -> None:
        if event.select.id != "export-format":
            return
        fmt = str(event.value)
        table_field = self.query_one("#export-table-field", Vertical)
        if fmt == "sql":
            table_field.remove_class("hidden")
        else:
            table_field.add_class("hidden")
        path_input = self.query_one("#export-path-input", Input)
        raw = path_input.value.strip()
        if raw:
            ext = f".{fmt}"
            path_obj = Path(raw)
            if path_obj.suffix.lower() in (".csv", ".json", ".sql"):
                path_input.value = str(path_obj.with_suffix(ext))
            else:
                path_input.value = raw + ext

    def _submit(self) -> None:
        fmt_val = str(self.query_one("#export-format", Select).value)
        fmt: ExportFormat = fmt_val if fmt_val in ("csv", "json", "sql") else "csv"  # type: ignore[assignment]
        raw_path = self.query_one("#export-path-input", Input).value.strip()
        path, error = validate_file_path(raw_path, must_exist=False)
        if error is not None or path is None:
            self.set_status("#export-status", error or "Invalid path.", "error")
            return
        table_name = self.query_one("#export-table-input", Input).value.strip()
        if fmt == "sql" and not table_name:
            self.set_status("#export-status", "Target table cannot be empty for SQL export.", "error")
            return
        scope: Literal["all", "page"] = "page"
        if self._allow_full_table:
            scope_val = str(self.query_one("#export-scope", Select).value)
            scope = "all" if scope_val == "all" else "page"
        config = ExportConfig(
            path=path,
            fmt=fmt,
            scope=scope,
            table_name=table_name or self._default_table,
        )
        if path.exists():
            def _on_overwrite(confirmed: bool | None) -> None:
                if confirmed:
                    self.dismiss(config)

            self.app.push_screen(
                ConfirmSqlModal(
                    "Overwrite File",
                    f"Overwrite existing file?\n{path}",
                    confirm_label="Overwrite",
                    confirm_classes="btn-danger",
                ),
                _on_overwrite,
            )
            return
        self.dismiss(config)

    def on_input_changed(self, event: Input.Changed) -> None:
        if event.input.id in ("export-path-input", "export-table-input"):
            self.set_status("#export-status", "")

    def on_input_submitted(self, event: Input.Submitted) -> None:
        if event.input.id in ("export-path-input", "export-table-input"):
            self._submit()

    def on_button_pressed(self, event: Button.Pressed) -> None:
        if event.button.id == "btn-export-cancel":
            self.dismiss(None)
        elif event.button.id == "btn-export-ok":
            self._submit()


@dataclass(slots=True)
class RunScriptConfig:
    path: Path
    transactional: bool


class RunScriptModal(BaseModal[RunScriptConfig | None]):
    """Dialog to choose a .sql script file and transaction mode for streaming execution."""

    dialog_classes = "modal-dialog modal-wide"

    def __init__(self, default_path: Path, *, subtitle: str = "") -> None:
        super().__init__("Run SQL Script")
        self._default_path = default_path
        self._subtitle = subtitle

    def compose_body(self) -> ComposeResult:
        if self._subtitle:
            yield Static(Text(self._subtitle), classes="modal-meta")
        yield Label("SQL script file", classes="modal-label")
        yield Input(value=str(self._default_path), id="script-path-input")
        yield Label("Transaction mode", classes="modal-label")
        yield Select[str](
            [
                ("Single transaction (rollback all on error)", "single"),
                ("Commit each statement (stop on error)", "per_statement"),
            ],
            value="single",
            allow_blank=False,
            id="script-txn-mode",
        )
        yield Static("", id="script-status", classes="modal-status")

    def compose_buttons(self) -> ComposeResult:
        yield Button("Cancel", id="btn-script-cancel")
        yield Button("Run Script", id="btn-script-ok", classes="btn-primary")

    def on_mount(self) -> None:
        self.query_one("#script-path-input", Input).focus()

    def _submit(self) -> None:
        raw = self.query_one("#script-path-input", Input).value.strip()
        path, error = validate_file_path(raw, must_exist=True)
        if error is not None or path is None:
            self.set_status("#script-status", error or "Invalid path.", "error")
            return
        mode = str(self.query_one("#script-txn-mode", Select).value)
        self.dismiss(RunScriptConfig(path=path, transactional=(mode == "single")))

    def on_input_changed(self, event: Input.Changed) -> None:
        if event.input.id == "script-path-input":
            self.set_status("#script-status", "")

    def on_input_submitted(self, event: Input.Submitted) -> None:
        if event.input.id == "script-path-input":
            self._submit()

    def on_button_pressed(self, event: Button.Pressed) -> None:
        if event.button.id == "btn-script-cancel":
            self.dismiss(None)
        elif event.button.id == "btn-script-ok":
            self._submit()


class CsvImportModal(BaseModal[ImportResult | None]):
    """Dialog to inspect, map, preview, and batch-import a CSV file into a table."""

    dialog_classes = "modal-dialog modal-xl modal-csv-import"
    BINDINGS = [
        ("alt+c", "cancel_import", "Cancel Import"),
    ]

    def __init__(
        self,
        *,
        driver: DatabaseDriver,
        schema: str,
        table: str,
        columns: list[ColumnInfo],
        default_path: Path | None = None,
    ) -> None:
        super().__init__(f"Import CSV: {table}")
        self._driver = driver
        self._schema = schema
        self._table = table
        self._columns = list(columns)
        self._default_path = default_path or (Path.cwd() / f"{table}.csv")
        self._col_by_name = {col.name: col for col in self._columns}
        self._loaded_path: Path | None = None
        self._inspection: CsvInspection | None = None
        self._importing = False
        self._reloading_options = False

    def compose_body(self) -> ComposeResult:
        target = qualify_table(self._schema, self._table, self._driver.dialect)
        yield Static(Text(f"Target: {target} ({self._driver.dialect})"), classes="modal-meta")
        with Horizontal(classes="csv-path-row"):
            yield Input(
                value=str(self._default_path),
                placeholder="/path/to/data.csv",
                id="csv-path-input",
            )
            yield Button("Load", id="btn-csv-load")
        with Horizontal(classes="csv-options-row"):
            yield Select[str](
                [
                    ("Auto", "auto"),
                    ("Comma (,)", ","),
                    ("Semicolon (;)", ";"),
                    ("Tab (\\t)", "\t"),
                    ("Pipe (|)", "|"),
                ],
                value="auto",
                allow_blank=False,
                id="csv-delimiter",
            )
            yield Input(value="500", placeholder="500", id="csv-batch-size")
            yield Checkbox("Header", value=True, id="csv-has-header")
            yield Checkbox("Empty->NULL", value=True, id="csv-empty-null")
        yield Label("Column Mapping (CSV -> Table)", classes="modal-label")
        yield Vertical(id="csv-mapping-list")
        yield Label("Preview", classes="modal-label")
        yield DataTable(id="csv-preview-table", cursor_type="row", zebra_stripes=True)
        yield Static("", id="csv-sql-preview", classes="modal-meta")
        yield Static(
            "Enter a CSV path and click Load (or press Enter).",
            id="csv-import-status",
            classes="modal-status",
        )

    def compose_buttons(self) -> ComposeResult:
        yield Button("Cancel", id="btn-csv-cancel")
        yield Button("Import", id="btn-csv-ok", classes="btn-primary", disabled=True)

    def on_mount(self) -> None:
        self.query_one("#csv-path-input", Input).focus()

    def _set_status(self, message: str, kind: str = "") -> None:
        self.set_status("#csv-import-status", message, kind)

    def _invalidate_loaded(self) -> None:
        self._loaded_path = None
        self._inspection = None
        if self.is_mounted:
            self.query_one("#btn-csv-ok", Button).disabled = True
            self.query_one("#csv-sql-preview", Static).update(Text(""))
            self.query_one("#csv-preview-table", DataTable).clear(columns=True)

    def _set_controls_disabled(self, disabled: bool) -> None:
        for selector in (
            "#csv-path-input",
            "#btn-csv-load",
            "#csv-delimiter",
            "#csv-batch-size",
            "#csv-has-header",
            "#csv-empty-null",
            "#btn-csv-ok",
        ):
            self.query_one(selector).disabled = disabled
        for sel in self.query(".csv-map-target"):
            sel.disabled = disabled

    def _collect_mapping(self) -> tuple[list[tuple[int, ColumnInfo]], str | None]:
        mapping: list[tuple[int, ColumnInfo]] = []
        seen: set[str] = set()
        for idx, sel in enumerate(self.query(".csv-map-target")):
            target_name = str(sel.value)
            if not target_name:
                continue
            if target_name in seen:
                return [], f"Duplicate target column mapping: {target_name}"
            col = self._col_by_name.get(target_name)
            if col is None:
                continue
            seen.add(target_name)
            mapping.append((idx, col))
        if not mapping:
            return [], "Map at least one CSV column to a table column."
        return mapping, None

    def _refresh_sql_preview(self) -> bool:
        mapping, error = self._collect_mapping()
        sql_box = self.query_one("#csv-sql-preview", Static)
        import_btn = self.query_one("#btn-csv-ok", Button)
        if error is not None or self._inspection is None:
            sql_box.update(Text(""))
            if error is not None and self._inspection is not None:
                self._set_status(error, "error")
            import_btn.disabled = True
            return False
        _, preview = build_batch_insert_statement(
            self._driver.dialect,
            self._schema,
            self._table,
            [col.name for _, col in mapping],
        )
        sql_box.update(Text(preview))
        status_box = self.query_one("#csv-import-status", Static)
        if status_box.has_class("error"):
            self._set_status("")
        import_btn.disabled = self._importing
        return True

    def _format_delimiter_label(self, delimiter: str) -> str:
        if delimiter == "\t":
            return "TAB"
        return repr(delimiter)

    async def _load_csv_file(self) -> None:
        if self._importing:
            return
        raw_path = self.query_one("#csv-path-input", Input).value.strip()
        path, error = validate_file_path(raw_path, must_exist=True)
        if error is not None or path is None:
            self._invalidate_loaded()
            self._set_status(error or "CSV file path cannot be empty.", "error")
            return
        delim_val = str(self.query_one("#csv-delimiter", Select).value)
        has_header = self.query_one("#csv-has-header", Checkbox).value
        try:
            inspection = await asyncio.to_thread(
                inspect_csv_file,
                path,
                delimiter=delim_val,
                has_header=has_header,
            )
        except (OSError, UnicodeDecodeError, csv.Error) as exc:
            if self.is_mounted:
                self._invalidate_loaded()
                self._set_status(f"Failed to read CSV: {exc}", "error")
            return
        if not self.is_mounted:
            return
        if len(inspection.headers) > _CSV_MAX_COLUMNS:
            self._invalidate_loaded()
            self._set_status(
                f"CSV has {len(inspection.headers)} columns (max {_CSV_MAX_COLUMNS}).",
                "error",
            )
            return

        self._loaded_path = path
        self._inspection = inspection
        self._reloading_options = True
        try:
            mapping_box = self.query_one("#csv-mapping-list", Vertical)
            await mapping_box.remove_children()
            target_options: list[tuple[str, str]] = [("-- Skip --", "")]
            target_options.extend((f"{c.name} ({c.data_type})", c.name) for c in self._columns)
            auto_targets = auto_map_csv_columns(
                inspection.headers,
                self._columns,
                has_header=has_header,
            )
            rows_to_mount: list[Horizontal] = []
            for idx, (header, target_col) in enumerate(
                zip(inspection.headers, auto_targets, strict=True)
            ):
                rows_to_mount.append(
                    Horizontal(
                        Static(Text(f"{idx + 1}. {header}"), classes="csv-map-src"),
                        Select[str](
                            target_options,
                            value=target_col,
                            allow_blank=False,
                            classes="csv-map-target",
                            id=f"csv-map-{idx}",
                        ),
                        classes="csv-map-row",
                    )
                )
            if rows_to_mount:
                await mapping_box.mount(*rows_to_mount)

            preview_grid = self.query_one("#csv-preview-table", DataTable)
            preview_grid.clear(columns=True)
            if inspection.headers:
                for col_idx, header in enumerate(inspection.headers):
                    preview_grid.add_column(Text(header), key=str(col_idx))
                for row in inspection.preview_rows:
                    padded = [
                        Text(format_cell(row[i] if i < len(row) else "", max_len=24))
                        for i in range(len(inspection.headers))
                    ]
                    preview_grid.add_row(*padded)
        finally:
            self._reloading_options = False

        if not inspection.headers:
            self._set_status("CSV file is empty.", "error")
            self.query_one("#btn-csv-ok", Button).disabled = True
            self.query_one("#csv-sql-preview", Static).update(Text(""))
            return

        row_info = (
            f"{inspection.estimated_rows} rows"
            if inspection.estimated_rows is not None
            else f"{inspection.file_size / (1024 * 1024):.1f} MB"
        )
        ok = self._refresh_sql_preview()
        if ok:
            self._set_status(
                f"Loaded {path.name}: {len(inspection.headers)} cols, {row_info}, "
                f"delim={self._format_delimiter_label(inspection.delimiter)}",
                "ok",
            )

    def _on_import_progress(self, inserted: int) -> None:
        if self.is_mounted and self._importing:
            self._set_status(f"Importing: {inserted} row(s) staged... (Alt+C to cancel)")

    async def _run_import(self) -> None:
        if self._importing or self._loaded_path is None or self._inspection is None:
            return
        mapping, error = self._collect_mapping()
        if error is not None:
            self._set_status(error, "error")
            return
        raw_batch = self.query_one("#csv-batch-size", Input).value.strip() or "500"
        try:
            batch_size = int(raw_batch)
        except ValueError:
            self._set_status("Batch size must be a positive integer.", "error")
            return
        if batch_size <= 0:
            self._set_status("Batch size must be a positive integer.", "error")
            return

        has_header = self.query_one("#csv-has-header", Checkbox).value
        empty_as_null = self.query_one("#csv-empty-null", Checkbox).value
        delimiter = self._inspection.delimiter
        csv_path = self._loaded_path
        target_cols = [col.name for _, col in mapping]

        self._importing = True
        self._set_controls_disabled(True)
        self._set_status("Importing... (Alt+C to cancel)")
        app = self.app
        try:
            def _progress(n: int) -> None:
                if not self.is_mounted:
                    return
                try:
                    app.call_from_thread(self._on_import_progress, n)
                except RuntimeError:
                    pass

            def _do_import() -> ImportResult:
                row_iter = iter_csv_import_rows(
                    csv_path,
                    delimiter=delimiter,
                    has_header=has_header,
                    column_mapping=mapping,
                    empty_as_null=empty_as_null,
                    dialect=self._driver.dialect,
                )
                return self._driver.import_rows(
                    self._schema,
                    self._table,
                    target_cols,
                    row_iter,
                    batch_size=batch_size,
                    on_progress=_progress,
                )

            result = await asyncio.to_thread(_do_import)
        except QueryCancelledError:
            self._importing = False
            if self.is_mounted:
                self._set_controls_disabled(False)
                self._set_status("Import cancelled (rolled back).", "error")
            return
        except (DatabaseError, OSError, UnicodeDecodeError, csv.Error, ValueError) as exc:
            self._importing = False
            if self.is_mounted:
                self._set_controls_disabled(False)
                self._set_status(str(exc), "error")
            return

        self._importing = False
        if self.is_mounted:
            self.dismiss(result)

    def _request_cancel(self) -> None:
        self._set_status("Cancelling...")
        self.run_worker(asyncio.to_thread(self._driver.cancel_query), exclusive=False)

    def action_cancel_import(self) -> None:
        if self._importing:
            self._request_cancel()

    def action_cancel(self) -> None:
        if self._importing:
            self._request_cancel()
            return
        self.dismiss(None)

    def on_select_changed(self, event: Select.Changed) -> None:
        if self._reloading_options or self._importing:
            return
        if event.select.id == "csv-delimiter" and self._loaded_path is not None:
            self.run_worker(self._load_csv_file(), exclusive=True)
        elif event.select.has_class("csv-map-target"):
            self._refresh_sql_preview()

    def on_checkbox_changed(self, event: Checkbox.Changed) -> None:
        if self._reloading_options or self._importing:
            return
        if event.checkbox.id == "csv-has-header" and self._loaded_path is not None:
            self.run_worker(self._load_csv_file(), exclusive=True)

    def on_input_changed(self, event: Input.Changed) -> None:
        if self._importing or self._reloading_options:
            return
        if event.input.id == "csv-path-input" and self._loaded_path is not None:
            current = event.value.strip()
            if not current or Path(current).expanduser() != self._loaded_path:
                self._invalidate_loaded()
                self._set_status("Path changed; click Load to inspect the new file.")

    def on_input_submitted(self, event: Input.Submitted) -> None:
        if event.input.id == "csv-path-input":
            self.run_worker(self._load_csv_file(), exclusive=True)
        elif event.input.id == "csv-batch-size" and not self.query_one("#btn-csv-ok", Button).disabled:
            self.run_worker(self._run_import(), exclusive=True)

    def on_button_pressed(self, event: Button.Pressed) -> None:
        if event.button.id == "btn-csv-cancel":
            self.action_cancel()
        elif event.button.id == "btn-csv-load":
            self.run_worker(self._load_csv_file(), exclusive=True)
        elif event.button.id == "btn-csv-ok":
            self.run_worker(self._run_import(), exclusive=True)
