"""End-to-end Textual Pilot tests for CarinaSQL multi-tab workflows."""

from __future__ import annotations

from pathlib import Path

from textual.widgets import DataTable, Input, TabbedContent, TextArea, Tree

from carinasql.config import ConnectionProfile, ConnectionStore
from carinasql.db.demo import ensure_demo_db
from carinasql.ui.app import CarinaApp
from carinasql.ui.modals import EditCellModal
from carinasql.ui.tabs.query_tab import QueryTabPane
from carinasql.ui.tabs.table_tab import TableTabPane


def _make_app(tmp_path: Path) -> tuple[CarinaApp, Path]:
    db_path = ensure_demo_db(tmp_path / "demo.db")
    profile = ConnectionProfile(name="demo", dialect="sqlite", file_path=str(db_path))
    store = ConnectionStore(tmp_path / "connections.json")
    return CarinaApp(initial_profile=profile, store=store, persist_initial=False), db_path


async def test_multi_table_tabs_independent_state_and_subtabs(tmp_path: Path) -> None:
    app, _ = _make_app(tmp_path)
    async with app.run_test(size=(120, 40)) as pilot:
        await pilot.pause(0.2)

        # Sidebar populated with tables and views
        tree = app.query_one("#schema-tree", Tree)
        labels = [str(node.label) for node in tree.root.children]
        assert any("demo [sqlite]" in label for label in labels)

        conn_id = next(iter(app.drivers.keys()))
        await app.open_table_tab(conn_id, "main", "customers", "table")
        await app.open_table_tab(conn_id, "main", "orders", "table")
        await pilot.pause(0.3)

        workspace = app.query_one("#workspace-tabs", TabbedContent)
        table_panes = list(workspace.query(TableTabPane))
        assert len(table_panes) == 2
        customers_pane = next(p for p in table_panes if p.table_name == "customers")
        orders_pane = next(p for p in table_panes if p.table_name == "orders")

        # Apply independent WHERE filter to orders tab only
        await orders_pane.apply_filter("status = 'paid'")
        await pilot.pause(0.2)
        assert orders_pane.where_clause == "status = 'paid'"
        assert orders_pane.total_rows < 15
        assert customers_pane.where_clause == ""
        assert customers_pane.total_rows == 10

        # Switch to customers tab and check nested sub-tabs populated without affecting workspace tabs
        workspace.active = customers_pane.pane_id
        await pilot.pause(0.1)
        assert workspace.active == customers_pane.pane_id

        cols_grid = customers_pane.query_one(f"#{customers_pane._cols_grid_id}", DataTable)
        assert cols_grid.row_count == 5

        orders_idx_grid = orders_pane.query_one(f"#{orders_pane._idx_grid_id}", DataTable)
        assert orders_idx_grid.row_count >= 1

        orders_fk_grid = orders_pane.query_one(f"#{orders_pane._fk_grid_id}", DataTable)
        assert orders_fk_grid.row_count == 1

        ddl_view = orders_pane.query_one(f"#{orders_pane._ddl_id}", TextArea)
        assert "CREATE TABLE" in ddl_view.text


async def test_multi_query_tabs_and_close(tmp_path: Path) -> None:
    app, _ = _make_app(tmp_path)
    async with app.run_test(size=(120, 40)) as pilot:
        await pilot.pause(0.2)

        # One query tab auto-opens on initial connect; open a second via Ctrl+T
        await pilot.press("ctrl+t")
        await pilot.pause(0.2)

        workspace = app.query_one("#workspace-tabs", TabbedContent)
        query_panes = list(workspace.query(QueryTabPane))
        assert len(query_panes) == 2
        q1, q2 = query_panes[0], query_panes[1]

        # Run different SQL in each tab
        q1.query_one(f"#{q1._editor_id}", TextArea).load_text("SELECT COUNT(*) AS cnt FROM customers")
        q2.query_one(f"#{q2._editor_id}", TextArea).load_text("SELECT COUNT(*) AS cnt FROM orders")

        workspace.active = q1.pane_id
        await pilot.pause(0.1)
        await q1.execute_current_query()

        workspace.active = q2.pane_id
        await pilot.pause(0.1)
        await q2.execute_current_query()
        await pilot.pause(0.1)

        assert q1.raw_rows == [(10,)]
        assert q2.raw_rows == [(15,)]

        # Close active tab (q2) with Ctrl+W
        await pilot.press("ctrl+w")
        await pilot.pause(0.2)
        remaining = list(workspace.query(QueryTabPane))
        assert len(remaining) == 1
        assert remaining[0].pane_id == q1.pane_id


async def test_inline_cell_edit_persists_to_sqlite(tmp_path: Path) -> None:
    app, _ = _make_app(tmp_path)
    async with app.run_test(size=(120, 40)) as pilot:
        await pilot.pause(0.2)
        conn_id = next(iter(app.drivers.keys()))
        await app.open_table_tab(conn_id, "main", "customers", "table")
        await pilot.pause(0.3)

        workspace = app.query_one("#workspace-tabs", TabbedContent)
        pane = workspace.query_one(TableTabPane)
        grid = pane.query_one(f"#{pane._data_grid_id}", DataTable)
        # Move cursor to row 0, col 1 ('name' = 'An Nguyen')
        grid.move_cursor(row=0, column=1)
        await pilot.pause(0.1)

        pane.open_edit_selected_cell()
        await pilot.pause(0.2)
        assert isinstance(app.screen, EditCellModal)

        edit_input = app.screen.query_one("#edit-cell-input", Input)
        edit_input.value = "An Updated"
        await pilot.click("#btn-edit-apply")
        await pilot.pause(0.3)

        check = app.drivers[conn_id].execute_query("SELECT name FROM customers WHERE id = 1")
        assert check.rows == [("An Updated",)]
