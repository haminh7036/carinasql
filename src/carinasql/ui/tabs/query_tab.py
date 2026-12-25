"""Independent SQL query editor and results tab pane."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

from rich.text import Text
from textual.app import ComposeResult
from textual.containers import Horizontal, Vertical
from textual.widgets import Button, DataTable, Static, TabPane, TextArea

from carinasql.db import DatabaseDriver, DatabaseError, QueryResult
from carinasql.sql_utils import format_cell
from carinasql.ui.helpers import detect_sql_language, export_rows_to_csv
from carinasql.ui.modals import ExportCsvModal


class QueryTabPane(TabPane):
    """Workspace tab with its own SQL editor, history, and result grid."""

    BINDINGS = [
        ("f5", "run_query", "Run SQL"),
        ("ctrl+r", "run_query", "Run SQL"),
        ("alt+up", "history_prev", "Prev query"),
        ("alt+down", "history_next", "Next query"),
    ]

    def __init__(
        self,
        *,
        pane_id: str,
        title: str,
        connection_id: str,
        driver: DatabaseDriver,
        initial_sql: str = "",
    ) -> None:
        super().__init__(title, id=pane_id)
        self.pane_id = pane_id
        self.connection_id = connection_id
        self.driver = driver
        self._initial_sql = initial_sql

        self.columns: list[str] = []
        self.raw_rows: list[tuple[Any, ...]] = []
        self._history: list[str] = []
        self._history_index: int = -1

        self._editor_id = f"{pane_id}-editor"
        self._run_id = f"{pane_id}-run"
        self._clear_id = f"{pane_id}-clear"
        self._export_id = f"{pane_id}-export"
        self._status_id = f"{pane_id}-status"
        self._error_id = f"{pane_id}-error"
        self._grid_id = f"{pane_id}-grid"

    def compose(self) -> ComposeResult:
        sql_lang = detect_sql_language()
        with Vertical(classes="query-layout"):
            yield TextArea(
                self._initial_sql,
                id=self._editor_id,
                language=sql_lang,
                show_line_numbers=True,
                classes="query-editor",
            )
            with Horizontal(classes="query-toolbar"):
                yield Button("Run (F5)", id=self._run_id, classes="btn-primary")
                yield Button("Clear", id=self._clear_id)
                yield Button("Export CSV", id=self._export_id)
                yield Static(
                    Text(f"[{self.driver.profile.name} · {self.driver.dialect}]"),
                    classes="query-conn-label",
                )
                yield Static("Ready", id=self._status_id, classes="query-status")
            yield Static("", id=self._error_id, classes="query-error")
            yield DataTable(
                id=self._grid_id,
                cursor_type="cell",
                zebra_stripes=True,
                classes="query-grid",
            )

    def get_sql_to_run(self) -> str:
        editor = self.query_one(f"#{self._editor_id}", TextArea)
        selected = editor.selected_text.strip()
        return selected if selected else editor.text.strip()

    async def action_run_query(self) -> None:
        await self.execute_current_query()

    async def execute_current_query(self) -> None:
        sql = self.get_sql_to_run()
        status = self.query_one(f"#{self._status_id}", Static)
        error_box = self.query_one(f"#{self._error_id}", Static)
        grid = self.query_one(f"#{self._grid_id}", DataTable)

        if not sql:
            status.update("Empty query.")
            return

        if not self._history or self._history[-1] != sql:
            self._history.append(sql)
        self._history_index = len(self._history)

        status.update("Running...")
        try:
            result: QueryResult = await asyncio.to_thread(self.driver.execute_query, sql)
        except DatabaseError as exc:
            error_box.update(f"Error: {exc}")
            error_box.add_class("visible")
            status.update("Failed")
            self.columns = []
            self.raw_rows = []
            grid.clear(columns=True)
            return

        error_box.update("")
        error_box.remove_class("visible")
        status.update(result.message)

        grid.clear(columns=True)
        if result.is_tabular:
            self.columns = result.columns
            self.raw_rows = result.rows
            for col in result.columns:
                grid.add_column(col, key=col)
            for idx, row in enumerate(result.rows):
                grid.add_row(*(format_cell(v) for v in row), key=str(idx))
        else:
            self.columns = []
            self.raw_rows = []

    def action_history_prev(self) -> None:
        if not self._history:
            return
        if self._history_index <= 0:
            self._history_index = 0
        else:
            self._history_index -= 1
        self.query_one(f"#{self._editor_id}", TextArea).load_text(
            self._history[self._history_index]
        )

    def action_history_next(self) -> None:
        if not self._history:
            return
        if self._history_index < len(self._history) - 1:
            self._history_index += 1
            self.query_one(f"#{self._editor_id}", TextArea).load_text(
                self._history[self._history_index]
            )
        else:
            self._history_index = len(self._history)
            self.query_one(f"#{self._editor_id}", TextArea).load_text("")

    def open_export_csv(self) -> None:
        if not self.columns:
            self.notify("No query results to export.", severity="warning")
            return
        default_path = Path.cwd() / "query_result.csv"

        def _on_export(path: Path | None) -> None:
            if path is None:
                return
            try:
                count = export_rows_to_csv(path, self.columns, self.raw_rows)
            except OSError as exc:
                self.notify(f"Export failed: {exc}", severity="error")
                return
            self.notify(f"Exported {count} rows to {path}")

        self.app.push_screen(ExportCsvModal(default_path), _on_export)

    async def on_button_pressed(self, event: Button.Pressed) -> None:
        bid = event.button.id
        if bid == self._run_id:
            await self.execute_current_query()
        elif bid == self._clear_id:
            editor = self.query_one(f"#{self._editor_id}", TextArea)
            editor.load_text("")
            self.query_one(f"#{self._grid_id}", DataTable).clear(columns=True)
            self.query_one(f"#{self._error_id}", Static).remove_class("visible")
            self.query_one(f"#{self._status_id}", Static).update("Ready")
            self.columns = []
            self.raw_rows = []
            editor.focus()
        elif bid == self._export_id:
            self.open_export_csv()
