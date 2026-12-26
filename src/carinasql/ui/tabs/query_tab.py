# Copyright (C) 2026 Minh Ha
# SPDX-License-Identifier: GPL-3.0-or-later
"""Independent SQL query editor and results tab pane."""

from __future__ import annotations

import asyncio
import re
import threading
from collections.abc import Callable
from pathlib import Path
from typing import Any

from rich.text import Text
from textual import events
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical
from textual.content import Content
from textual.widget import Widget
from textual.widgets import Button, DataTable, Input, OptionList, Static, TabPane, TextArea

from carinasql.db import (
    DEFAULT_QUERY_ROW_LIMIT,
    DatabaseDriver,
    DatabaseError,
    QueryCancelledError,
    QueryResult,
    ResultSet,
    ScriptResult,
    TransactionState,
)
from carinasql.sql_complete import SchemaCatalog, get_completions
from carinasql.sql_script import (
    DDL_STATEMENT_RE,
    build_explain_statement,
    format_sql,
    split_sql_statements,
    statement_at_offset,
    strip_leading_comments,
)
from carinasql.state import (
    DEFAULT_QUERY_EDITOR_PERCENT,
    MAX_QUERY_EDITOR_PERCENT,
    MIN_QUERY_EDITOR_PERCENT,
    HistoryStore,
)
from carinasql.ui.helpers import (
    copy_cell_value,
    detect_sql_language,
    export_rows,
    format_cell,
    format_env_tags,
    prompt_export,
    selected_grid_cell,
)
from carinasql.ui.modals import (
    CellDetailModal,
    ExportConfig,
    FilePathModal,
    QueryHistoryModal,
    RunScriptConfig,
    RunScriptModal,
    TransactionPromptModal,
)
from carinasql.ui.splitter import PaneSplitter
from carinasql.ui.tabs.autocomplete import AutocompletePopup

_NAV_HIDE_KEYS = frozenset(
    {"left", "right", "home", "end", "up", "down", "pageup", "pagedown", "enter"}
)
_ROLLBACK_START_RE = re.compile(r"^ROLLBACK\b(?!\s+TO\b)", re.IGNORECASE)
_READ_ONLY_QUERY_START_RE = re.compile(r"^(?:SELECT|TABLE|VALUES|SHOW|EXPLAIN)\b", re.IGNORECASE)
_WRITE_DML_RE = re.compile(r"\b(?:INSERT|UPDATE|DELETE|MERGE|REPLACE)\b", re.IGNORECASE)
_MAX_OPEN_SQL_BYTES = 5 * 1024 * 1024
QUERY_ROW_LIMITS: tuple[int, ...] = (1000, 5000, 10000, 0)
_ENV_CLASSES = ("env-dev", "env-stg", "env-prod", "env-ro")


def _contains_ddl(sql: str, dialect: str) -> bool:
    for _, _, stmt in split_sql_statements(sql, dialect=dialect):
        stripped = strip_leading_comments(stmt, dialect=dialect)
        if DDL_STATEMENT_RE.match(stripped):
            return True
    return False


def _is_streamable_read_query(sql: str, dialect: str) -> bool:
    stripped = strip_leading_comments(sql, dialect=dialect)
    if _READ_ONLY_QUERY_START_RE.match(stripped):
        return True
    if re.match(r"^WITH\b", stripped, re.IGNORECASE):
        return not _WRITE_DML_RE.search(stripped)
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
        Binding("f5", "run_query", "Run", priority=True),
        Binding("ctrl+r", "run_query", "Run", show=False, priority=True),
        Binding("f9", "run_statement", "Run Stmt", show=False, priority=True),
        Binding("alt+enter", "run_statement", "Run Stmt", show=False, priority=True),
        Binding("f8", "explain_query", "Explain", show=False, priority=True),
        Binding("alt+e", "explain_query", "Explain", show=False, priority=True),
        Binding("alt+f", "format_sql", "Format", show=False, priority=True),
        Binding("alt+c", "cancel_query", "Cancel", show=False, priority=True),
        Binding("alt+l", "cycle_row_limit", "Row Limit", show=False, priority=True),
        Binding("alt+t", "toggle_autocommit", "Txn", priority=True),
        Binding("alt+m", "commit_transaction", "Commit", show=False, priority=True),
        Binding("alt+r", "rollback_transaction", "Rollback", show=False, priority=True),
        Binding("alt+d", "switch_database", "DB", priority=True),
        Binding("ctrl+o", "open_sql_file", "Open SQL", show=False, priority=True),
        Binding("ctrl+s", "save_sql_file", "Save SQL", show=False, priority=True),
        Binding("alt+x", "run_sql_script", "Script", show=False, priority=True),
        Binding("alt+up", "history_prev", "Prev query", show=False, priority=True),
        Binding("alt+down", "history_next", "Next query", show=False, priority=True),
        Binding("alt+h", "open_history", "History", priority=True),
        Binding("ctrl+up", "resize_editor(-5)", "Shrink Editor", show=False, priority=True),
        Binding("ctrl+down", "resize_editor(5)", "Grow Editor", show=False, priority=True),
        Binding("[", "prev_result_set", "Prev Set", show=False),
        Binding("]", "next_result_set", "Next Set", show=False),
        Binding("v", "view_cell", "View", show=False),
        Binding("y", "copy_cell", "Copy", show=False),
        Binding("x", "export_data", "Export", show=False),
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
        editor_percent: int = DEFAULT_QUERY_EDITOR_PERCENT,
        on_editor_resized: Callable[[int], None] | None = None,
    ) -> None:
        super().__init__(Content(title), id=pane_id)
        self.pane_id = pane_id
        self.title_text = title
        self.connection_id = connection_id
        self._shared_driver: DatabaseDriver = driver
        self._session_driver: DatabaseDriver | None = None
        self.driver = driver
        self.database = database
        self._autocommit: bool = True
        self._txn_switching: bool = False
        self._pending_schema_refresh: bool = False
        self._initial_sql = initial_sql
        self._history_store = history_store
        self._catalog_provider = catalog_provider
        self._on_state_changed = on_state_changed
        self._on_schema_changed = on_schema_changed
        self._on_switch_database = on_switch_database
        self._editor_percent = max(
            MIN_QUERY_EDITOR_PERCENT,
            min(MAX_QUERY_EDITOR_PERCENT, editor_percent),
        )
        self._on_editor_resized = on_editor_resized

        self.columns: list[str] = []
        self.raw_rows: list[tuple[Any, ...]] = []
        self._result_sets: list[ResultSet] = []
        self._active_result_index: int = 0
        self._query_running: bool = False
        self._active_exec_driver: DatabaseDriver | None = None
        self._history: list[str] = (
            history_store.list_for(connection_id) if history_store is not None else []
        )
        self._history_index: int = len(self._history)
        self._popup = AutocompletePopup(self, ".sql-autocomplete", include_detail=True)
        self._file_path: Path | None = None
        self._row_limit: int = DEFAULT_QUERY_ROW_LIMIT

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
            yield PaneSplitter(
                "horizontal",
                on_drag=self._on_splitter_drag,
                on_drag_end=self._on_splitter_drag_end,
                classes="editor-splitter",
            )
            with Horizontal(classes="query-toolbar"):
                yield Button("Run", classes="btn-run btn-primary")
                yield Button("Cancel", classes="btn-cancel btn-danger hidden")
                yield Button("Explain", classes="btn-explain")
                yield Button("Fmt", classes="btn-format")
                yield Button("Open", classes="btn-open-sql")
                yield Button("Save", classes="btn-save-sql")
                yield Button("Script", classes="btn-run-script")
                yield Button("Hist", classes="btn-history")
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
            with Horizontal(classes="txn-bar hidden"):
                yield Static(
                    "Manual transaction mode — Commit (Alt+M) / Rollback (Alt+R)",
                    classes="txn-info",
                )
                yield Button("Commit", classes="btn-txn-commit btn-primary", disabled=True)
                yield Button("Rollback", classes="btn-txn-rollback btn-danger", disabled=True)
            yield Static("", classes="query-error")
            with Horizontal(classes="result-bar"):
                yield Horizontal(classes="result-tabs hidden")
                yield Static("", classes="txn-badge hidden")
                yield Static("Ready", classes="query-status")
                yield Button("Auto:ON", classes="btn-autocommit")
                yield Button(self._row_limit_label(), classes="btn-row-limit")
            yield DataTable(cursor_type="cell", zebra_stripes=True, classes="query-grid")
            popup = OptionList(classes="sql-autocomplete")
            popup.can_focus = False
            yield popup

    def _row_limit_label(self) -> str:
        if self._row_limit <= 0:
            return "Lim:All"
        if self._row_limit % 1000 == 0:
            return f"Lim:{self._row_limit // 1000}k"
        return f"Lim:{self._row_limit}"

    def action_cycle_row_limit(self) -> None:
        try:
            idx = QUERY_ROW_LIMITS.index(self._row_limit)
        except ValueError:
            idx = -1
        self._row_limit = QUERY_ROW_LIMITS[(idx + 1) % len(QUERY_ROW_LIMITS)]
        if self.is_mounted:
            self.query_one(".btn-row-limit", Button).label = self._row_limit_label()
        label = "Unlimited" if self._row_limit <= 0 else f"{self._row_limit} rows"
        self.notify(f"Query row limit: {label}")

    def _connection_label_text(self) -> Text:
        active_db = self.database or self.driver.current_database()
        tags = " ".join(label for label, _ in format_env_tags(self.driver.profile))
        if self.driver.supports_multi_database and active_db:
            raw = f"{self.driver.profile.name}/{active_db}"
            if len(raw) > 20:
                raw = raw[:17] + "..."
        elif tags:
            raw = self.driver.profile.name
        else:
            raw = f"[{self.driver.profile.name}/{self.driver.dialect}]"
        return Text(f"{tags} {raw}" if tags else raw)

    def refresh_connection_label(self) -> None:
        label = self._connection_label_text()
        target: Widget
        if self.driver.supports_multi_database:
            btn = self.query_one(".btn-query-db", Button)
            btn.label = label
            target = btn
        else:
            static = self.query_one(".query-conn-label", Static)
            static.update(label)
            target = static
        toolbar = self.query_one(".query-toolbar", Horizontal)
        for cls in _ENV_CLASSES:
            target.remove_class(cls)
        toolbar.remove_class("env-prod")
        for _, css_cls in format_env_tags(self.driver.profile):
            target.add_class(css_cls)
            if css_cls == "env-prod":
                toolbar.add_class("env-prod")

    def is_manual_mode(self) -> bool:
        return not self._autocommit

    def transaction_state(self) -> TransactionState:
        if self._autocommit:
            return "idle"
        return self.driver.transaction_state()

    def has_open_transaction(self) -> bool:
        return (not self._autocommit) and self.transaction_state() != "idle"

    def take_session_driver(self) -> DatabaseDriver | None:
        """Detach and return the dedicated manual-mode session driver, if owned."""
        session = self._session_driver
        self._session_driver = None
        self.driver = self._shared_driver
        self._autocommit = True
        self._pending_schema_refresh = False
        if session is not None and session is not self._shared_driver:
            return session
        return None

    def _sync_transaction_ui(self) -> None:
        if not self.is_mounted:
            return
        state = self.transaction_state()
        toggle_btn = self.query_one(".btn-autocommit", Button)
        toggle_btn.remove_class("txn-manual", "txn-aborted")
        txn_bar = self.query_one(".txn-bar", Horizontal)
        txn_bar.remove_class("txn-active", "txn-aborted")
        txn_info = self.query_one(".txn-info", Static)
        badge = self.query_one(".txn-badge", Static)
        badge.remove_class("txn-active", "txn-aborted")
        commit_btn = self.query_one(".btn-txn-commit", Button)
        rollback_btn = self.query_one(".btn-txn-rollback", Button)

        if self._autocommit:
            toggle_btn.label = "Auto:ON"
            txn_bar.add_class("hidden")
            badge.add_class("hidden")
            badge.update("")
            commit_btn.disabled = True
            rollback_btn.disabled = True
            return

        toggle_btn.label = "Manual"
        toggle_btn.add_class("txn-manual")
        txn_bar.remove_class("hidden")
        if state == "aborted":
            toggle_btn.add_class("txn-aborted")
            txn_bar.add_class("txn-aborted")
            txn_info.update("Transaction aborted — Rollback (Alt+R) required")
            badge.update("TXN ABORTED")
            badge.add_class("txn-aborted")
            badge.remove_class("hidden")
        elif state == "active":
            txn_bar.add_class("txn-active")
            txn_info.update("Uncommitted transaction — Commit (Alt+M) or Rollback (Alt+R)")
            badge.update("TXN OPEN")
            badge.add_class("txn-active")
            badge.remove_class("hidden")
        else:
            txn_info.update("Manual transaction mode — Commit (Alt+M) / Rollback (Alt+R)")
            badge.add_class("hidden")
            badge.update("")
        commit_btn.disabled = self._query_running or state != "active"
        rollback_btn.disabled = self._query_running or state == "idle"

    async def enable_manual_mode(self) -> bool:
        if not self._autocommit:
            return True
        if self._txn_switching or self._query_running:
            return False
        self._txn_switching = True
        try:
            cloned = await asyncio.to_thread(self._shared_driver.clone_session)
        except DatabaseError as exc:
            if self.is_mounted:
                self.notify(
                    f"Could not start manual transaction session: {exc}",
                    severity="error",
                )
            return False
        finally:
            self._txn_switching = False
        if not self.is_mounted:
            if cloned is not self._shared_driver:
                await asyncio.to_thread(cloned.close)
            return False
        self._session_driver = cloned if cloned is not self._shared_driver else None
        self.driver = cloned
        self._autocommit = False
        self._pending_schema_refresh = False
        self._sync_transaction_ui()
        self.notify("Manual transaction mode enabled")
        return True

    async def disable_manual_mode(self) -> None:
        if self._txn_switching:
            return
        self._txn_switching = True
        try:
            old = self.take_session_driver()
            if old is not None:
                await asyncio.to_thread(old.close)
        finally:
            self._txn_switching = False
        if self.is_mounted:
            self._sync_transaction_ui()
            self.notify("Auto-commit enabled")

    async def commit_transaction(self) -> bool:
        if self._query_running:
            self.notify("Wait for or cancel the running query (Alt+C) first.", severity="warning")
            return False
        if self._autocommit:
            return False
        error_box = self.query_one(".query-error", Static)
        status = self.query_one(".query-status", Static)
        try:
            await asyncio.to_thread(self.driver.commit_transaction)
        except DatabaseError as exc:
            if self.is_mounted:
                error_box.update(Text(f"Error: {exc}"))
                error_box.add_class("visible")
                self._sync_transaction_ui()
            self.notify(f"Commit failed: {exc}", severity="error")
            return False
        if self.is_mounted:
            error_box.update("")
            error_box.remove_class("visible")
            status.update("Committed")
            self._sync_transaction_ui()
        if self._pending_schema_refresh:
            self._pending_schema_refresh = False
            if self._on_schema_changed is not None:
                self._on_schema_changed()
        self.notify("Transaction committed")
        return True

    async def rollback_transaction(self) -> bool:
        if self._query_running:
            self.notify("Wait for or cancel the running query (Alt+C) first.", severity="warning")
            return False
        if self._autocommit:
            return False
        error_box = self.query_one(".query-error", Static)
        status = self.query_one(".query-status", Static)
        try:
            await asyncio.to_thread(self.driver.rollback_transaction)
        except DatabaseError as exc:
            if self.is_mounted:
                self._sync_transaction_ui()
            self.notify(f"Rollback failed: {exc}", severity="error")
            return False
        self._pending_schema_refresh = False
        if self.is_mounted:
            error_box.update("")
            error_box.remove_class("visible")
            status.update("Rolled back")
            self._sync_transaction_ui()
        self.notify("Transaction rolled back")
        return True

    async def _resolve_and_disable_manual(self, *, commit: bool) -> None:
        ok = await (self.commit_transaction() if commit else self.rollback_transaction())
        if ok:
            await self.disable_manual_mode()

    def action_toggle_autocommit(self) -> None:
        if self._query_running or self._txn_switching:
            return
        if self._autocommit:
            self.run_worker(self.enable_manual_mode(), exclusive=False)
            return
        if not self.has_open_transaction():
            self.run_worker(self.disable_manual_mode(), exclusive=False)
            return
        state = self.transaction_state()
        allow_commit = state != "aborted"
        message = (
            "Current transaction is aborted and must be rolled back before switching to auto-commit."
            if state == "aborted"
            else "Switching to auto-commit requires ending the active transaction."
        )

        def _on_choice(choice: str | None) -> None:
            if choice == "commit":
                self.run_worker(self._resolve_and_disable_manual(commit=True), exclusive=False)
            elif choice == "rollback":
                self.run_worker(self._resolve_and_disable_manual(commit=False), exclusive=False)

        self.app.push_screen(
            TransactionPromptModal(
                "Uncommitted Transaction",
                message,
                commit_label="Commit & Auto",
                rollback_label="Rollback & Auto",
                allow_commit=allow_commit,
            ),
            _on_choice,
        )

    def action_commit_transaction(self) -> None:
        if self._autocommit or self._query_running:
            return
        state = self.transaction_state()
        if state == "idle":
            self.notify("No active transaction to commit.")
            return
        if state == "aborted":
            self.notify("Transaction is aborted; roll back first (Alt+R).", severity="error")
            return
        self.run_worker(self.commit_transaction(), exclusive=False)

    def action_rollback_transaction(self) -> None:
        if self._autocommit or self._query_running:
            return
        if self.transaction_state() == "idle":
            self.notify("No active transaction to roll back.")
            return
        self.run_worker(self.rollback_transaction(), exclusive=False)

    def rebind_driver(
        self,
        driver: DatabaseDriver,
        database: str,
        catalog_provider: Callable[[], SchemaCatalog],
        *,
        session_driver: DatabaseDriver | None = None,
    ) -> None:
        self._shared_driver = driver
        self._session_driver = session_driver if session_driver is not driver else None
        self.driver = session_driver if session_driver is not None else driver
        self._autocommit = session_driver is None
        self._pending_schema_refresh = False
        self.database = database
        self._catalog_provider = catalog_provider
        self.hide_completion()
        self.refresh_connection_label()
        self._sync_transaction_ui()
        self._notify_state_changed()

    def action_switch_database(self) -> None:
        if self._query_running:
            return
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
        return self._popup.is_active()

    def hide_completion(self) -> None:
        self._popup.hide()

    def move_completion(self, delta: int) -> None:
        self._popup.move(delta)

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
            dialect=self.driver.dialect,
            explicit=explicit,
        )
        cursor_offset = editor.cursor_screen_offset
        container = self.query_one(".query-layout", Vertical).content_region
        self._popup.show(
            replace_start,
            items,
            container=container,
            anchor_x=cursor_offset.x,
            anchor_y=cursor_offset.y + 1,
            flip_above_y=cursor_offset.y,
        )

    def accept_completion(self) -> None:
        editor = self.query_one(".query-editor", SqlTextArea)

        def _apply(item, replace_start: int) -> None:
            row, col = editor.cursor_location
            editor.replace(item.label, (row, replace_start), (row, col))
            editor.focus()

        self._popup.take_selected(_apply)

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

    def _set_running(self, running: bool) -> None:
        self._query_running = running
        if not self.is_mounted:
            return
        run_btn = self.query_one(".btn-run", Button)
        cancel_btn = self.query_one(".btn-cancel", Button)
        if running:
            run_btn.add_class("hidden")
            cancel_btn.remove_class("hidden")
        else:
            cancel_btn.add_class("hidden")
            run_btn.remove_class("hidden")
        for selector in (".btn-explain", ".btn-clear", ".btn-autocommit"):
            self.query_one(selector, Button).disabled = running
        self.query_one(".btn-run-script", Button).disabled = (
            running or self.driver.profile.read_only
        )
        if self.driver.supports_multi_database:
            self.query_one(".btn-query-db", Button).disabled = running
        self._sync_transaction_ui()

    def _start_query(
        self,
        sql_override: str | None = None,
        *,
        record_history: bool = True,
        status_prefix: str = "",
    ) -> None:
        if self._query_running:
            self.notify("Query is already running. Press Alt+C to cancel.", severity="warning")
            return
        self.run_worker(
            self.execute_current_query(
                sql_override=sql_override,
                record_history=record_history,
                status_prefix=status_prefix,
            ),
            exclusive=False,
        )

    def on_mount(self) -> None:
        self.set_editor_percent(self._editor_percent, persist=False)
        self.refresh_connection_label()
        self.query_one(".btn-run-script", Button).disabled = self.driver.profile.read_only
        self._sync_transaction_ui()

    def set_editor_percent(self, percent: int, *, persist: bool = True) -> None:
        clamped = max(MIN_QUERY_EDITOR_PERCENT, min(MAX_QUERY_EDITOR_PERCENT, percent))
        self._editor_percent = clamped
        if self.is_mounted:
            self.query_one(".query-editor", TextArea).styles.height = f"{clamped}%"
        if persist and self._on_editor_resized is not None:
            self._on_editor_resized(clamped)

    def action_resize_editor(self, delta: int) -> None:
        self.set_editor_percent(self._editor_percent + delta, persist=True)

    def _on_splitter_drag(self, delta_rows: int) -> None:
        layout_h = max(1, self.query_one(".query-layout", Vertical).content_region.height)
        delta_pct = round(delta_rows * 100 / layout_h)
        if delta_pct == 0:
            delta_pct = 1 if delta_rows > 0 else -1
        self.set_editor_percent(self._editor_percent + delta_pct, persist=False)

    def _on_splitter_drag_end(self) -> None:
        if self._on_editor_resized is not None:
            self._on_editor_resized(self._editor_percent)

    def on_unmount(self) -> None:
        if self._query_running:
            target_driver = self._active_exec_driver or self.driver
            threading.Thread(target=target_driver.cancel_query, daemon=True).start()
        orphan = self.take_session_driver()
        if orphan is not None:
            threading.Thread(target=orphan.close, daemon=True).start()

    def action_run_query(self) -> None:
        self.hide_completion()
        self._start_query()

    def action_run_statement(self) -> None:
        self.hide_completion()
        stmt = self.get_statement_at_cursor()
        self._start_query(sql_override=stmt)

    def action_explain_query(self) -> None:
        self.hide_completion()
        stmt = self.get_statement_at_cursor()
        try:
            explain_sql = build_explain_statement(stmt, self.driver.dialect)
        except ValueError as exc:
            self.query_one(".query-status", Static).update(Text(str(exc)))
            return
        self._start_query(
            sql_override=explain_sql,
            record_history=False,
            status_prefix="EXPLAIN",
        )

    def action_format_sql(self) -> None:
        self.hide_completion()
        editor = self.query_one(".query-editor", TextArea)
        selected = editor.selected_text
        try:
            if selected.strip():
                formatted = format_sql(selected, dialect=self.driver.dialect)
                start, end = sorted((editor.selection.start, editor.selection.end))
                editor.replace(formatted, start, end)
            else:
                formatted = format_sql(editor.text, dialect=self.driver.dialect)
                editor.load_text(formatted)
        except ValueError as exc:
            self.notify(f"Format failed: {exc}", severity="error")
            return
        self._notify_state_changed()

    def action_cancel_query(self) -> None:
        if not self._query_running:
            return
        self.query_one(".query-status", Static).update("Cancelling...")
        target_driver = self._active_exec_driver or self.driver
        self.run_worker(asyncio.to_thread(target_driver.cancel_query), exclusive=False)

    async def _render_result_tabs(self) -> None:
        container = self.query_one(".result-tabs", Horizontal)
        await container.remove_children()
        if len(self._result_sets) <= 1:
            container.add_class("hidden")
            return
        container.remove_class("hidden")
        compact = len(self._result_sets) > 4
        buttons: list[Button] = []
        for idx, rs in enumerate(self._result_sets):
            suffix = "+" if rs.truncated else ""
            count_text = f"{rs.row_count}{suffix}"
            label = f"#{idx + 1} ({count_text})" if compact else f"Result {idx + 1} ({count_text})"
            classes = "btn-result-set btn-result-active" if idx == self._active_result_index else "btn-result-set"
            buttons.append(Button(label, name=str(idx), classes=classes))
        await container.mount(*buttons)

    def select_result_set(self, index: int) -> None:
        if not (0 <= index < len(self._result_sets)):
            return
        self._active_result_index = index
        rs = self._result_sets[index]
        self.columns = rs.columns
        self.raw_rows = rs.rows
        grid = self.query_one(".query-grid", DataTable)
        grid.clear(columns=True)
        for col_idx, col in enumerate(rs.columns):
            grid.add_column(Text(col), key=str(col_idx))
        for row_idx, row in enumerate(rs.rows):
            grid.add_row(*(Text(format_cell(v)) for v in row), key=str(row_idx))
        for btn in self.query(".btn-result-set"):
            if btn.name == str(index):
                btn.add_class("btn-result-active")
            else:
                btn.remove_class("btn-result-active")

    def action_prev_result_set(self) -> None:
        if isinstance(self.app.focused, (TextArea, Input)):
            return
        if len(self._result_sets) > 1:
            self.select_result_set((self._active_result_index - 1) % len(self._result_sets))

    def action_next_result_set(self) -> None:
        if isinstance(self.app.focused, (TextArea, Input)):
            return
        if len(self._result_sets) > 1:
            self.select_result_set((self._active_result_index + 1) % len(self._result_sets))

    async def execute_current_query(
        self,
        sql_override: str | None = None,
        *,
        record_history: bool = True,
        status_prefix: str = "",
    ) -> None:
        if self._query_running:
            self.notify("Query is already running. Press Alt+C to cancel.", severity="warning")
            return
        sql = sql_override.strip() if sql_override is not None else self.get_sql_to_run()
        status = self.query_one(".query-status", Static)
        error_box = self.query_one(".query-error", Static)
        grid = self.query_one(".query-grid", DataTable)

        if not sql:
            status.update("Empty query.")
            return

        if record_history:
            if self._history_store is not None:
                self._history = self._history_store.record(self.connection_id, sql)
            elif not self._history or self._history[-1] != sql:
                self._history.append(sql)
            self._history_index = len(self._history)
            self._notify_state_changed()

        self._active_exec_driver = self.driver
        self._set_running(True)
        status.update("Running... (Alt+C to cancel)")
        try:
            result: QueryResult = await asyncio.to_thread(
                lambda: self.driver.execute_query(
                    sql,
                    row_limit=self._row_limit,
                    autocommit=self._autocommit,
                )
            )
        except QueryCancelledError:
            if self.is_mounted:
                error_box.update("")
                error_box.remove_class("visible")
                status.update(
                    "Transaction aborted — Rollback required"
                    if self.transaction_state() == "aborted"
                    else "Query cancelled"
                )
                self._sync_transaction_ui()
            return
        except DatabaseError as exc:
            if self.is_mounted:
                error_box.update(Text(f"Error: {exc}"))
                error_box.add_class("visible")
                status.update(
                    "Transaction aborted — Rollback required"
                    if self.transaction_state() == "aborted"
                    else "Failed"
                )
                self._result_sets = []
                self._active_result_index = 0
                await self._render_result_tabs()
                self.columns = []
                self.raw_rows = []
                grid.clear(columns=True)
                self._sync_transaction_ui()
            return
        finally:
            self._active_exec_driver = None
            self._set_running(False)

        if not self.is_mounted:
            return

        error_box.update("")
        error_box.remove_class("visible")
        status_text = f"{status_prefix}: {result.message}" if status_prefix else result.message
        status.update(Text(status_text))

        self._result_sets = list(result.result_sets)
        self._active_result_index = 0
        await self._render_result_tabs()
        if self._result_sets:
            self.select_result_set(0)
        else:
            grid.clear(columns=True)
            self.columns = []
            self.raw_rows = []

        self._sync_transaction_ui()
        has_ddl = _contains_ddl(sql, self.driver.dialect)
        if self._autocommit:
            if has_ddl and self._on_schema_changed is not None:
                self._on_schema_changed()
        else:
            if has_ddl:
                self._pending_schema_refresh = True
            if self._pending_schema_refresh and result.transaction_state == "idle":
                stmts = [s for _, _, s in split_sql_statements(sql, dialect=self.driver.dialect)]
                last_clean = (
                    strip_leading_comments(stmts[-1], dialect=self.driver.dialect) if stmts else ""
                )
                self._pending_schema_refresh = False
                if not _ROLLBACK_START_RE.match(last_clean) and self._on_schema_changed is not None:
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
            self._history_index = len(self._history)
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
                size = path.stat().st_size
                if size > _MAX_OPEN_SQL_BYTES:
                    self.notify(
                        f"File exceeds 5 MB ({size / (1024 * 1024):.1f} MB); use Alt+X to stream it.",
                        severity="warning",
                    )
                    return
                content = path.read_text(encoding="utf-8-sig")
            except (OSError, UnicodeDecodeError) as exc:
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

    def action_run_sql_script(self) -> None:
        if self.driver.profile.read_only:
            self.notify("Connection is read-only.", severity="warning")
            return
        if self._query_running:
            self.notify("Query is already running. Press Alt+C to cancel.", severity="warning")
            return
        if self.has_open_transaction():
            self.notify(
                "Commit or roll back the open manual transaction before running a script.",
                severity="warning",
            )
            return
        default_path = self._file_path or (Path.cwd() / "script.sql")
        subtitle = f"{self.driver.profile.name} ({self.driver.dialect})"

        def _on_confirm(cfg: RunScriptConfig | None) -> None:
            if cfg is not None:
                self.run_worker(self.execute_sql_script_file(cfg), exclusive=False)

        self.app.push_screen(
            RunScriptModal(default_path, subtitle=subtitle),
            _on_confirm,
        )

    def _on_script_progress(
        self,
        filename: str,
        stmts: int,
        pos_bytes: int,
        total_bytes: int,
    ) -> None:
        if not (self.is_mounted and self._query_running):
            return
        pct = int(pos_bytes * 100 / total_bytes) if total_bytes > 0 else 100
        self.query_one(".query-status", Static).update(
            Text(f"Running {filename}: {stmts} stmts ({pct}%) — Alt+C to cancel")
        )

    async def execute_sql_script_file(self, config: RunScriptConfig) -> None:
        if self.driver.profile.read_only:
            self.notify("Connection is read-only.", severity="warning")
            return
        if self._query_running:
            self.notify("Query is already running. Press Alt+C to cancel.", severity="warning")
            return
        if self.has_open_transaction():
            self.notify(
                "Commit or roll back the open manual transaction before running a script.",
                severity="warning",
            )
            return

        status = self.query_one(".query-status", Static)
        error_box = self.query_one(".query-error", Static)
        error_box.update("")
        error_box.remove_class("visible")

        exec_driver = self._shared_driver
        self._active_exec_driver = exec_driver
        self._set_running(True)
        filename = config.path.name
        status.update(Text(f"Running {filename}... (Alt+C to cancel)"))
        app = self.app

        try:
            def _progress(stmts: int, _affected: int, pos_bytes: int, total_bytes: int) -> None:
                if not self.is_mounted:
                    return
                try:
                    app.call_from_thread(
                        self._on_script_progress, filename, stmts, pos_bytes, total_bytes
                    )
                except RuntimeError:
                    pass

            result: ScriptResult = await asyncio.to_thread(
                exec_driver.execute_script_file,
                config.path,
                transactional=config.transactional,
                on_progress=_progress,
            )
        except QueryCancelledError:
            if self.is_mounted:
                error_box.update("")
                error_box.remove_class("visible")
                status.update(
                    "Script cancelled (rolled back)"
                    if config.transactional
                    else "Script cancelled"
                )
            return
        except (DatabaseError, OSError, UnicodeDecodeError) as exc:
            if self.is_mounted:
                error_box.update(Text(f"Error: {exc}"))
                error_box.add_class("visible")
                status.update(
                    "Script failed (rolled back)" if config.transactional else "Script failed"
                )
            return
        finally:
            self._active_exec_driver = None
            self._set_running(False)

        if not self.is_mounted:
            return
        error_box.update("")
        error_box.remove_class("visible")
        status.update(
            Text(
                f"Script {filename}: {result.statements_executed} statements "
                f"(affected {result.rows_affected} rows) in {result.elapsed_ms:.1f} ms"
            )
        )
        if result.has_ddl and self._on_schema_changed is not None:
            self._on_schema_changed()

    def action_export_data(self) -> None:
        if isinstance(self.app.focused, (TextArea, Input)):
            return
        self.open_export()

    def open_export(self) -> None:
        active_rs = (
            self._result_sets[self._active_result_index]
            if 0 <= self._active_result_index < len(self._result_sets)
            else None
        )
        can_stream_full = bool(
            active_rs is not None
            and active_rs.truncated
            and active_rs.statement_sql
            and _is_streamable_read_query(active_rs.statement_sql, self.driver.dialect)
        )
        subtitle_parts: list[str] = []
        if len(self._result_sets) > 1:
            subtitle_parts.append(
                f"Active result set: Result {self._active_result_index + 1} "
                f"({len(self.raw_rows)} rows)"
            )
        if can_stream_full:
            subtitle_parts.append(
                f"Result truncated at {len(self.raw_rows)} rows; full export re-runs the query."
            )
        prompt_export(
            self,
            columns=self.columns,
            default_stem="query_result",
            default_table="query_result",
            allow_full_table=can_stream_full,
            page_row_count=len(self.raw_rows),
            total_row_count=len(self.raw_rows),
            subtitle=" | ".join(subtitle_parts),
            all_scope_label="Stream full query result (no row limit)",
            page_scope_label=f"Loaded rows only ({len(self.raw_rows)} rows)",
            on_confirm=lambda cfg: self.run_worker(self._run_export(cfg), exclusive=False),
        )

    async def _run_export(self, cfg: ExportConfig) -> None:
        active_rs = (
            self._result_sets[self._active_result_index]
            if 0 <= self._active_result_index < len(self._result_sets)
            else None
        )
        if cfg.scope == "all" and active_rs is not None and active_rs.statement_sql:
            if self._query_running:
                self.notify("Query is already running. Press Alt+C to cancel.", severity="warning")
                return
            exec_driver = self.driver
            self._active_exec_driver = exec_driver
            self._set_running(True)

            def _writer(cols: list[str], rows_iter: Any) -> int:
                return export_rows(
                    cfg.path,
                    cols,
                    rows_iter,
                    fmt=cfg.fmt,
                    dialect=exec_driver.dialect,
                    table=cfg.table_name,
                )

            try:
                count = await asyncio.to_thread(
                    exec_driver.export_query,
                    active_rs.statement_sql,
                    _writer,
                    autocommit=self._autocommit,
                )
            except QueryCancelledError:
                if self.is_mounted:
                    self._sync_transaction_ui()
                self.notify("Export cancelled.", severity="warning")
                return
            except (OSError, ValueError, DatabaseError) as exc:
                if self.is_mounted:
                    self._sync_transaction_ui()
                self.notify(f"Export failed: {exc}", severity="error")
                return
            finally:
                self._active_exec_driver = None
                self._set_running(False)
            if self.is_mounted:
                self._sync_transaction_ui()
            self.notify(f"Exported {count} rows ({cfg.fmt.upper()}) to {cfg.path}")
            return

        cols = list(self.columns)
        rows = list(self.raw_rows)
        try:
            count = await asyncio.to_thread(
                export_rows,
                cfg.path,
                cols,
                rows,
                fmt=cfg.fmt,
                dialect=self.driver.dialect,
                table=cfg.table_name,
            )
        except (OSError, ValueError) as exc:
            self.notify(f"Export failed: {exc}", severity="error")
            return
        self.notify(f"Exported {count} rows ({cfg.fmt.upper()}) to {cfg.path}")

    async def on_button_pressed(self, event: Button.Pressed) -> None:
        btn = event.button
        if btn.has_class("btn-run"):
            self._start_query()
        elif btn.has_class("btn-cancel"):
            self.action_cancel_query()
        elif btn.has_class("btn-explain"):
            self.action_explain_query()
        elif btn.has_class("btn-format"):
            self.action_format_sql()
        elif btn.has_class("btn-result-set") and btn.name is not None:
            self.select_result_set(int(btn.name))
        elif btn.has_class("btn-open-sql"):
            self.action_open_sql_file()
        elif btn.has_class("btn-save-sql"):
            self.action_save_sql_file()
        elif btn.has_class("btn-run-script"):
            self.action_run_sql_script()
        elif btn.has_class("btn-history"):
            self.action_open_history()
        elif btn.has_class("btn-clear"):
            self.hide_completion()
            editor = self.query_one(".query-editor", TextArea)
            editor.load_text("")
            self._result_sets = []
            self._active_result_index = 0
            await self._render_result_tabs()
            self.query_one(".query-grid", DataTable).clear(columns=True)
            self.query_one(".query-error", Static).remove_class("visible")
            self.query_one(".query-status", Static).update("Ready")
            self.columns = []
            self.raw_rows = []
            editor.focus()
            self._notify_state_changed()
        elif btn.has_class("btn-export"):
            self.open_export()
        elif btn.has_class("btn-row-limit"):
            self.action_cycle_row_limit()
        elif btn.has_class("btn-autocommit"):
            self.action_toggle_autocommit()
        elif btn.has_class("btn-txn-commit"):
            self.action_commit_transaction()
        elif btn.has_class("btn-txn-rollback"):
            self.action_rollback_transaction()
        elif btn.has_class("btn-query-db"):
            self.action_switch_database()
