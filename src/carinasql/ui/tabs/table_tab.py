"""Table/View tab pane with Data, Columns, Indexes, Foreign Keys, and DDL sub-tabs."""

from __future__ import annotations

import asyncio
import math
from collections.abc import Callable
from typing import Any, Literal

from rich.text import Text
from textual import events
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal
from textual.events import Key
from textual.widget import Widget
from textual.widgets import Button, DataTable, Input, OptionList, Static, TabbedContent, TabPane, TextArea
from textual.widgets.option_list import Option

from carinasql.db import (
    ColumnInfo,
    DatabaseDriver,
    DatabaseError,
    ForeignKeyInfo,
    IndexInfo,
    PageResult,
)
from carinasql.sql_complete import CompletionItem, get_filter_completions
from carinasql.sql_utils import build_delete_statement, format_cell
from carinasql.ui.helpers import (
    copy_cell_value,
    detect_sql_language,
    prompt_export_csv,
    selected_grid_cell,
)
from carinasql.ui.modals import CellDetailModal, ConfirmSqlModal, EditCellModal, InsertRowModal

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

    BINDINGS = [
        Binding("slash", "focus_filter", "Filter"),
        Binding("s", "sort_current_column", "Sort"),
        Binding("[", "prev_page", "Prev", show=False),
        Binding("]", "next_page", "Next", show=False),
        Binding("r", "reload_table", "Reload", show=False),
        Binding("c", "clear_filter", "Clear", show=False),
        Binding("i", "insert_row", "Insert", show=False),
        Binding("v", "view_cell", "View", show=False),
        Binding("y", "copy_cell", "Copy", show=False),
        Binding("p", "cycle_page_size", "Page Size", show=False),
        Binding("e", "edit_cell", "Edit"),
        Binding("d", "delete_row", "Del"),
        Binding("x", "export_csv", "CSV"),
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
        on_state_changed: Callable[[], None] | None = None,
    ) -> None:
        super().__init__(title, id=pane_id)
        self.pane_id = pane_id
        self.connection_id = connection_id
        self.database = database
        self.driver = driver
        self.schema = schema
        self.table_name = table_name
        self.object_type = object_type
        self._on_state_changed = on_state_changed

        self.page = max(1, page)
        self.page_size = page_size
        self.total_rows = 0
        self.where_clause = where_clause
        self.sort_col: str | None = sort_col
        self.sort_dir: str = "DESC" if sort_dir.upper() == "DESC" else "ASC"

        self.columns: list[str] = []
        self.raw_rows: list[tuple[Any, ...]] = []
        self.columns_meta: list[ColumnInfo] = []
        self._filter_completions: list[CompletionItem] = []
        self._filter_replace_start: int = 0

    def compose(self) -> ComposeResult:
        sql_lang = detect_sql_language()
        with TabbedContent(id=f"{self.pane_id}-subtabs", classes="table-subtabs"):
            with TabPane("Data", id=f"{self.pane_id}-tab-data"):
                with Horizontal(classes="filter-bar"):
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
                with Horizontal(classes="pager-bar"):
                    yield Button("Prev", classes="btn-prev")
                    yield Static("Loading...", classes="page-info")
                    yield Button("Next", classes="btn-next")
                    yield Button("+Row", classes="btn-insert")
                    yield Button("Edit", classes="btn-edit")
                    yield Button("Del", classes="btn-delete btn-danger")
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
        return self.query_one(".data-grid", DataTable)

    def focus_primary(self) -> None:
        self._active_subtab_widget().focus()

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
        try:
            popup = self.query_one(".filter-autocomplete", OptionList)
        except Exception:
            return False
        return bool(self._filter_completions) and popup.display

    def hide_filter_completion(self) -> None:
        self._filter_completions = []
        try:
            popup = self.query_one(".filter-autocomplete", OptionList)
        except Exception:
            return
        popup.display = False

    def move_filter_completion(self, delta: int) -> None:
        if not self._filter_completions:
            return
        popup = self.query_one(".filter-autocomplete", OptionList)
        current = popup.highlighted if popup.highlighted is not None else 0
        popup.highlighted = (current + delta) % len(self._filter_completions)

    def trigger_filter_completion(self, *, explicit: bool) -> None:
        col_names = self.columns or [c.name for c in self.columns_meta]
        inp = self.query_one(".filter-input", FilterInput)
        replace_start, items = get_filter_completions(
            inp.value,
            inp.cursor_position,
            col_names,
            explicit=explicit,
        )
        if not items:
            self.hide_filter_completion()
            return

        self._filter_replace_start = replace_start
        self._filter_completions = items
        popup = self.query_one(".filter-autocomplete", OptionList)
        popup.clear_options()
        for idx, item in enumerate(items):
            popup.add_option(Option(Text(f"{item.label} [{item.kind}]"), id=str(idx)))
        popup.highlighted = 0

        container = self.query_one(f"#{self.pane_id}-tab-data", TabPane).content_region
        popup_width = 42
        abs_x = max(
            0,
            min(
                inp.content_region.x + min(inp.cursor_position, inp.content_region.width),
                max(0, self.app.size.width - popup_width),
            ),
        )
        abs_y = inp.region.y + inp.region.height
        popup.styles.offset = (abs_x - container.x, max(0, abs_y - container.y))
        popup.display = True

    def accept_filter_completion(self) -> None:
        if not self._filter_completions:
            return
        popup = self.query_one(".filter-autocomplete", OptionList)
        idx = popup.highlighted if popup.highlighted is not None else 0
        if not (0 <= idx < len(self._filter_completions)):
            self.hide_filter_completion()
            return
        item = self._filter_completions[idx]
        inp = self.query_one(".filter-input", FilterInput)
        cursor_pos = inp.cursor_position
        prefix = inp.value[: self._filter_replace_start]
        suffix = inp.value[cursor_pos:]
        inp.value = prefix + item.label + suffix
        inp.cursor_position = len(prefix) + len(item.label)
        self.hide_filter_completion()
        inp.focus()

    def on_option_list_option_selected(self, event: OptionList.OptionSelected) -> None:
        if event.option_list.has_class("filter-autocomplete"):
            self.accept_filter_completion()

    def action_focus_filter(self) -> None:
        if self._in_text_input():
            return
        subtabs = self.query_one(".table-subtabs", TabbedContent)
        subtabs.active = self._subtab_id("tab-data")
        self.query_one(".filter-input", Input).focus()

    async def action_sort_current_column(self) -> None:
        if self._in_text_input():
            return
        grid = self.query_one(".data-grid", DataTable)
        col_idx = grid.cursor_column
        if 0 <= col_idx < len(self.columns):
            await self._toggle_sort(self.columns[col_idx])

    async def action_prev_page(self) -> None:
        if self._in_text_input():
            return
        if self.page > 1:
            self.page -= 1
            await self.load_page(recount=False)
            self._notify_state_changed()

    async def action_next_page(self) -> None:
        if self._in_text_input():
            return
        total_pages = max(1, math.ceil(self.total_rows / self.page_size)) if self.total_rows else 1
        if self.page < total_pages:
            self.page += 1
            await self.load_page(recount=False)
            self._notify_state_changed()

    async def action_reload_table(self) -> None:
        if self._in_text_input():
            return
        await self.reload_all()

    async def action_clear_filter(self) -> None:
        if self._in_text_input():
            return
        if self.where_clause:
            await self.apply_filter("")

    def action_edit_cell(self) -> None:
        if self._in_text_input():
            return
        self.open_edit_selected_cell()

    def action_insert_row(self) -> None:
        if self._in_text_input():
            return
        self.open_insert_row()

    def action_view_cell(self) -> None:
        if self._in_text_input():
            return
        self.open_view_selected_cell()

    def action_copy_cell(self) -> None:
        if self._in_text_input():
            return
        self.copy_selected_cell()

    async def action_cycle_page_size(self) -> None:
        if self._in_text_input():
            return
        try:
            idx = PAGE_SIZES.index(self.page_size)
            self.page_size = PAGE_SIZES[(idx + 1) % len(PAGE_SIZES)]
        except ValueError:
            self.page_size = PAGE_SIZES[0]
        self.page = 1
        await self.load_page(recount=False)
        self._notify_state_changed()

    def action_delete_row(self) -> None:
        if self._in_text_input():
            return
        self.open_delete_selected_row()

    def action_export_csv(self) -> None:
        if self._in_text_input():
            return
        self.open_export_csv()

    def action_switch_subtab(self, index: int) -> None:
        if self._in_text_input():
            return
        if 0 <= index < len(self._SUBTAB_CLASSES):
            suffix, selector = self._SUBTAB_CLASSES[index]
            subtabs = self.query_one(".table-subtabs", TabbedContent)
            subtabs.active = self._subtab_id(suffix)
            self.app.call_after_refresh(self.query_one(selector, Widget).focus)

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
                self.run_worker(self._clear_filter_and_focus_grid(), exclusive=False)
            elif event.key in ("f5", "ctrl+r"):
                event.stop()
                event.prevent_default()
                self.run_worker(self._submit_filter_from_input(), exclusive=False)

    async def _clear_filter_and_focus_grid(self) -> None:
        await self.apply_filter("")
        self.query_one(".data-grid", DataTable).focus()

    async def _submit_filter_from_input(self) -> None:
        ok = await self.apply_filter(self.query_one(".filter-input", Input).value)
        if ok:
            self.query_one(".data-grid", DataTable).focus()

    async def on_mount(self) -> None:
        await self.reload_all()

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

        grid = self.query_one(".data-grid", DataTable)
        grid.clear(columns=True)
        for col in result.columns:
            label = col
            if self.sort_col == col:
                arrow = "▲" if self.sort_dir == "ASC" else "▼"
                label = f"{col} {arrow}"
            grid.add_column(label, key=col)
        for idx, row in enumerate(result.rows):
            grid.add_row(*(format_cell(v) for v in row), key=str(idx))

        total_pages = max(1, math.ceil(self.total_rows / self.page_size)) if self.total_rows else 1
        sort_suffix = f" | {self.sort_col} {self.sort_dir}" if self.sort_col else ""
        self.query_one(".page-info", Static).update(
            Text(
                f"{self.page}/{total_pages} ({self.page_size}/pg) | "
                f"{self.total_rows} rows | {result.elapsed_ms:.1f}ms{sort_suffix}"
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
                c.name,
                c.data_type,
                "YES" if c.nullable else "NO",
                "" if c.default is None else c.default,
                "PK" if c.is_primary_key else "",
            )

    def _render_indexes(self, idxs: list[IndexInfo]) -> None:
        grid = self.query_one(".idx-grid", DataTable)
        grid.clear(columns=True)
        grid.add_columns("Index", "Unique", "Columns")
        for ix in idxs:
            grid.add_row(ix.name, "YES" if ix.unique else "NO", ", ".join(ix.columns))

    def _render_fks(self, fks: list[ForeignKeyInfo]) -> None:
        grid = self.query_one(".fk-grid", DataTable)
        grid.clear(columns=True)
        grid.add_columns("Column", "Ref Table", "Ref Column", "On Update", "On Delete")
        for fk in fks:
            grid.add_row(fk.column, fk.ref_table, fk.ref_column, fk.on_update, fk.on_delete)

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

    def open_edit_selected_cell(self) -> None:
        if not self._ensure_editable() or not self.raw_rows:
            return
        grid = self.query_one(".data-grid", DataTable)
        row_idx = grid.cursor_row
        col_idx = grid.cursor_column
        if row_idx < 0 or row_idx >= len(self.raw_rows) or col_idx < 0 or col_idx >= len(self.columns):
            return
        pk_vals = self._extract_pk_values(row_idx)
        if not pk_vals:
            self.notify("Could not resolve primary key for selected row.", severity="warning")
            return
        col_name = self.columns[col_idx]
        col_info = next((c for c in self.columns_meta if c.name == col_name), None)
        current_value = self.raw_rows[row_idx][col_idx]

        def _on_edit_done(result: tuple[bool, Any] | None) -> None:
            if result is None:
                return
            confirmed, new_value = result
            if not confirmed:
                return
            self.run_worker(
                self._apply_cell_update(col_name, new_value, pk_vals),
                exclusive=False,
            )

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

    async def _apply_cell_update(
        self,
        column: str,
        new_value: Any,
        pk_values: dict[str, Any],
    ) -> None:
        try:
            affected = await asyncio.to_thread(
                self.driver.update_cell,
                self.schema,
                self.table_name,
                column,
                new_value,
                pk_values,
            )
        except DatabaseError as exc:
            self.notify(f"Update failed: {exc}", severity="error")
            return
        self.notify(f"Updated {affected} row(s).")
        await self.load_page()

    def open_delete_selected_row(self) -> None:
        if not self._ensure_editable() or not self.raw_rows:
            return
        grid = self.query_one(".data-grid", DataTable)
        pk_vals = self._extract_pk_values(grid.cursor_row)
        if not pk_vals:
            self.notify("Could not resolve primary key for selected row.", severity="warning")
            return
        _, _, preview = build_delete_statement(
            self.driver.dialect, self.schema, self.table_name, pk_vals
        )

        def _on_confirm(confirmed: bool | None) -> None:
            if confirmed:
                self.run_worker(self._apply_row_delete(pk_vals), exclusive=False)

        self.app.push_screen(
            ConfirmSqlModal("Confirm Row Delete", preview, confirm_label="Delete"),
            _on_confirm,
        )

    async def _apply_row_delete(self, pk_values: dict[str, Any]) -> None:
        try:
            affected = await asyncio.to_thread(
                self.driver.delete_row,
                self.schema,
                self.table_name,
                pk_values,
            )
        except DatabaseError as exc:
            self.notify(f"Delete failed: {exc}", severity="error")
            return
        self.notify(f"Deleted {affected} row(s).")
        await self.load_page()

    def open_insert_row(self) -> None:
        if self.object_type == "view":
            self.notify("Views are read-only.", severity="warning")
            return
        if not self.columns_meta:
            self.notify("Column metadata not loaded yet.", severity="warning")
            return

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
        return selected_grid_cell(
            self.query_one(".data-grid", DataTable), self.columns, self.raw_rows
        )

    def open_view_selected_cell(self) -> None:
        cell = self._selected_cell()
        if cell is not None:
            self.app.push_screen(CellDetailModal(cell[0], cell[1]))

    def copy_selected_cell(self) -> None:
        cell = self._selected_cell()
        if cell is not None:
            copy_cell_value(self, cell[1])

    def open_export_csv(self) -> None:
        prompt_export_csv(self, self.columns, self.raw_rows, f"{self.table_name}.csv")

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
            ok = await self.apply_filter(event.value)
            if ok:
                self.query_one(".data-grid", DataTable).focus()

    async def on_button_pressed(self, event: Button.Pressed) -> None:
        btn = event.button
        if btn.has_class("btn-apply"):
            await self.apply_filter(self.query_one(".filter-input", Input).value)
        elif btn.has_class("btn-clear"):
            await self.apply_filter("")
        elif btn.has_class("btn-prev"):
            if self.page > 1:
                self.page -= 1
                await self.load_page(recount=False)
                self._notify_state_changed()
        elif btn.has_class("btn-next"):
            total_pages = max(1, math.ceil(self.total_rows / self.page_size)) if self.total_rows else 1
            if self.page < total_pages:
                self.page += 1
                await self.load_page(recount=False)
                self._notify_state_changed()
        elif btn.has_class("btn-insert"):
            self.open_insert_row()
        elif btn.has_class("btn-edit"):
            self.open_edit_selected_cell()
        elif btn.has_class("btn-delete"):
            self.open_delete_selected_row()
        elif btn.has_class("btn-export"):
            self.open_export_csv()

    async def on_data_table_header_selected(self, event: DataTable.HeaderSelected) -> None:
        if not event.data_table.has_class("data-grid"):
            return
        await self._toggle_sort(str(event.column_key.value))

    def on_data_table_cell_selected(self, event: DataTable.CellSelected) -> None:
        if event.data_table.has_class("data-grid"):
            self.open_edit_selected_cell()
