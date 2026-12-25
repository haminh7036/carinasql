"""Independent SQL query editor and results tab pane."""

from __future__ import annotations

import asyncio
import re
from collections.abc import Callable
from pathlib import Path
from typing import Any

from rich.text import Text
from textual import events
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical
from textual.widget import Widget
from textual.widgets import Button, DataTable, Input, OptionList, Static, TabPane, TextArea
from textual.widgets.option_list import Option

from carinasql.db import DatabaseDriver, DatabaseError, QueryResult
from carinasql.sql_complete import CompletionItem, SchemaCatalog, get_completions
from carinasql.sql_utils import format_cell, split_sql_statements, statement_at_offset
from carinasql.state import HistoryStore
from carinasql.ui.helpers import (
    copy_cell_value,
    detect_sql_language,
    prompt_export_csv,
    selected_grid_cell,
)
from carinasql.ui.modals import CellDetailModal, FilePathModal, QueryHistoryModal

_NAV_HIDE_KEYS = frozenset(
    {"left", "right", "home", "end", "up", "down", "pageup", "pagedown", "enter"}
)
_LEADING_COMMENTS_RE = re.compile(r"^(?:\s+|--[^\n]*(?:\n|$)|/\*.*?\*/)*", re.DOTALL)
_DDL_START_RE = re.compile(r"^(?:CREATE|ALTER|DROP)\b", re.IGNORECASE)


def _contains_ddl(sql: str, dialect: str) -> bool:
    for _, _, stmt in split_sql_statements(sql, dialect=dialect):
        stripped = _LEADING_COMMENTS_RE.sub("", stmt)
        if _DDL_START_RE.match(stripped):
            return True
    return False


class SqlTextArea(TextArea):
    """SQL TextArea with schema-aware autocomplete key handling."""

    def __init__(
        self,
        text: str = "",
        *,
        pane: QueryTabPane,
        language: str | None = None,
        show_line_numbers: bool = True,
        classes: str = "query-editor",
    ) -> None:
        super().__init__(
            text,
            language=language,
            tab_behavior="indent",
            show_line_numbers=show_line_numbers,
            classes=classes,
        )
        self._pane = pane

    def check_consume_key(self, key: str, character: str | None = None) -> bool:
        if key == "tab" or key in ("ctrl+space", "ctrl+@"):
            return True
        if key == "shift+tab" and self._pane.completion_active():
            return True
        return super().check_consume_key(key, character)

    def _cursor_in_leading_whitespace(self) -> bool:
        row, col = self.cursor_location
        lines = self.text.splitlines()
        if row < 0 or row >= len(lines):
            return True
        return lines[row][:col].strip() == ""

    async def _on_key(self, event: events.Key) -> None:
        key = event.key
        if key in ("ctrl+space", "ctrl+@"):
            event.stop()
            event.prevent_default()
            self._pane.trigger_completion(explicit=True)
            return

        if key == "tab":
            if self._pane.completion_active():
                event.stop()
                event.prevent_default()
                self._pane.move_completion(1)
                return
            if self._cursor_in_leading_whitespace():
                await super()._on_key(event)
                return
            event.stop()
            event.prevent_default()
            self._pane.trigger_completion(explicit=True)
            return

        if key == "shift+tab" and self._pane.completion_active():
            event.stop()
            event.prevent_default()
            self._pane.move_completion(-1)
            return

        if self._pane.completion_active():
            if key == "down":
                event.stop()
                event.prevent_default()
                self._pane.move_completion(1)
                return
            if key == "up":
                event.stop()
                event.prevent_default()
                self._pane.move_completion(-1)
                return
            if key == "enter":
                event.stop()
                event.prevent_default()
                self._pane.accept_completion()
                return
            if key == "escape":
                event.stop()
                event.prevent_default()
                self._pane.hide_completion()
                return
        elif key == "escape":
            event.stop()
            event.prevent_default()
            self._pane.query_one(".query-grid", DataTable).focus()
            return

        await super()._on_key(event)

        if event.is_printable or key in ("backspace", "delete"):
            self._pane.trigger_completion(explicit=False)
        elif key in _NAV_HIDE_KEYS:
            self._pane.hide_completion()

    def on_blur(self, _: events.Blur) -> None:
        self._pane.hide_completion()


class QueryTabPane(TabPane):
    """Workspace tab with its own SQL editor, history, autocomplete, and result grid."""

    BINDINGS = [
        Binding("f5", "run_query", "Run SQL", priority=True),
        Binding("ctrl+r", "run_query", "Run SQL", show=False, priority=True),
        Binding("f9", "run_statement", "Run Stmt", show=False, priority=True),
        Binding("alt+enter", "run_statement", "Run Stmt", show=False, priority=True),
        Binding("alt+d", "switch_database", "DB", priority=True),
        Binding("ctrl+o", "open_sql_file", "Open SQL", show=False, priority=True),
        Binding("ctrl+s", "save_sql_file", "Save SQL", show=False, priority=True),
        Binding("alt+up", "history_prev", "Prev query", show=False, priority=True),
        Binding("alt+down", "history_next", "Next query", show=False, priority=True),
        Binding("alt+h", "open_history", "History", priority=True),
        Binding("v", "view_cell", "View", show=False),
        Binding("y", "copy_cell", "Copy", show=False),
        Binding("x", "export_csv", "Export CSV", show=False),
    ]

    def __init__(
        self,
        *,
        pane_id: str,
        title: str,
        connection_id: str,
        driver: DatabaseDriver,
        database: str = "",
        initial_sql: str = "",
        history_store: HistoryStore | None = None,
        catalog_provider: Callable[[], SchemaCatalog] | None = None,
        on_state_changed: Callable[[], None] | None = None,
        on_schema_changed: Callable[[], None] | None = None,
        on_switch_database: Callable[[QueryTabPane], None] | None = None,
    ) -> None:
        super().__init__(title, id=pane_id)
        self.pane_id = pane_id
        self.title_text = title
        self.connection_id = connection_id
        self.driver = driver
        self.database = database
        self._initial_sql = initial_sql
        self._history_store = history_store
        self._catalog_provider = catalog_provider
        self._on_state_changed = on_state_changed
        self._on_schema_changed = on_schema_changed
        self._on_switch_database = on_switch_database

        self.columns: list[str] = []
        self.raw_rows: list[tuple[Any, ...]] = []
        self._history: list[str] = (
            history_store.list_for(connection_id) if history_store is not None else []
        )
        self._history_index: int = len(self._history)
        self._completions: list[CompletionItem] = []
        self._replace_start_col: int = 0
        self._file_path: Path | None = None

    def compose(self) -> ComposeResult:
        sql_lang = detect_sql_language()
        with Vertical(classes="query-layout"):
            yield SqlTextArea(
                self._initial_sql,
                pane=self,
                language=sql_lang,
                show_line_numbers=True,
                classes="query-editor",
            )
            with Horizontal(classes="query-toolbar"):
                yield Button("Run", classes="btn-run btn-primary")
                yield Button("Open", classes="btn-open-sql")
                yield Button("Save", classes="btn-save-sql")
                yield Button("History", classes="btn-history")
                yield Button("Clear", classes="btn-clear")
                yield Button("Export", classes="btn-export")
                if self.driver.supports_multi_database:
                    yield Button(
                        self._connection_label_text(),
                        classes="btn-query-db",
                    )
                else:
                    yield Static(
                        self._connection_label_text(),
                        classes="query-conn-label",
                    )
                yield Static("Ready", classes="query-status")
            yield Static("", classes="query-error")
            yield DataTable(cursor_type="cell", zebra_stripes=True, classes="query-grid")
            popup = OptionList(classes="sql-autocomplete")
            popup.can_focus = False
            yield popup

    def _connection_label_text(self) -> Text:
        active_db = self.database or self.driver.current_database()
        if self.driver.supports_multi_database and active_db:
            raw = f"{self.driver.profile.name}/{active_db}"
            if len(raw) > 20:
                raw = raw[:17] + "..."
            return Text(raw)
        return Text(f"[{self.driver.profile.name}/{self.driver.dialect}]")

    def refresh_connection_label(self) -> None:
        label = self._connection_label_text()
        if self.driver.supports_multi_database:
            self.query_one(".btn-query-db", Button).label = label
        else:
            self.query_one(".query-conn-label", Static).update(label)

    def rebind_driver(
        self,
        driver: DatabaseDriver,
        database: str,
        catalog_provider: Callable[[], SchemaCatalog],
    ) -> None:
        self.driver = driver
        self.database = database
        self._catalog_provider = catalog_provider
        self.hide_completion()
        self.refresh_connection_label()
        self._notify_state_changed()

    def action_switch_database(self) -> None:
        if self.driver.supports_multi_database and self._on_switch_database is not None:
            self._on_switch_database(self)

    def current_sql(self) -> str:
        try:
            return self.query_one(".query-editor", TextArea).text
        except Exception:
            return self._initial_sql

    def focus_primary(self) -> None:
        self.query_one(".query-editor", TextArea).focus()

    def focus_regions(self) -> list[Widget]:
        return [
            self.query_one(".query-editor", TextArea),
            self.query_one(".query-grid", DataTable),
        ]

    def _notify_state_changed(self) -> None:
        if self._on_state_changed is not None:
            self._on_state_changed()

    def completion_active(self) -> bool:
        try:
            popup = self.query_one(".sql-autocomplete", OptionList)
        except Exception:
            return False
        return bool(self._completions) and popup.display

    def hide_completion(self) -> None:
        self._completions = []
        try:
            popup = self.query_one(".sql-autocomplete", OptionList)
        except Exception:
            return
        popup.display = False

    def move_completion(self, delta: int) -> None:
        if not self._completions:
            return
        popup = self.query_one(".sql-autocomplete", OptionList)
        current = popup.highlighted if popup.highlighted is not None else 0
        popup.highlighted = (current + delta) % len(self._completions)

    def trigger_completion(self, *, explicit: bool) -> None:
        if self._catalog_provider is None:
            self.hide_completion()
            return
        editor = self.query_one(".query-editor", SqlTextArea)
        row, col = editor.cursor_location
        catalog = self._catalog_provider()
        replace_start, items = get_completions(
            editor.text,
            row,
            col,
            catalog,
            explicit=explicit,
        )
        if not items:
            self.hide_completion()
            return

        self._replace_start_col = replace_start
        self._completions = items
        popup = self.query_one(".sql-autocomplete", OptionList)
        popup.clear_options()
        for idx, item in enumerate(items):
            detail = f" {item.detail}" if item.detail else ""
            popup.add_option(Option(Text(f"{item.label} [{item.kind}]{detail}"), id=str(idx)))
        popup.highlighted = 0

        cursor_offset = editor.cursor_screen_offset
        popup_width = 42
        popup_height = min(10, len(items) + 2)
        container = self.query_one(".query-layout", Vertical).content_region
        screen_w = self.app.size.width
        screen_h = self.app.size.height
        abs_x = max(0, min(cursor_offset.x, max(0, screen_w - popup_width)))
        abs_y = cursor_offset.y + 1
        if abs_y + popup_height > screen_h and cursor_offset.y - popup_height >= 0:
            abs_y = cursor_offset.y - popup_height
        popup.styles.offset = (abs_x - container.x, max(0, abs_y - container.y))
        popup.display = True

    def accept_completion(self) -> None:
        if not self._completions:
            return
        popup = self.query_one(".sql-autocomplete", OptionList)
        idx = popup.highlighted if popup.highlighted is not None else 0
        if not (0 <= idx < len(self._completions)):
            self.hide_completion()
            return
        item = self._completions[idx]
        editor = self.query_one(".query-editor", SqlTextArea)
        row, col = editor.cursor_location
        editor.replace(item.label, (row, self._replace_start_col), (row, col))
        self.hide_completion()
        editor.focus()

    def on_option_list_option_selected(self, event: OptionList.OptionSelected) -> None:
        if event.option_list.has_class("sql-autocomplete"):
            self.accept_completion()

    def get_sql_to_run(self) -> str:
        editor = self.query_one(".query-editor", TextArea)
        selected = editor.selected_text.strip()
        return selected if selected else editor.text.strip()

    def get_statement_at_cursor(self) -> str:
        editor = self.query_one(".query-editor", TextArea)
        selected = editor.selected_text.strip()
        if selected:
            return selected
        text = editor.text
        row, col = editor.cursor_location
        lines = text.splitlines(keepends=True)
        offset = sum(len(lines[i]) for i in range(min(row, len(lines)))) + col
        return statement_at_offset(text, offset, dialect=self.driver.dialect)

    async def action_run_query(self) -> None:
        self.hide_completion()
        await self.execute_current_query()

    async def action_run_statement(self) -> None:
        self.hide_completion()
        stmt = self.get_statement_at_cursor()
        await self.execute_current_query(sql_override=stmt)

    async def execute_current_query(self, sql_override: str | None = None) -> None:
        sql = sql_override.strip() if sql_override is not None else self.get_sql_to_run()
        status = self.query_one(".query-status", Static)
        error_box = self.query_one(".query-error", Static)
        grid = self.query_one(".query-grid", DataTable)

        if not sql:
            status.update("Empty query.")
            return

        if self._history_store is not None:
            self._history = self._history_store.record(self.connection_id, sql)
        elif not self._history or self._history[-1] != sql:
            self._history.append(sql)
        self._history_index = len(self._history)
        self._notify_state_changed()

        status.update("Running...")
        try:
            result: QueryResult = await asyncio.to_thread(self.driver.execute_query, sql)
        except DatabaseError as exc:
            error_box.update(Text(f"Error: {exc}"))
            error_box.add_class("visible")
            status.update("Failed")
            self.columns = []
            self.raw_rows = []
            grid.clear(columns=True)
            return

        error_box.update("")
        error_box.remove_class("visible")
        status.update(Text(result.message))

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

        if self._on_schema_changed is not None and _contains_ddl(sql, self.driver.dialect):
            self._on_schema_changed()

    def action_history_prev(self) -> None:
        if not self._history:
            return
        self.hide_completion()
        self._history_index = max(0, self._history_index - 1)
        self.query_one(".query-editor", TextArea).load_text(self._history[self._history_index])

    def action_history_next(self) -> None:
        if not self._history:
            return
        self.hide_completion()
        editor = self.query_one(".query-editor", TextArea)
        if self._history_index < len(self._history) - 1:
            self._history_index += 1
            editor.load_text(self._history[self._history_index])
        else:
            self._history_index = len(self._history)
            editor.load_text("")

    def action_open_history(self) -> None:
        if self._history_store is not None:
            self._history = self._history_store.list_for(self.connection_id)
        if not self._history:
            self.notify("No query history for this connection yet.", severity="warning")
            return
        self.hide_completion()

        def _on_picked(sql: str | None) -> None:
            if sql is None:
                return
            editor = self.query_one(".query-editor", TextArea)
            editor.load_text(sql)
            editor.focus()
            self._notify_state_changed()

        self.app.push_screen(QueryHistoryModal(self._history), _on_picked)

    def _selected_cell(self) -> tuple[str, Any] | None:
        return selected_grid_cell(
            self.query_one(".query-grid", DataTable), self.columns, self.raw_rows
        )

    def action_view_cell(self) -> None:
        if isinstance(self.app.focused, (TextArea, Input)):
            return
        cell = self._selected_cell()
        if cell is not None:
            self.app.push_screen(CellDetailModal(cell[0], cell[1]))

    def action_copy_cell(self) -> None:
        if isinstance(self.app.focused, (TextArea, Input)):
            return
        cell = self._selected_cell()
        if cell is not None:
            copy_cell_value(self, cell[1])

    def action_open_sql_file(self) -> None:
        default_path = self._file_path or (Path.cwd() / "query.sql")

        def _on_picked(path: Path | None) -> None:
            if path is None:
                return
            try:
                content = path.read_text(encoding="utf-8")
            except OSError as exc:
                self.notify(f"Open failed: {exc}", severity="error")
                return
            self._file_path = path
            editor = self.query_one(".query-editor", TextArea)
            editor.load_text(content)
            editor.focus()
            self._notify_state_changed()
            self.notify(f"Loaded {path.name}")

        self.app.push_screen(
            FilePathModal("Open SQL File", default_path, confirm_label="Open", must_exist=True),
            _on_picked,
        )

    def action_save_sql_file(self) -> None:
        default_path = self._file_path or (Path.cwd() / "query.sql")

        def _on_picked(path: Path | None) -> None:
            if path is None:
                return
            try:
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(self.current_sql(), encoding="utf-8")
            except OSError as exc:
                self.notify(f"Save failed: {exc}", severity="error")
                return
            self._file_path = path
            self.notify(f"Saved {path}")

        self.app.push_screen(
            FilePathModal("Save SQL File", default_path, confirm_label="Save"),
            _on_picked,
        )

    def action_export_csv(self) -> None:
        if isinstance(self.app.focused, (TextArea, Input)):
            return
        self.open_export_csv()

    def open_export_csv(self) -> None:
        prompt_export_csv(self, self.columns, self.raw_rows, "query_result.csv")

    async def on_button_pressed(self, event: Button.Pressed) -> None:
        btn = event.button
        if btn.has_class("btn-run"):
            await self.execute_current_query()
        elif btn.has_class("btn-open-sql"):
            self.action_open_sql_file()
        elif btn.has_class("btn-save-sql"):
            self.action_save_sql_file()
        elif btn.has_class("btn-history"):
            self.action_open_history()
        elif btn.has_class("btn-clear"):
            self.hide_completion()
            editor = self.query_one(".query-editor", TextArea)
            editor.load_text("")
            self.query_one(".query-grid", DataTable).clear(columns=True)
            self.query_one(".query-error", Static).remove_class("visible")
            self.query_one(".query-status", Static).update("Ready")
            self.columns = []
            self.raw_rows = []
            editor.focus()
            self._notify_state_changed()
        elif btn.has_class("btn-export"):
            self.open_export_csv()
        elif btn.has_class("btn-query-db"):
            self.action_switch_database()
