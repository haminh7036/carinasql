"""Table/View tab pane with Data, Columns, Indexes, Foreign Keys, and DDL sub-tabs."""

from __future__ import annotations

import asyncio
import math
from pathlib import Path
from typing import Any, Literal

from textual.app import ComposeResult
from textual.containers import Horizontal
from textual.widgets import Button, DataTable, Input, Static, TabbedContent, TabPane, TextArea

from carinasql.db import (
    ColumnInfo,
    DatabaseDriver,
    DatabaseError,
    ForeignKeyInfo,
    IndexInfo,
    PageResult,
)
from carinasql.sql_utils import build_delete_statement, format_cell
from carinasql.ui.helpers import detect_sql_language, export_rows_to_csv
from carinasql.ui.modals import ConfirmSqlModal, EditCellModal, ExportCsvModal


class TableTabPane(TabPane):
    """Independent workspace tab inspecting a single table or view."""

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
        page_size: int = 100,
    ) -> None:
        super().__init__(title, id=pane_id)
        self.pane_id = pane_id
        self.connection_id = connection_id
        self.driver = driver
        self.schema = schema
        self.table_name = table_name
        self.object_type = object_type

        self.page = 1
        self.page_size = page_size
        self.total_rows = 0
        self.where_clause = ""
        self.sort_col: str | None = None
        self.sort_dir: str = "ASC"

        self.columns: list[str] = []
        self.raw_rows: list[tuple[Any, ...]] = []
        self.columns_meta: list[ColumnInfo] = []
        self._meta_loaded = False

        # Scoped child widget IDs so multiple TableTabPanes coexist cleanly.
        self._subtabs_id = f"{pane_id}-subtabs"
        self._where_id = f"{pane_id}-where"
        self._apply_id = f"{pane_id}-apply"
        self._clear_id = f"{pane_id}-clear"
        self._error_id = f"{pane_id}-error"
        self._data_grid_id = f"{pane_id}-data-grid"
        self._prev_id = f"{pane_id}-prev"
        self._next_id = f"{pane_id}-next"
        self._refresh_id = f"{pane_id}-refresh"
        self._edit_id = f"{pane_id}-edit"
        self._delete_id = f"{pane_id}-delete"
        self._export_id = f"{pane_id}-export"
        self._page_info_id = f"{pane_id}-page-info"
        self._cols_grid_id = f"{pane_id}-cols-grid"
        self._idx_grid_id = f"{pane_id}-idx-grid"
        self._fk_grid_id = f"{pane_id}-fk-grid"
        self._ddl_id = f"{pane_id}-ddl"

    def compose(self) -> ComposeResult:
        sql_lang = detect_sql_language()
        with TabbedContent(id=self._subtabs_id, classes="table-subtabs"):
            with TabPane("Data", id=f"{self.pane_id}-tab-data"):
                with Horizontal(classes="filter-bar"):
                    yield Input(
                        placeholder="WHERE filter (e.g. status = 'paid' AND total > 100)",
                        id=self._where_id,
                        classes="filter-input",
                    )
                    yield Button("Apply", id=self._apply_id, classes="btn-primary")
                    yield Button("Clear", id=self._clear_id)
                yield Static("", id=self._error_id, classes="table-error")
                yield DataTable(
                    id=self._data_grid_id,
                    cursor_type="cell",
                    zebra_stripes=True,
                    classes="data-grid",
                )
                with Horizontal(classes="pager-bar"):
                    yield Button("Prev", id=self._prev_id)
                    yield Static("Loading...", id=self._page_info_id, classes="page-info")
                    yield Button("Next", id=self._next_id)
                    yield Button("Refresh", id=self._refresh_id)
                    yield Button("Edit Cell", id=self._edit_id)
                    yield Button("Delete Row", id=self._delete_id, classes="btn-danger")
                    yield Button("Export CSV", id=self._export_id)
            with TabPane("Columns", id=f"{self.pane_id}-tab-columns"):
                yield DataTable(
                    id=self._cols_grid_id,
                    cursor_type="row",
                    zebra_stripes=True,
                    classes="meta-grid",
                )
            with TabPane("Indexes", id=f"{self.pane_id}-tab-indexes"):
                yield DataTable(
                    id=self._idx_grid_id,
                    cursor_type="row",
                    zebra_stripes=True,
                    classes="meta-grid",
                )
            with TabPane("Foreign Keys", id=f"{self.pane_id}-tab-fks"):
                yield DataTable(
                    id=self._fk_grid_id,
                    cursor_type="row",
                    zebra_stripes=True,
                    classes="meta-grid",
                )
            with TabPane("DDL", id=f"{self.pane_id}-tab-ddl"):
                yield TextArea(
                    "",
                    id=self._ddl_id,
                    language=sql_lang,
                    read_only=True,
                    show_line_numbers=True,
                    classes="ddl-view",
                )

    async def on_mount(self) -> None:
        await self.reload_all()

    async def reload_all(self) -> None:
        """Load data page and table metadata concurrently without blocking UI."""
        await asyncio.gather(self.load_page(), self.load_metadata())

    async def load_page(self) -> None:
        error_box = self.query_one(f"#{self._error_id}", Static)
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
            )
        except DatabaseError as exc:
            error_box.update(f"Error: {exc}")
            error_box.add_class("visible")
            self.query_one(f"#{self._page_info_id}", Static).update("Query failed")
            return

        error_box.update("")
        error_box.remove_class("visible")

        self.columns = result.columns
        self.raw_rows = result.rows
        self.total_rows = result.total_rows
        self.page = result.page

        grid = self.query_one(f"#{self._data_grid_id}", DataTable)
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
        sort_suffix = f" | sort: {self.sort_col} {self.sort_dir}" if self.sort_col else ""
        self.query_one(f"#{self._page_info_id}", Static).update(
            f"Page {self.page}/{total_pages} ({self.total_rows} rows, {result.elapsed_ms:.1f} ms){sort_suffix}"
        )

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
        self._meta_loaded = True

        self._render_columns(cols)
        self._render_indexes(idxs)
        self._render_fks(fks)
        self.query_one(f"#{self._ddl_id}", TextArea).load_text(ddl)

    def _render_columns(self, cols: list[ColumnInfo]) -> None:
        grid = self.query_one(f"#{self._cols_grid_id}", DataTable)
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
        grid = self.query_one(f"#{self._idx_grid_id}", DataTable)
        grid.clear(columns=True)
        grid.add_columns("Index", "Unique", "Columns")
        for ix in idxs:
            grid.add_row(ix.name, "YES" if ix.unique else "NO", ", ".join(ix.columns))

    def _render_fks(self, fks: list[ForeignKeyInfo]) -> None:
        grid = self.query_one(f"#{self._fk_grid_id}", DataTable)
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
        grid = self.query_one(f"#{self._data_grid_id}", DataTable)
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
        grid = self.query_one(f"#{self._data_grid_id}", DataTable)
        row_idx = grid.cursor_row
        pk_vals = self._extract_pk_values(row_idx)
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

    def open_export_csv(self) -> None:
        if not self.columns:
            self.notify("No data loaded to export.", severity="warning")
            return
        default_path = Path.cwd() / f"{self.table_name}.csv"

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

    async def apply_filter(self, where_clause: str) -> None:
        self.where_clause = where_clause.strip()
        self.query_one(f"#{self._where_id}", Input).value = self.where_clause
        self.page = 1
        await self.load_page()

    async def on_input_submitted(self, event: Input.Submitted) -> None:
        if event.input.id == self._where_id:
            await self.apply_filter(event.value)

    async def on_button_pressed(self, event: Button.Pressed) -> None:
        bid = event.button.id
        if bid == self._apply_id:
            where_val = self.query_one(f"#{self._where_id}", Input).value
            await self.apply_filter(where_val)
        elif bid == self._clear_id:
            await self.apply_filter("")
        elif bid == self._prev_id:
            if self.page > 1:
                self.page -= 1
                await self.load_page()
        elif bid == self._next_id:
            total_pages = max(1, math.ceil(self.total_rows / self.page_size)) if self.total_rows else 1
            if self.page < total_pages:
                self.page += 1
                await self.load_page()
        elif bid == self._refresh_id:
            await self.reload_all()
        elif bid == self._edit_id:
            self.open_edit_selected_cell()
        elif bid == self._delete_id:
            self.open_delete_selected_row()
        elif bid == self._export_id:
            self.open_export_csv()

    async def on_data_table_header_selected(self, event: DataTable.HeaderSelected) -> None:
        if event.data_table.id != self._data_grid_id:
            return
        col_name = str(event.column_key.value)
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
        await self.load_page()

    def on_data_table_cell_selected(self, event: DataTable.CellSelected) -> None:
        if event.data_table.id == self._data_grid_id:
            self.open_edit_selected_cell()
