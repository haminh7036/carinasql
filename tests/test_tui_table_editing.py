"""Textual Pilot tests for table tab editing, staging, filtering, and FK navigation."""

from __future__ import annotations

from pathlib import Path

from textual.widgets import Button, DataTable, Input, OptionList, TabbedContent, TextArea
from tui_helpers import make_demo_app, open_table_and_wait, wait_modal, wait_until

from carinasql.ui.modals import CellDetailModal, ConfirmSqlModal, EditCellModal, InsertRowModal
from carinasql.ui.tabs.table_tab import TableTabPane


async def test_inline_cell_edit_persists_to_sqlite(tmp_path: Path) -> None:
    app, _ = make_demo_app(tmp_path)
    async with app.run_test(size=(120, 40)) as pilot:
        await wait_until(pilot, lambda: bool(app.drivers))
        conn_id = next(iter(app.drivers.keys()))
        pane = await open_table_and_wait(app, pilot, conn_id, "main", "customers", "table")

        grid = pane.query_one(".data-grid", DataTable)
        grid.move_cursor(row=0, column=1)
        await pilot.pause(0.05)

        pane.open_edit_selected_cell()
        await wait_modal(app, pilot, EditCellModal)
        assert str(app.screen.query_one("#btn-edit-apply", Button).label) == "Stage"

        edit_input = app.screen.query_one("#edit-cell-input", Input)
        edit_input.value = "An Updated"
        await pilot.click("#btn-edit-apply")
        await wait_until(pilot, lambda: pane.has_staged_changes())

        # Edit is staged in memory; database stays unchanged until Save is confirmed
        assert not pane.query_one(".staged-bar").has_class("hidden")
        check_before = app.drivers[conn_id].execute_query("SELECT name FROM customers WHERE id = 1")
        assert check_before.rows == [("An Nguyen",)]

        await pilot.press("ctrl+s")
        await wait_modal(app, pilot, ConfirmSqlModal)
        preview = str(app.screen.query_one(".modal-preview").render())
        assert 'UPDATE "main"."customers"' in preview
        assert "An Updated" in preview
        await pilot.click("#btn-confirm-ok")
        await wait_until(pilot, lambda: not pane.has_staged_changes())

        assert pane.query_one(".staged-bar").has_class("hidden")
        check = app.drivers[conn_id].execute_query("SELECT name FROM customers WHERE id = 1")
        assert check.rows == [("An Updated",)]


async def test_insert_view_copy_and_page_size(tmp_path: Path) -> None:
    app, _ = make_demo_app(tmp_path)
    async with app.run_test(size=(120, 40)) as pilot:
        await wait_until(pilot, lambda: bool(app.drivers))
        conn_id = next(iter(app.drivers.keys()))
        table_pane = await open_table_and_wait(app, pilot, conn_id, "main", "customers", "table")
        assert table_pane.page_size == 100

        # Cycle page size with 'p'
        await pilot.press("p")
        await wait_until(pilot, lambda: table_pane.page_size == 250)

        # View cell with 'v'
        await pilot.press("v")
        await wait_modal(app, pilot, CellDetailModal)
        await pilot.press("escape")
        await wait_until(pilot, lambda: not isinstance(app.screen, CellDetailModal))

        # View JSON cell directly (must not raise LanguageDoesNotExist)
        app.push_screen(CellDetailModal("payload", '{"a": 1, "b": [2, 3]}'))
        await wait_modal(app, pilot, CellDetailModal)
        assert '"a": 1' in app.screen.query_one("#cell-detail-text", TextArea).text
        await pilot.press("escape")
        await wait_until(pilot, lambda: not isinstance(app.screen, CellDetailModal))

        # Copy cell with 'y'
        await pilot.press("y")
        await wait_until(pilot, lambda: app.clipboard == "1")

        # Insert row with 'i'
        await pilot.press("i")
        await wait_modal(app, pilot, InsertRowModal)
        # Skip col 0 (id PK), fill name, email, country, created_at
        app.screen.query_one("#ins-col-1", Input).value = "New Customer"
        app.screen.query_one("#ins-col-2", Input).value = "new.customer@example.com"
        app.screen.query_one("#ins-col-3", Input).value = "JP"
        app.screen.query_one("#ins-col-4", Input).value = "2026-07-01"
        await pilot.pause(0.1)
        await pilot.click("#btn-ins-ok")
        await wait_until(pilot, lambda: table_pane.total_rows == 11)


async def test_table_filter_autocomplete(tmp_path: Path) -> None:
    app, _ = make_demo_app(tmp_path)
    async with app.run_test(size=(120, 40)) as pilot:
        await wait_until(pilot, lambda: bool(app.drivers))
        conn_id = next(iter(app.drivers.keys()))
        table_pane = await open_table_and_wait(app, pilot, conn_id, "main", "customers", "table")

        inp = table_pane.query_one(".filter-input", Input)
        popup = table_pane.query_one(".filter-autocomplete", OptionList)

        await pilot.press("slash")
        assert app.focused is inp

        # Tab opens popup with columns; Tab/Shift+Tab cycle; Enter accepts without submitting
        await pilot.press("tab")
        await wait_until(pilot, lambda: popup.display is True)
        assert popup.highlighted == 0
        await pilot.press("tab")
        await wait_until(pilot, lambda: popup.highlighted == 1)
        await pilot.press("shift+tab")
        await wait_until(pilot, lambda: popup.highlighted == 0)

        await pilot.press("enter")
        await wait_until(pilot, lambda: popup.display is False)
        assert app.focused is inp
        assert inp.value == "country"
        assert table_pane.where_clause == ""

        # Typing inside quotes suppresses popup; Enter applies filter and returns to grid
        await pilot.press(*list(" = 'VN'"))
        await pilot.pause(0.05)
        assert popup.display is False
        await pilot.press("enter")
        await wait_until(pilot, lambda: table_pane.where_clause == "country = 'VN'")
        await wait_until(pilot, lambda: table_pane.total_rows == 5)
        assert app.focused is table_pane.query_one(".data-grid", DataTable)


async def test_staged_batch_edits_deletes_revert_and_rollback(tmp_path: Path) -> None:
    app, _ = make_demo_app(tmp_path)
    async with app.run_test(size=(120, 40)) as pilot:
        await wait_until(pilot, lambda: bool(app.drivers))
        conn_id = next(iter(app.drivers.keys()))
        # Insert an unreferenced customer row so DELETE is not blocked by FK RESTRICT
        app.drivers[conn_id].insert_row(
            "main",
            "customers",
            {
                "name": "Temp Row",
                "email": "temp.row@example.com",
                "country": "VN",
                "created_at": "2026-07-10",
            },
        )
        pane = await open_table_and_wait(app, pilot, conn_id, "main", "customers", "table")

        grid = pane.query_one(".data-grid", DataTable)
        staged_bar = pane.query_one(".staged-bar")
        assert staged_bar.has_class("hidden")

        # Stage 2 column edits on row 0 + 1 row delete on row 10, then revert with 'u'
        grid.move_cursor(row=0, column=1)
        pane.open_edit_selected_cell()
        await wait_modal(app, pilot, EditCellModal)
        app.screen.query_one("#edit-cell-input", Input).value = "An Batch"
        await pilot.click("#btn-edit-apply")
        await wait_until(pilot, lambda: not isinstance(app.screen, EditCellModal))

        grid.move_cursor(row=0, column=3)
        pane.open_edit_selected_cell()
        await wait_modal(app, pilot, EditCellModal)
        app.screen.query_one("#edit-cell-input", Input).value = "SG"
        await pilot.click("#btn-edit-apply")
        await wait_until(pilot, lambda: not isinstance(app.screen, EditCellModal))

        grid.move_cursor(row=10, column=0)
        await pilot.press("d")
        await wait_until(pilot, lambda: not staged_bar.has_class("hidden"))
        assert "2 cell edit(s), 1 row delete(s)" in str(pane.query_one(".staged-info").render())
        assert str(grid.get_cell_at((0, 1))).startswith("* ")
        assert str(grid.get_cell_at((10, 0))).startswith("- ")

        await pilot.press("u")
        await wait_until(pilot, lambda: not pane.has_staged_changes())
        assert staged_bar.has_class("hidden")
        assert str(grid.get_cell_at((0, 1))) == "An Nguyen"
        assert str(grid.get_cell_at((10, 0))) == "11"

        # Re-stage 2 edits on row 0 + delete on row 10, verify combined preview and commit
        grid.move_cursor(row=0, column=1)
        pane.open_edit_selected_cell()
        await wait_modal(app, pilot, EditCellModal)
        app.screen.query_one("#edit-cell-input", Input).value = "An Batch"
        await pilot.click("#btn-edit-apply")
        await wait_until(pilot, lambda: not isinstance(app.screen, EditCellModal))

        grid.move_cursor(row=0, column=3)
        pane.open_edit_selected_cell()
        await wait_modal(app, pilot, EditCellModal)
        app.screen.query_one("#edit-cell-input", Input).value = "SG"
        await pilot.click("#btn-edit-apply")
        await wait_until(pilot, lambda: not isinstance(app.screen, EditCellModal))

        grid.move_cursor(row=10, column=0)
        await pilot.press("d")
        await wait_until(pilot, lambda: "1 row delete(s)" in str(pane.query_one(".staged-info").render()))

        await pilot.press("ctrl+s")
        await wait_modal(app, pilot, ConfirmSqlModal)
        preview = str(app.screen.query_one(".modal-preview").render())
        assert preview.count("UPDATE ") == 1
        assert '"name" = \'An Batch\', "country" = \'SG\'' in preview
        assert 'DELETE FROM "main"."customers" WHERE "id" = 11;' in preview
        await pilot.click("#btn-confirm-ok")
        await wait_until(pilot, lambda: not pane.has_staged_changes() and pane.total_rows == 10)

        assert app.drivers[conn_id].execute_query(
            "SELECT name, country FROM customers WHERE id = 1"
        ).rows == [("An Batch", "SG")]

        # Failing batch (UNIQUE email collision on row 1) rolls back row 0 and retains staged state
        grid.move_cursor(row=0, column=1)
        pane.open_edit_selected_cell()
        await wait_modal(app, pilot, EditCellModal)
        app.screen.query_one("#edit-cell-input", Input).value = "ShouldRollback"
        await pilot.click("#btn-edit-apply")
        await wait_until(pilot, lambda: not isinstance(app.screen, EditCellModal))

        grid.move_cursor(row=1, column=2)
        pane.open_edit_selected_cell()
        await wait_modal(app, pilot, EditCellModal)
        app.screen.query_one("#edit-cell-input", Input).value = "an.nguyen@example.com"
        await pilot.click("#btn-edit-apply")
        await wait_until(pilot, lambda: not isinstance(app.screen, EditCellModal))

        await pilot.press("ctrl+s")
        await wait_modal(app, pilot, ConfirmSqlModal)
        await pilot.click("#btn-confirm-ok")
        await wait_until(pilot, lambda: not isinstance(app.screen, ConfirmSqlModal))

        assert pane.has_staged_changes() is True
        assert app.drivers[conn_id].execute_query(
            "SELECT name FROM customers WHERE id = 1"
        ).rows == [("An Batch",)]

        # Closing tab with staged changes asks confirmation
        await pilot.press("ctrl+w")
        await wait_modal(app, pilot, ConfirmSqlModal)
        await pilot.click("#btn-confirm-cancel")
        await wait_until(pilot, lambda: not isinstance(app.screen, ConfirmSqlModal))
        assert len(list(app.query(TableTabPane))) == 1


async def test_duplicate_row_prefills_non_pk_and_inserts(tmp_path: Path) -> None:
    app, _ = make_demo_app(tmp_path)
    async with app.run_test(size=(120, 40)) as pilot:
        await wait_until(pilot, lambda: bool(app.drivers))
        conn_id = next(iter(app.drivers.keys()))
        pane = await open_table_and_wait(app, pilot, conn_id, "main", "orders", "table")

        grid = pane.query_one(".data-grid", DataTable)
        grid.move_cursor(row=0, column=0)
        await pilot.pause(0.05)

        await pilot.press("ctrl+d")
        await wait_modal(app, pilot, InsertRowModal)
        # col 0 is PK id (left blank); cols 1..5 are pre-filled
        assert app.screen.query_one("#ins-col-0", Input).value == ""
        assert app.screen.query_one("#ins-col-1", Input).value == "1"
        assert app.screen.query_one("#ins-col-2", Input).value == "paid"
        assert app.screen.query_one("#ins-col-3", Input).value == "168.0"
        assert app.screen.query_one("#ins-col-4", Input).value == "Leave at front desk"
        assert app.screen.query_one("#ins-col-5", Input).value == "2026-04-10"

        await pilot.click("#btn-ins-ok")
        await wait_until(pilot, lambda: pane.total_rows == 16)


async def test_fk_navigation_opens_and_reuses_filtered_target_table(tmp_path: Path) -> None:
    app, _ = make_demo_app(tmp_path)
    async with app.run_test(size=(120, 40)) as pilot:
        await wait_until(pilot, lambda: bool(app.drivers))
        conn_id = next(iter(app.drivers.keys()))
        orders_pane = await open_table_and_wait(app, pilot, conn_id, "main", "orders", "table")

        workspace = app.query_one("#workspace-tabs", TabbedContent)
        orders_grid = orders_pane.query_one(".data-grid", DataTable)

        # Follow orders.customer_id = 1 -> opens customers filtered to "id" = 1
        orders_grid.move_cursor(row=0, column=1)
        await pilot.pause(0.05)
        await pilot.press("g")
        await wait_until(
            pilot,
            lambda: len(list(workspace.query(TableTabPane))) == 2,
        )

        tbl_panes = {p.table_name: p for p in workspace.query(TableTabPane)}
        assert set(tbl_panes.keys()) == {"orders", "customers"}
        customers_pane = tbl_panes["customers"]
        await wait_until(
            pilot,
            lambda: workspace.active == customers_pane.pane_id
            and customers_pane.where_clause == '"id" = 1'
            and customers_pane.total_rows == 1,
        )

        # Switch back to orders, follow customer_id = 2 -> reuses existing customers tab
        workspace.active = orders_pane.pane_id
        await pilot.pause(0.05)
        orders_grid.focus()
        orders_grid.move_cursor(row=1, column=1)
        await pilot.pause(0.05)
        await pilot.press("g")
        await wait_until(
            pilot,
            lambda: workspace.active == customers_pane.pane_id
            and customers_pane.where_clause == '"id" = 2'
            and customers_pane.total_rows == 1,
        )
        assert len(list(workspace.query(TableTabPane))) == 2

        # Pressing 'g' on non-FK column keeps active tab on orders without crashing
        workspace.active = orders_pane.pane_id
        await pilot.pause(0.05)
        orders_grid.focus()
        orders_grid.move_cursor(row=0, column=2)
        await pilot.pause(0.05)
        await pilot.press("g")
        await pilot.pause(0.1)
        assert workspace.active == orders_pane.pane_id


async def test_table_markup_safety_discard_refresh_binary_block_and_non_nullable_null(
    tmp_path: Path,
) -> None:
    app, _ = make_demo_app(tmp_path)
    async with app.run_test(size=(120, 40)) as pilot:
        await wait_until(pilot, lambda: bool(app.drivers))
        conn_id = next(iter(app.drivers.keys()))
        drv = app.drivers[conn_id]
        drv.execute_ddl(
            'CREATE TABLE "main"."[tag]tbl" ('
            '"id" INTEGER PRIMARY KEY, '
            '"[col]" TEXT NOT NULL, '
            '"blob_c" BLOB'
            ")"
        )
        drv.execute_ddl(
            'INSERT INTO "main"."[tag]tbl" ("id", "[col]", "blob_c") VALUES (1, \'[/]\', X\'dead\')'
        )
        await app.refresh_sidebar()

        pane = await open_table_and_wait(app, pilot, conn_id, "main", "[tag]tbl", "table")
        grid = pane.query_one(".data-grid", DataTable)
        assert app.focused is grid
        assert str(grid.get_cell_at((0, 1))) == "[/]"

        # Inline edit on binary BLOB cell is blocked
        grid.move_cursor(row=0, column=2)
        await pilot.pause(0.05)
        pane.open_edit_selected_cell()
        await pilot.pause(0.1)
        assert not isinstance(app.screen, EditCellModal)

        # EditCellModal with nullable=False and current_value=None leaves input enabled
        app.push_screen(
            EditCellModal(
                dialect="sqlite",
                schema="main",
                table="[tag]tbl",
                column="[col]",
                data_type="TEXT",
                nullable=False,
                current_value=None,
                pk_values={"id": 1},
            )
        )
        await wait_modal(app, pilot, EditCellModal)
        assert app.screen.query_one("#edit-cell-input", Input).disabled is False
        app.pop_screen()

        # Stage edit + delete, then discard via _guard_staged and confirm prefixes clear
        grid.move_cursor(row=0, column=1)
        await pilot.pause(0.05)
        pane.open_edit_selected_cell()
        await wait_modal(app, pilot, EditCellModal)
        app.screen.query_one("#edit-cell-input", Input).value = "Edited"
        await pilot.click("#btn-edit-apply")
        await wait_until(pilot, lambda: not isinstance(app.screen, EditCellModal))
        assert app.focused is grid
        assert str(grid.get_cell_at((0, 1))).startswith("* ")

        grid.move_cursor(row=0, column=0)
        await pilot.press("d")
        await wait_until(pilot, lambda: str(grid.get_cell_at((0, 0))).startswith("- "))

        async def _noop() -> None:
            return None

        pane._guard_staged(_noop)
        await wait_modal(app, pilot, ConfirmSqlModal)
        await pilot.click("#btn-confirm-ok")
        await wait_until(pilot, lambda: not pane.has_staged_changes())
        assert str(grid.get_cell_at((0, 0))) == "1"
        assert str(grid.get_cell_at((0, 1))) == "[/]"
