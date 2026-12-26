# Copyright (C) 2026 Minh Ha
# SPDX-License-Identifier: GPL-3.0-or-later
"""Table/View tab pane with Data, Columns, Indexes, Foreign Keys, and DDL sub-tabs."""

from __future__ import annotations

import asyncio
import math
from collections.abc import Callable, Coroutine, Iterator
from typing import Any, Literal

from rich.text import Text
from textual import events
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal
from textual.content import Content
from textual.events import Key
from textual.widget import Widget
from textual.widgets import (
    Button,
    DataTable,
    Input,
    OptionList,
    Static,
    TabbedContent,
    TabPane,
    TextArea,
)

from carinasql.db import (
    ColumnInfo,
    DatabaseDriver,
    DatabaseError,
    ForeignKeyInfo,
    ImportResult,
    IndexInfo,
    PageResult,
)
from carinasql.sql_utils import (
    build_delete_statement,
    build_row_update_statement,
    format_sql_export_literal,
    quote_ident,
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
    ConfirmSqlModal,
    CsvImportModal,
    EditCellModal,
    ExportConfig,
    InsertRowModal,
)
from carinasql.ui.tabs.autocomplete import AutocompletePopup

PAGE_SIZES = (50, 100, 250, 500)
_FILTER_NAV_HIDE_KEYS = frozenset({"left", "right", "home", "end"})


class FilterInput(Input):
    """WHERE filter input with column and keyword autocomplete."""

    def __init__(
        self,
        *,
        pane: TableTabPane,
        value: str = "",
        placeholder: str = "",
        classes: str = "filter-input",
    ) -> None:
        super().__init__(value=value, placeholder=placeholder, classes=classes)
        self._pane = pane

    def check_consume_key(self, key: str, character: str | None = None) -> bool:
        if key in ("tab", "ctrl+space", "ctrl+@"):
            return True
        if self._pane.filter_completion_active() and key in (
            "shift+tab",
            "up",
            "down",
            "enter",
            "escape",
        ):
            return True
        return super().check_consume_key(key, character)

    async def _on_key(self, event: events.Key) -> None:
        key = event.key
        if key in ("ctrl+space", "ctrl+@"):
            event.stop()
            event.prevent_default()
            self._pane.trigger_filter_completion(explicit=True)
            return

        if key == "tab":
            event.stop()
            event.prevent_default()
            if self._pane.filter_completion_active():
                self._pane.move_filter_completion(1)
            else:
                self._pane.trigger_filter_completion(explicit=True)
            return

        if self._pane.filter_completion_active():
            if key == "shift+tab" or key == "up":
                event.stop()
                event.prevent_default()
                self._pane.move_filter_completion(-1)
                return
            if key == "down":
                event.stop()
                event.prevent_default()
                self._pane.move_filter_completion(1)
                return
            if key == "enter":
                event.stop()
                event.prevent_default()
                self._pane.accept_filter_completion()
                return
            if key == "escape":
                event.stop()
                event.prevent_default()
                self._pane.hide_filter_completion()
                return

        await super()._on_key(event)

        if event.is_printable or key in ("backspace", "delete"):
            self._pane.trigger_filter_completion(explicit=False)
        elif key in _FILTER_NAV_HIDE_KEYS:
            self._pane.hide_filter_completion()

    def on_blur(self, _: events.Blur) -> None:
        self._pane.hide_filter_completion()


class TableTabPane(TabPane):
    """Independent workspace tab inspecting a single table or view."""

    COMPONENT_CLASSES = {
        "table--cell-modified",
        "table--cell-deleted",
    }

    BINDINGS = [
        Binding("slash", "focus_filter", "Filter"),
        Binding("s", "sort_current_column", "Sort", show=False),
        Binding("[", "prev_page", "Prev", show=False),
        Binding("]", "next_page", "Next", show=False),
        Binding("r", "reload_table", "Reload", show=False),
        Binding("c", "clear_filter", "Clear", show=False),
        Binding("i", "insert_row", "Insert", show=False),
        Binding("ctrl+d", "duplicate_row", "Dup", show=False),
        Binding("v", "view_cell", "View", show=False),
        Binding("y", "copy_cell", "Copy", show=False),
        Binding("p", "cycle_page_size", "Page Size", show=False),
        Binding("e", "edit_cell", "Edit"),
        Binding("d", "delete_row", "Del"),
        Binding("g", "follow_fk", "FK"),
        Binding("ctrl+s", "save_staged", "Save"),
        Binding("u", "revert_staged", "Revert", show=False),
        Binding("I", "import_csv", "Import", show=False),
        Binding("x", "export_data", "Export", show=False),
        Binding("1", "switch_subtab(0)", "Data", show=False),
        Binding("2", "switch_subtab(1)", "Columns", show=False),
        Binding("3", "switch_subtab(2)", "Indexes", show=False),
        Binding("4", "switch_subtab(3)", "FKs", show=False),
        Binding("5", "switch_subtab(4)", "DDL", show=False),
    ]

    _SUBTAB_CLASSES = (
        ("tab-data", ".data-grid"),
        ("tab-columns", ".cols-grid"),
        ("tab-indexes", ".idx-grid"),
        ("tab-fks", ".fk-grid"),
        ("tab-ddl", ".ddl-view"),
    )

    def __init__(
        self,
        *,
        pane_id: str,
        title: str,
        connection_id: str,
        driver: DatabaseDriver,
        schema: str,
        table_name: str,
        object_type: Literal["table", "view"] = "table",
        database: str = "",
        page_size: int = 100,
        where_clause: str = "",
        sort_col: str | None = None,
        sort_dir: str = "ASC",
        page: int = 1,
        initial_subtab: int = 0,
        focus_on_mount: bool = False,
        on_state_changed: Callable[[], None] | None = None,
        on_open_table: Callable[[str, str, str, str, str], None] | None = None,
    ) -> None:
        super().__init__(Content(title), id=pane_id)
        self.pane_id = pane_id
        self.connection_id = connection_id
        self.database = database
        self.driver = driver
        self.schema = schema
        self.table_name = table_name
        self.object_type = object_type
        self._on_state_changed = on_state_changed
        self._on_open_table = on_open_table
        self._initial_subtab = (
            initial_subtab if 0 <= initial_subtab < len(self._SUBTAB_CLASSES) else 0
        )
        self._pending_focus = focus_on_mount

        self.page = max(1, page)
        self.page_size = page_size
        self.total_rows = 0
        self.where_clause = where_clause
        self.sort_col: str | None = sort_col
        self.sort_dir: str = "DESC" if sort_dir.upper() == "DESC" else "ASC"

        self.columns: list[str] = []
        self.raw_rows: list[tuple[Any, ...]] = []
        self.columns_meta: list[ColumnInfo] = []
        self.foreign_keys_meta: list[ForeignKeyInfo] = []
        self._staged_updates: dict[tuple[int, str], Any] = {}
        self._staged_deletes: set[int] = set()
        self._filter_popup = AutocompletePopup(self, ".filter-autocomplete")

    def compose(self) -> ComposeResult:
        sql_lang = detect_sql_language()
        with TabbedContent(
            id=f"{self.pane_id}-subtabs",
            classes="table-subtabs",
            initial=self._subtab_id(self._SUBTAB_CLASSES[self._initial_subtab][0]),
        ):
            with TabPane("Data", id=f"{self.pane_id}-tab-data"):
                with Horizontal(classes="filter-bar"):
                    yield Static("", classes="conn-env-badge hidden")
                    yield FilterInput(
                        pane=self,
                        value=self.where_clause,
                        placeholder="WHERE (Tab: complete, Enter: apply, Ctrl+L: clear)",
                        classes="filter-input",
                    )
                    yield Button("Apply (Enter)", classes="btn-apply btn-primary")
                    yield Button("Clear", classes="btn-clear")
                yield Static("", classes="table-error")
                yield DataTable(cursor_type="cell", zebra_stripes=True, classes="data-grid")
                with Horizontal(classes="staged-bar hidden"):
                    yield Static("", classes="staged-info")
                    yield Button("Save (Ctrl+S)", classes="btn-save btn-primary")
                    yield Button("Revert (u)", classes="btn-revert")
                with Horizontal(classes="pager-bar"):
                    yield Button("Prev", classes="btn-prev")
                    yield Static("Loading...", classes="page-info")
                    yield Button("Next", classes="btn-next")
                    yield Button("+Row", classes="btn-insert")
                    yield Button("Dup", classes="btn-duplicate")
                    yield Button("Edit", classes="btn-edit")
                    yield Button("Del", classes="btn-delete btn-danger")
                    yield Button("Import", classes="btn-import")
                    yield Button("Export", classes="btn-export")
                popup = OptionList(classes="sql-autocomplete filter-autocomplete")
                popup.can_focus = False
                yield popup
            with TabPane("Columns", id=f"{self.pane_id}-tab-columns"):
                yield DataTable(cursor_type="row", zebra_stripes=True, classes="meta-grid cols-grid")
            with TabPane("Indexes", id=f"{self.pane_id}-tab-indexes"):
                yield DataTable(cursor_type="row", zebra_stripes=True, classes="meta-grid idx-grid")
            with TabPane("Foreign Keys", id=f"{self.pane_id}-tab-fks"):
                yield DataTable(cursor_type="row", zebra_stripes=True, classes="meta-grid fk-grid")
            with TabPane("DDL", id=f"{self.pane_id}-tab-ddl"):
                yield TextArea(
                    "",
                    language=sql_lang,
                    read_only=True,
                    show_line_numbers=True,
                    classes="ddl-view",
                )

    def _notify_state_changed(self) -> None:
        if self._on_state_changed is not None:
            self._on_state_changed()

    def _subtab_id(self, suffix: str) -> str:
        return f"{self.pane_id}-{suffix}"

    def _active_subtab_widget(self) -> Widget:
        subtabs = self.query_one(".table-subtabs", TabbedContent)
        active = subtabs.active
        for suffix, selector in self._SUBTAB_CLASSES:
            if active == self._subtab_id(suffix):
                return self.query_one(selector, Widget)
        _, fallback_selector = self._SUBTAB_CLASSES[self._initial_subtab]
        return self.query_one(fallback_selector, Widget)

    def focus_primary(self) -> None:
        if not self.is_mounted:
            return
        widget = self._active_subtab_widget()
        if widget.is_mounted and widget.display:
            self.screen.set_focus(widget)
            self._pending_focus = False

    def _try_apply_pending_focus(self) -> None:
        if not (self._pending_focus and self.is_mounted):
            return
        if self.app.screen is not self.app.screen_stack[0]:
            return
        try:
            ws_tabs = self.app.query_one("#workspace-tabs", TabbedContent)
        except Exception:
            return
        if ws_tabs.active != self.pane_id:
            return
        widget = self._active_subtab_widget()
        if widget.is_mounted and widget.display:
            self.screen.set_focus(widget)
            self._pending_focus = False

    def on_show(self) -> None:
        self._try_apply_pending_focus()

    def on_tabbed_content_tab_activated(
        self, event: TabbedContent.TabActivated
    ) -> None:
        if event.tabbed_content.has_class("table-subtabs"):
            self._try_apply_pending_focus()

    def focus_regions(self) -> list[Widget]:
        subtabs = self.query_one(".table-subtabs", TabbedContent)
        if subtabs.active == self._subtab_id("tab-data"):
            return [
                self.query_one(".filter-input", Input),
                self.query_one(".data-grid", DataTable),
            ]
        return [self._active_subtab_widget()]

    def _in_text_input(self) -> bool:
        return isinstance(self.app.focused, Input)

    def filter_completion_active(self) -> bool:
        return self._filter_popup.is_active()

    def hide_filter_completion(self) -> None:
        self._filter_popup.hide()

    def move_filter_completion(self, delta: int) -> None:
        self._filter_popup.move(delta)

    def trigger_filter_completion(self, *, explicit: bool) -> None:
        from carinasql.sql_complete import get_filter_completions

        col_names = self.columns or [c.name for c in self.columns_meta]
        inp = self.query_one(".filter-input", FilterInput)
        replace_start, items = get_filter_completions(
            inp.value,
            inp.cursor_position,
            col_names,
            dialect=self.driver.dialect,
            explicit=explicit,
        )
        container = self.query_one(f"#{self.pane_id}-tab-data", TabPane).content_region
        anchor_x = inp.content_region.x + min(inp.cursor_position, inp.content_region.width)
        self._filter_popup.show(
            replace_start,
            items,
            container=container,
            anchor_x=anchor_x,
            anchor_y=inp.region.y + inp.region.height,
        )

    def accept_filter_completion(self) -> None:
        inp = self.query_one(".filter-input", FilterInput)

        def _apply(item, replace_start: int) -> None:
            cursor_pos = inp.cursor_position
            prefix = inp.value[:replace_start]
            suffix = inp.value[cursor_pos:]
            inp.value = prefix + item.label + suffix
            inp.cursor_position = len(prefix) + len(item.label)
            inp.focus()

        self._filter_popup.take_selected(_apply)

    def on_option_list_option_selected(self, event: OptionList.OptionSelected) -> None:
        if event.option_list.has_class("filter-autocomplete"):
            self.accept_filter_completion()

    def action_focus_filter(self) -> None:
        if self._in_text_input():
            return
        subtabs = self.query_one(".table-subtabs", TabbedContent)
        subtabs.active = self._subtab_id("tab-data")
        self.query_one(".filter-input", Input).focus()

    async def _run_guarded(
        self,
        action: Callable[[], Coroutine[Any, Any, None]],
    ) -> None:
        if self.has_staged_changes():
            self._guard_staged(action)
        else:
            await action()

    async def action_sort_current_column(self) -> None:
        if self._in_text_input():
            return
        grid = self.query_one(".data-grid", DataTable)
        col_idx = grid.cursor_column
        if 0 <= col_idx < len(self.columns):
            col_name = self.columns[col_idx]
            await self._run_guarded(lambda: self._toggle_sort(col_name))

    async def _step_page(self, delta: int) -> None:
        total_pages = max(1, math.ceil(self.total_rows / self.page_size)) if self.total_rows else 1
        target = self.page + delta
        if 1 <= target <= total_pages:
            self.page = target
            await self.load_page(recount=False)
            self._notify_state_changed()

    async def action_prev_page(self) -> None:
        if self._in_text_input():
            return
        if self.page > 1:
            await self._run_guarded(lambda: self._step_page(-1))

    async def action_next_page(self) -> None:
        if self._in_text_input():
            return
        total_pages = max(1, math.ceil(self.total_rows / self.page_size)) if self.total_rows else 1
        if self.page < total_pages:
            await self._run_guarded(lambda: self._step_page(1))

    async def action_reload_table(self) -> None:
        if self._in_text_input():
            return
        await self._run_guarded(self.reload_all)

    async def action_clear_filter(self) -> None:
        if self._in_text_input():
            return
        if self.where_clause:
            await self._run_guarded(lambda: self.apply_filter(""))

    def action_edit_cell(self) -> None:
        if self._in_text_input():
            return
        self.open_edit_selected_cell()

    def action_insert_row(self) -> None:
        if self._in_text_input():
            return
        self.open_insert_row()

    def action_duplicate_row(self) -> None:
        if self._in_text_input():
            return
        self.open_duplicate_selected_row()

    def action_save_staged(self) -> None:
        if self._in_text_input():
            return
        self.open_save_staged_changes()

    def action_revert_staged(self) -> None:
        if self._in_text_input():
            return
        self.revert_staged_changes()

    async def action_follow_fk(self) -> None:
        if self._in_text_input() or self._on_open_table is None:
            return
        subtabs = self.query_one(".table-subtabs", TabbedContent)
        if subtabs.active == self._subtab_id("tab-fks"):
            fk_grid = self.query_one(".fk-grid", DataTable)
            row_idx = fk_grid.cursor_row
            if 0 <= row_idx < len(self.foreign_keys_meta):
                fk = self.foreign_keys_meta[row_idx]
                self._on_open_table(
                    self.connection_id,
                    self.database,
                    fk.ref_schema or self.schema,
                    fk.ref_table,
                    "",
                )
            return
        if subtabs.active != self._subtab_id("tab-data") or not self.raw_rows:
            return
        grid = self.query_one(".data-grid", DataTable)
        row_idx = grid.cursor_row
        col_idx = grid.cursor_column
        if not (0 <= row_idx < len(self.raw_rows) and 0 <= col_idx < len(self.columns)):
            return
        col_name = self.columns[col_idx]
        fk = next((f for f in self.foreign_keys_meta if f.column == col_name), None)
        if fk is None:
            self.notify(f"Column '{col_name}' has no foreign key.", severity="warning")
            return
        value = self._effective_cell_value(row_idx, col_name)
        if value is None:
            self.notify(f"Cannot follow NULL foreign key '{col_name}'.", severity="warning")
            return
        if isinstance(value, (bytes, bytearray, memoryview)):
            self.notify(f"Cannot follow binary foreign key '{col_name}'.", severity="warning")
            return
        ref_schema = fk.ref_schema or self.schema
        ref_col = fk.ref_column
        if not ref_col:
            try:
                ref_cols = await asyncio.to_thread(self.driver.get_columns, ref_schema, fk.ref_table)
            except DatabaseError as exc:
                self.notify(f"Could not inspect '{fk.ref_table}': {exc}", severity="error")
                return
            ref_col = next((c.name for c in ref_cols if c.is_primary_key), "")
            if not ref_col:
                self.notify(
                    f"Could not determine referenced column on '{fk.ref_table}'.",
                    severity="warning",
                )
                return
        if isinstance(value, str) and ("\x00" in value or "\n" in value or "\r" in value):
            self.notify(
                "FK value contains control characters or newlines; filter manually.",
                severity="warning",
            )
            return
        where = f"{quote_ident(ref_col, self.driver.dialect)} = {format_sql_export_literal(value, self.driver.dialect)}"
        self._on_open_table(self.connection_id, self.database, ref_schema, fk.ref_table, where)

    def action_view_cell(self) -> None:
        if self._in_text_input():
            return
        self.open_view_selected_cell()

    def action_copy_cell(self) -> None:
        if self._in_text_input():
            return
        self.copy_selected_cell()

    async def _cycle_page_size_now(self) -> None:
        try:
            idx = PAGE_SIZES.index(self.page_size)
            self.page_size = PAGE_SIZES[(idx + 1) % len(PAGE_SIZES)]
        except ValueError:
            self.page_size = PAGE_SIZES[0]
        self.page = 1
        await self.load_page(recount=False)
        self._notify_state_changed()

    async def action_cycle_page_size(self) -> None:
        if self._in_text_input():
            return
        await self._run_guarded(self._cycle_page_size_now)

    def action_delete_row(self) -> None:
        if self._in_text_input():
            return
        self.toggle_delete_selected_row()

    def action_import_csv(self) -> None:
        if self._in_text_input():
            return
        self.open_import_csv()

    def action_export_data(self) -> None:
        if self._in_text_input():
            return
        self.open_export()

    def select_subtab(self, index: int) -> None:
        if 0 <= index < len(self._SUBTAB_CLASSES):
            suffix, selector = self._SUBTAB_CLASSES[index]
            subtabs = self.query_one(".table-subtabs", TabbedContent)
            subtabs.active = self._subtab_id(suffix)
            self.app.call_after_refresh(self.query_one(selector, Widget).focus)

    def action_switch_subtab(self, index: int) -> None:
        if self._in_text_input():
            return
        self.select_subtab(index)

    def on_key(self, event: Key) -> None:
        focused = self.app.focused
        if isinstance(focused, Input) and focused.has_class("filter-input"):
            if event.key == "escape":
                event.stop()
                event.prevent_default()
                self.query_one(".data-grid", DataTable).focus()
            elif event.key == "ctrl+l":
                event.stop()
                event.prevent_default()
                self._guard_staged(self._clear_filter_and_focus_grid)
            elif event.key in ("f5", "ctrl+r"):
                event.stop()
                event.prevent_default()
                self._guard_staged(self._submit_filter_from_input)

    async def _clear_filter_and_focus_grid(self) -> None:
        await self.apply_filter("")
        self.query_one(".data-grid", DataTable).focus()

    async def _submit_filter_from_input(self) -> None:
        ok = await self.apply_filter(self.query_one(".filter-input", Input).value)
        if ok:
            self.query_one(".data-grid", DataTable).focus()

    async def on_mount(self) -> None:
        tags = format_env_tags(self.driver.profile)
        badge = self.query_one(".conn-env-badge", Static)
        if tags:
            badge.update(Text(" ".join(label for label, _ in tags)))
            badge.remove_class("hidden")
            for _, css_cls in tags:
                badge.add_class(css_cls)
        if self.driver.profile.read_only or self.object_type == "view":
            for selector in (
                ".btn-insert",
                ".btn-duplicate",
                ".btn-edit",
                ".btn-delete",
                ".btn-import",
            ):
                self.query_one(selector, Button).disabled = True
        await self.reload_all()
        self._try_apply_pending_focus()

    async def reload_all(self) -> None:
        """Load data page and table metadata concurrently without blocking UI."""
        await asyncio.gather(self.load_page(), self.load_metadata())

    async def load_page(self, *, recount: bool = True) -> bool:
        error_box = self.query_one(".table-error", Static)
        try:
            result: PageResult = await asyncio.to_thread(
                self.driver.fetch_page,
                self.schema,
                self.table_name,
                self.page,
                self.page_size,
                self.where_clause,
                self.sort_col,
                self.sort_dir,
                None if recount else self.total_rows,
            )
        except DatabaseError as exc:
            error_box.update(Text(f"Error: {exc}"))
            error_box.add_class("visible")
            self.query_one(".page-info", Static).update("Query failed")
            return False

        error_box.update("")
        error_box.remove_class("visible")

        self.columns = result.columns
        self.raw_rows = result.rows
        self.total_rows = result.total_rows
        self.page = result.page
        self._clear_staged_state()

        grid = self.query_one(".data-grid", DataTable)
        grid.clear(columns=True)
        for col in result.columns:
            label = col
            if self.sort_col == col:
                arrow = "▲" if self.sort_dir == "ASC" else "▼"
                label = f"{col} {arrow}"
            grid.add_column(Text(label), key=col)
        for idx, row in enumerate(result.rows):
            cells = [
                self._format_grid_cell(idx, col, val, col_idx)
                for col_idx, (col, val) in enumerate(zip(result.columns, row, strict=True))
            ]
            grid.add_row(*cells, key=str(idx))

        total_pages = max(1, math.ceil(self.total_rows / self.page_size)) if self.total_rows else 1
        sort_suffix = f" | {self.sort_col} {self.sort_dir}" if self.sort_col else ""
        self.query_one(".page-info", Static).update(
            Text(
                f"{self.page}/{total_pages} ({self.page_size}/pg) | "
                f"{self.total_rows}r | {result.elapsed_ms:.1f}ms{sort_suffix}"
            )
        )
        return True

    async def load_metadata(self) -> None:
        try:
            cols, idxs, fks, ddl = await asyncio.gather(
                asyncio.to_thread(self.driver.get_columns, self.schema, self.table_name),
                asyncio.to_thread(self.driver.get_indexes, self.schema, self.table_name),
                asyncio.to_thread(self.driver.get_foreign_keys, self.schema, self.table_name),
                asyncio.to_thread(self.driver.get_ddl, self.schema, self.table_name),
            )
        except DatabaseError as exc:
            self.notify(f"Metadata error: {exc}", severity="warning")
            return

        self.columns_meta = cols
        self.foreign_keys_meta = fks
        self._render_columns(cols)
        self._render_indexes(idxs)
        self._render_fks(fks)
        self.query_one(".ddl-view", TextArea).load_text(ddl)

    def _render_columns(self, cols: list[ColumnInfo]) -> None:
        grid = self.query_one(".cols-grid", DataTable)
        grid.clear(columns=True)
        grid.add_columns("Column", "Type", "Nullable", "Default", "PK")
        for c in cols:
            grid.add_row(
                Text(c.name),
                Text(c.data_type),
                "YES" if c.nullable else "NO",
                Text("" if c.default is None else c.default),
                "PK" if c.is_primary_key else "",
            )

    def _render_indexes(self, idxs: list[IndexInfo]) -> None:
        grid = self.query_one(".idx-grid", DataTable)
        grid.clear(columns=True)
        grid.add_columns("Index", "Unique", "Columns")
        for ix in idxs:
            grid.add_row(
                Text(ix.name),
                "YES" if ix.unique else "NO",
                Text(", ".join(ix.columns)),
            )

    def _render_fks(self, fks: list[ForeignKeyInfo]) -> None:
        grid = self.query_one(".fk-grid", DataTable)
        grid.clear(columns=True)
        grid.add_columns("Column", "Ref Table", "Ref Column", "On Update", "On Delete")
        for fk in fks:
            ref_label = (
                f"{fk.ref_schema}.{fk.ref_table}"
                if fk.ref_schema and fk.ref_schema != self.schema
                else fk.ref_table
            )
            grid.add_row(
                Text(fk.column),
                Text(ref_label),
                Text(fk.ref_column),
                Text(fk.on_update),
                Text(fk.on_delete),
            )

    def _pk_columns(self) -> list[str]:
        return [c.name for c in self.columns_meta if c.is_primary_key]

    def _extract_pk_values(self, row_index: int) -> dict[str, Any] | None:
        pk_cols = self._pk_columns()
        if not pk_cols or row_index < 0 or row_index >= len(self.raw_rows):
            return None
        row = self.raw_rows[row_index]
        col_idx = {name: i for i, name in enumerate(self.columns)}
        pk_vals: dict[str, Any] = {}
        for pk_col in pk_cols:
            if pk_col not in col_idx:
                return None
            pk_vals[pk_col] = row[col_idx[pk_col]]
        return pk_vals

    def _ensure_editable(self) -> bool:
        if self.driver.profile.read_only:
            self.notify("Connection is read-only.", severity="warning")
            return False
        if self.object_type == "view":
            self.notify("Views are read-only.", severity="warning")
            return False
        if not self._pk_columns():
            self.notify(
                f"Table '{self.table_name}' has no primary key; inline editing disabled.",
                severity="warning",
            )
            return False
        return True

    def has_staged_changes(self) -> bool:
        return bool(self._staged_updates or self._staged_deletes)

    def _staged_counts(self) -> tuple[int, int]:
        edits = sum(1 for row_idx, _ in self._staged_updates if row_idx not in self._staged_deletes)
        return edits, len(self._staged_deletes)

    def _staged_summary_text(self) -> str:
        edits, deletes = self._staged_counts()
        parts: list[str] = []
        if edits:
            parts.append(f"{edits} cell edit(s)")
        if deletes:
            parts.append(f"{deletes} row delete(s)")
        return ", ".join(parts)

    def _clear_staged_state(self) -> None:
        self._staged_updates.clear()
        self._staged_deletes.clear()
        self._update_staged_bar()

    def _update_staged_bar(self) -> None:
        bar = self.query_one(".staged-bar", Horizontal)
        info = self.query_one(".staged-info", Static)
        if not self.has_staged_changes():
            bar.add_class("hidden")
            info.update("")
            return
        bar.remove_class("hidden")
        info.update(Text(f"Staged: {self._staged_summary_text()}"))

    def _effective_cell_value(self, row_idx: int, col_name: str) -> Any:
        key = (row_idx, col_name)
        if key in self._staged_updates:
            return self._staged_updates[key]
        return self.raw_rows[row_idx][self.columns.index(col_name)]

    @staticmethod
    def _same_value(orig: Any, new_val: Any) -> bool:
        if orig is None and new_val is None:
            return True
        if orig is None or new_val is None:
            return False
        return str(orig) == str(new_val)

    def _format_grid_cell(self, row_idx: int, col_name: str, raw_value: Any, col_idx: int) -> Text:
        if row_idx in self._staged_deletes:
            val = self._staged_updates.get((row_idx, col_name), raw_value)
            prefix = "- " if col_idx == 0 else ""
            style = self.get_component_rich_style("table--cell-deleted", partial=True)
            return Text(f"{prefix}{format_cell(val)}", style=style)
        if (row_idx, col_name) in self._staged_updates:
            style = self.get_component_rich_style("table--cell-modified", partial=True)
            return Text(f"* {format_cell(self._staged_updates[(row_idx, col_name)])}", style=style)
        return Text(format_cell(raw_value))

    def _refresh_grid_cell(self, row_idx: int, col_idx: int) -> None:
        if not (0 <= row_idx < len(self.raw_rows) and 0 <= col_idx < len(self.columns)):
            return
        col_name = self.columns[col_idx]
        grid = self.query_one(".data-grid", DataTable)
        grid.update_cell(
            str(row_idx),
            col_name,
            self._format_grid_cell(row_idx, col_name, self.raw_rows[row_idx][col_idx], col_idx),
            update_width=True,
        )

    def _refresh_grid_row(self, row_idx: int) -> None:
        if not (0 <= row_idx < len(self.raw_rows)):
            return
        for col_idx in range(len(self.columns)):
            self._refresh_grid_cell(row_idx, col_idx)

    def _discard_staged_and_refresh(self) -> None:
        affected_rows = {row_idx for row_idx, _ in self._staged_updates} | set(self._staged_deletes)
        self._clear_staged_state()
        for row_idx in sorted(affected_rows):
            self._refresh_grid_row(row_idx)

    def _guard_staged(self, action: Callable[[], Coroutine[Any, Any, None]]) -> None:
        if not self.has_staged_changes():
            self.run_worker(action(), exclusive=False)
            return

        def _on_confirm(confirmed: bool | None) -> None:
            if not confirmed:
                return
            self._discard_staged_and_refresh()
            self.run_worker(action(), exclusive=False)

        self.app.push_screen(
            ConfirmSqlModal(
                "Unsaved Changes",
                f"Discard staged changes ({self._staged_summary_text()})?",
                confirm_label="Discard",
            ),
            _on_confirm,
        )

    def request_apply_filter(self, where_clause: str) -> None:
        subtabs = self.query_one(".table-subtabs", TabbedContent)
        subtabs.active = self._subtab_id("tab-data")

        async def _apply_and_focus() -> None:
            ok = await self.apply_filter(where_clause)
            if ok:
                self.query_one(".data-grid", DataTable).focus()

        self._guard_staged(_apply_and_focus)

    def open_edit_selected_cell(self) -> None:
        if not self._ensure_editable() or not self.raw_rows:
            return
        grid = self.query_one(".data-grid", DataTable)
        row_idx = grid.cursor_row
        col_idx = grid.cursor_column
        if row_idx < 0 or row_idx >= len(self.raw_rows) or col_idx < 0 or col_idx >= len(self.columns):
            return
        if row_idx in self._staged_deletes:
            self.notify(
                "Row is marked for deletion; press d to unmark or u to revert.",
                severity="warning",
            )
            return
        pk_vals = self._extract_pk_values(row_idx)
        if not pk_vals:
            self.notify("Could not resolve primary key for selected row.", severity="warning")
            return
        col_name = self.columns[col_idx]
        col_info = next((c for c in self.columns_meta if c.name == col_name), None)
        current_value = self._effective_cell_value(row_idx, col_name)
        if isinstance(current_value, (bytes, bytearray, memoryview)):
            self.notify(
                "Binary cells cannot be edited inline; use SQL.",
                severity="warning",
            )
            return

        def _on_edit_done(result: tuple[bool, Any] | None) -> None:
            if result is None:
                return
            confirmed, new_value = result
            if not confirmed:
                return
            orig_value = self.raw_rows[row_idx][col_idx]
            if self._same_value(orig_value, new_value):
                self._staged_updates.pop((row_idx, col_name), None)
            else:
                self._staged_updates[(row_idx, col_name)] = new_value
            self._refresh_grid_cell(row_idx, col_idx)
            self._update_staged_bar()

        self.app.push_screen(
            EditCellModal(
                dialect=self.driver.dialect,
                schema=self.schema,
                table=self.table_name,
                column=col_name,
                data_type=col_info.data_type if col_info else "ANY",
                nullable=col_info.nullable if col_info else True,
                current_value=current_value,
                pk_values=pk_vals,
            ),
            _on_edit_done,
        )

    def toggle_delete_selected_row(self) -> None:
        if not self._ensure_editable() or not self.raw_rows:
            return
        grid = self.query_one(".data-grid", DataTable)
        row_idx = grid.cursor_row
        if not (0 <= row_idx < len(self.raw_rows)):
            return
        if not self._extract_pk_values(row_idx):
            self.notify("Could not resolve primary key for selected row.", severity="warning")
            return
        if row_idx in self._staged_deletes:
            self._staged_deletes.remove(row_idx)
        else:
            self._staged_deletes.add(row_idx)
        self._refresh_grid_row(row_idx)
        self._update_staged_bar()

    def _build_staged_batch(
        self,
    ) -> tuple[list[tuple[dict[str, Any], dict[str, Any]]], list[dict[str, Any]], str]:
        updates_batch: list[tuple[dict[str, Any], dict[str, Any]]] = []
        deletes_batch: list[dict[str, Any]] = []
        previews: list[str] = []

        modified_rows = sorted(
            {row_idx for row_idx, _ in self._staged_updates if row_idx not in self._staged_deletes}
        )
        for row_idx in modified_rows:
            pk_vals = self._extract_pk_values(row_idx)
            if not pk_vals:
                continue
            col_updates = {
                col: self._staged_updates[(row_idx, col)]
                for col in self.columns
                if (row_idx, col) in self._staged_updates
            }
            if not col_updates:
                continue
            updates_batch.append((col_updates, pk_vals))
            _, _, preview = build_row_update_statement(
                self.driver.dialect, self.schema, self.table_name, col_updates, pk_vals
            )
            previews.append(preview)

        for row_idx in sorted(self._staged_deletes):
            pk_vals = self._extract_pk_values(row_idx)
            if not pk_vals:
                continue
            deletes_batch.append(pk_vals)
            _, _, preview = build_delete_statement(
                self.driver.dialect, self.schema, self.table_name, pk_vals
            )
            previews.append(preview)

        return updates_batch, deletes_batch, "\n".join(previews)

    def open_save_staged_changes(self) -> None:
        if self.driver.profile.read_only:
            self.notify("Connection is read-only.", severity="warning")
            return
        if not self.has_staged_changes():
            self.notify("No staged changes to save.")
            return
        updates_batch, deletes_batch, preview = self._build_staged_batch()
        total_stmts = len(updates_batch) + len(deletes_batch)
        if total_stmts == 0:
            self._clear_staged_state()
            return

        def _on_confirm(confirmed: bool | None) -> None:
            if confirmed:
                self.run_worker(
                    self._commit_staged_changes(updates_batch, deletes_batch),
                    exclusive=False,
                )

        self.app.push_screen(
            ConfirmSqlModal(
                f"Save {total_stmts} Statement(s)",
                preview,
                confirm_label="Commit",
                confirm_classes="btn-danger" if deletes_batch else "btn-primary",
            ),
            _on_confirm,
        )

    async def _commit_staged_changes(
        self,
        updates_batch: list[tuple[dict[str, Any], dict[str, Any]]],
        deletes_batch: list[dict[str, Any]],
    ) -> None:
        try:
            affected = await asyncio.to_thread(
                self.driver.apply_staged_changes,
                self.schema,
                self.table_name,
                updates_batch,
                deletes_batch,
            )
        except DatabaseError as exc:
            self.notify(f"Save failed (rolled back): {exc}", severity="error")
            return
        self._clear_staged_state()
        self.notify(f"Committed {affected} row(s).")
        await self.load_page()

    def revert_staged_changes(self) -> None:
        if not self.has_staged_changes():
            self.notify("No staged changes to revert.")
            return
        self._discard_staged_and_refresh()
        self.notify("Reverted staged changes.")

    def _open_insert_row_now(self) -> None:
        def _on_submit(values: dict[str, Any] | None) -> None:
            if values is not None:
                self.run_worker(self._apply_row_insert(values), exclusive=False)

        self.app.push_screen(
            InsertRowModal(
                dialect=self.driver.dialect,
                schema=self.schema,
                table=self.table_name,
                columns=self.columns_meta,
            ),
            _on_submit,
        )

    def _ensure_writable_table(self) -> bool:
        if self.driver.profile.read_only:
            self.notify("Connection is read-only.", severity="warning")
            return False
        if self.object_type == "view":
            self.notify("Views are read-only.", severity="warning")
            return False
        if not self.columns_meta:
            self.notify("Column metadata not loaded yet.", severity="warning")
            return False
        return True

    def open_insert_row(self) -> None:
        if not self._ensure_writable_table():
            return
        if self.has_staged_changes():
            async def _open() -> None:
                self._open_insert_row_now()

            self._guard_staged(_open)
            return
        self._open_insert_row_now()

    def _open_duplicate_row_now(self, initial_values: dict[str, Any]) -> None:
        def _on_submit(values: dict[str, Any] | None) -> None:
            if values is not None:
                self.run_worker(self._apply_row_insert(values), exclusive=False)

        self.app.push_screen(
            InsertRowModal(
                dialect=self.driver.dialect,
                schema=self.schema,
                table=self.table_name,
                columns=self.columns_meta,
                initial_values=initial_values,
                title=f"Duplicate Row: {self.table_name}",
            ),
            _on_submit,
        )

    def open_duplicate_selected_row(self) -> None:
        if not self._ensure_writable_table() or not self.raw_rows:
            return
        grid = self.query_one(".data-grid", DataTable)
        row_idx = grid.cursor_row
        if not (0 <= row_idx < len(self.raw_rows)):
            return
        initial_values: dict[str, Any] = {}
        skipped_binary = False
        for col in self.columns_meta:
            if col.is_primary_key or col.name not in self.columns:
                continue
            val = self._effective_cell_value(row_idx, col.name)
            if val is None:
                continue
            if isinstance(val, (bytes, bytearray, memoryview)):
                skipped_binary = True
                continue
            initial_values[col.name] = val
        if skipped_binary:
            self.notify("Skipped binary column(s) while duplicating row.", severity="warning")
        if self.has_staged_changes():
            async def _open() -> None:
                self._open_duplicate_row_now(initial_values)

            self._guard_staged(_open)
            return
        self._open_duplicate_row_now(initial_values)

    async def _apply_row_insert(self, values: dict[str, Any]) -> None:
        try:
            affected = await asyncio.to_thread(
                self.driver.insert_row,
                self.schema,
                self.table_name,
                values,
            )
        except DatabaseError as exc:
            self.notify(f"Insert failed: {exc}", severity="error")
            return
        self.notify(f"Inserted {affected} row(s).")
        await self.load_page()

    def _selected_cell(self) -> tuple[str, Any] | None:
        cell = selected_grid_cell(
            self.query_one(".data-grid", DataTable), self.columns, self.raw_rows
        )
        if cell is None:
            return None
        row_idx = self.query_one(".data-grid", DataTable).cursor_row
        col_name = cell[0]
        return col_name, self._effective_cell_value(row_idx, col_name)

    def open_view_selected_cell(self) -> None:
        cell = self._selected_cell()
        if cell is not None:
            self.app.push_screen(CellDetailModal(cell[0], cell[1]))

    def copy_selected_cell(self) -> None:
        cell = self._selected_cell()
        if cell is not None:
            copy_cell_value(self, cell[1])

    def _open_import_csv_now(self) -> None:
        def _on_done(result: ImportResult | None) -> None:
            if result is None:
                return
            self.notify(
                f"Imported {result.rows_inserted} row(s) in {result.elapsed_ms:.1f} ms."
            )
            self.run_worker(self.load_page(), exclusive=False)

        self.app.push_screen(
            CsvImportModal(
                driver=self.driver,
                schema=self.schema,
                table=self.table_name,
                columns=self.columns_meta,
            ),
            _on_done,
        )

    def open_import_csv(self) -> None:
        if self.driver.profile.read_only:
            self.notify("Connection is read-only.", severity="warning")
            return
        if self.object_type == "view":
            self.notify("Views are read-only.", severity="warning")
            return
        if not self.columns_meta:
            self.notify("Column metadata not loaded yet.", severity="warning")
            return
        if self.has_staged_changes():
            async def _open() -> None:
                self._open_import_csv_now()

            self._guard_staged(_open)
            return
        self._open_import_csv_now()

    def open_export(self) -> None:
        prompt_export(
            self,
            columns=self.columns,
            default_stem=self.table_name,
            default_table=self.table_name,
            allow_full_table=True,
            page_row_count=len(self.raw_rows),
            total_row_count=self.total_rows,
            on_confirm=lambda cfg: self.run_worker(self._run_export(cfg), exclusive=False),
        )

    async def _run_export(self, cfg: ExportConfig) -> None:
        try:
            if cfg.scope == "page":
                cols = list(self.columns)
                rows = list(self.raw_rows)
                count = await asyncio.to_thread(
                    export_rows,
                    cfg.path,
                    cols,
                    rows,
                    fmt=cfg.fmt,
                    dialect=self.driver.dialect,
                    table=cfg.table_name,
                    schema=self.schema,
                )
            else:
                def _write(cols: list[str], row_iter: Iterator[tuple[Any, ...]]) -> int:
                    return export_rows(
                        cfg.path,
                        cols,
                        row_iter,
                        fmt=cfg.fmt,
                        dialect=self.driver.dialect,
                        table=cfg.table_name,
                        schema=self.schema,
                    )

                count = await asyncio.to_thread(
                    self.driver.export_rows,
                    self.schema,
                    self.table_name,
                    _write,
                    where=self.where_clause,
                    sort_col=self.sort_col,
                    sort_dir=self.sort_dir,
                )
        except (DatabaseError, OSError, ValueError) as exc:
            self.notify(f"Export failed: {exc}", severity="error")
            return
        self.notify(f"Exported {count} rows ({cfg.fmt.upper()}) to {cfg.path}")

    async def _toggle_sort(self, col_name: str) -> None:
        if not col_name or col_name not in self.columns:
            return
        if self.sort_col != col_name:
            self.sort_col = col_name
            self.sort_dir = "ASC"
        elif self.sort_dir == "ASC":
            self.sort_dir = "DESC"
        else:
            self.sort_col = None
            self.sort_dir = "ASC"
        self.page = 1
        await self.load_page(recount=False)
        self._notify_state_changed()

    async def apply_filter(self, where_clause: str) -> bool:
        self.hide_filter_completion()
        self.where_clause = where_clause.strip()
        self.query_one(".filter-input", Input).value = self.where_clause
        self.page = 1
        ok = await self.load_page()
        self._notify_state_changed()
        return ok

    async def on_input_submitted(self, event: Input.Submitted) -> None:
        if event.input.has_class("filter-input"):
            await self._run_guarded(self._submit_filter_from_input)

    async def on_button_pressed(self, event: Button.Pressed) -> None:
        btn = event.button
        if btn.has_class("btn-apply"):
            value = self.query_one(".filter-input", Input).value
            await self._run_guarded(lambda: self.apply_filter(value))
        elif btn.has_class("btn-clear"):
            await self._run_guarded(lambda: self.apply_filter(""))
        elif btn.has_class("btn-prev"):
            if self.page > 1:
                await self._run_guarded(lambda: self._step_page(-1))
        elif btn.has_class("btn-next"):
            total_pages = max(1, math.ceil(self.total_rows / self.page_size)) if self.total_rows else 1
            if self.page < total_pages:
                await self._run_guarded(lambda: self._step_page(1))
        elif btn.has_class("btn-insert"):
            self.open_insert_row()
        elif btn.has_class("btn-duplicate"):
            self.open_duplicate_selected_row()
        elif btn.has_class("btn-edit"):
            self.open_edit_selected_cell()
        elif btn.has_class("btn-delete"):
            self.toggle_delete_selected_row()
        elif btn.has_class("btn-save"):
            self.open_save_staged_changes()
        elif btn.has_class("btn-revert"):
            self.revert_staged_changes()
        elif btn.has_class("btn-import"):
            self.open_import_csv()
        elif btn.has_class("btn-export"):
            self.open_export()

    async def on_data_table_header_selected(self, event: DataTable.HeaderSelected) -> None:
        if not event.data_table.has_class("data-grid"):
            return
        col_name = str(event.column_key.value)
        await self._run_guarded(lambda: self._toggle_sort(col_name))

    def on_data_table_cell_selected(self, event: DataTable.CellSelected) -> None:
        if event.data_table.has_class("data-grid"):
            self.open_edit_selected_cell()
