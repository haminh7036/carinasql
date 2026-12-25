"""End-to-end Textual Pilot tests for CarinaSQL multi-tab workflows."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import patch

from textual.widgets import Checkbox, DataTable, Input, OptionList, TabbedContent, TextArea, Tree

from carinasql.config import ConnectionProfile, ConnectionStore, SecretStore
from carinasql.db.demo import ensure_demo_db
from carinasql.ui.app import CarinaApp
from carinasql.ui.modals import (
    CellDetailModal,
    ConfirmSqlModal,
    ConnectionModal,
    EditCellModal,
    FilePathModal,
    InsertRowModal,
    PasswordPromptModal,
    QueryHistoryModal,
    QuickJumpModal,
)
from carinasql.ui.tabs.query_tab import QueryTabPane
from carinasql.ui.tabs.table_tab import TableTabPane


class FakeSecretStore(SecretStore):
    def __init__(self) -> None:
        self.data: dict[str, str] = {}

    def get_password(self, profile_id: str) -> str | None:
        return self.data.get(profile_id)

    def set_password(self, profile_id: str, password: str) -> bool:
        self.data[profile_id] = password
        return True

    def delete_password(self, profile_id: str) -> None:
        self.data.pop(profile_id, None)


def _make_app(tmp_path: Path) -> tuple[CarinaApp, Path]:
    db_path = ensure_demo_db(tmp_path / "demo.db")
    profile = ConnectionProfile(name="demo", dialect="sqlite", file_path=str(db_path))
    store = ConnectionStore(tmp_path / "connections.json", secrets=FakeSecretStore())
    return CarinaApp(initial_profile=profile, store=store, persist_initial=False), db_path


async def test_multi_table_tabs_independent_state_and_subtabs(tmp_path: Path) -> None:
    app, _ = _make_app(tmp_path)
    async with app.run_test(size=(120, 40)) as pilot:
        await pilot.pause(0.2)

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

        await orders_pane.apply_filter("status = 'paid'")
        await pilot.pause(0.2)
        assert orders_pane.where_clause == "status = 'paid'"
        assert orders_pane.total_rows < 15
        assert customers_pane.where_clause == ""
        assert customers_pane.total_rows == 10

        workspace.active = customers_pane.pane_id
        await pilot.pause(0.1)
        assert workspace.active == customers_pane.pane_id

        cols_grid = customers_pane.query_one(".cols-grid", DataTable)
        assert cols_grid.row_count == 5

        orders_idx_grid = orders_pane.query_one(".idx-grid", DataTable)
        assert orders_idx_grid.row_count >= 1

        orders_fk_grid = orders_pane.query_one(".fk-grid", DataTable)
        assert orders_fk_grid.row_count == 1

        ddl_view = orders_pane.query_one(".ddl-view", TextArea)
        assert "CREATE TABLE" in ddl_view.text


async def test_multi_query_tabs_and_close(tmp_path: Path) -> None:
    app, _ = _make_app(tmp_path)
    async with app.run_test(size=(120, 40)) as pilot:
        await pilot.pause(0.2)

        await pilot.press("ctrl+t")
        await pilot.pause(0.2)

        workspace = app.query_one("#workspace-tabs", TabbedContent)
        query_panes = list(workspace.query(QueryTabPane))
        assert len(query_panes) == 2
        q1, q2 = query_panes[0], query_panes[1]

        # Auto-focus lands in the newly opened SQL editor, and Ctrl+W still closes it
        assert app.focused is q2.query_one(".query-editor", TextArea)

        q1.query_one(".query-editor", TextArea).load_text("SELECT COUNT(*) AS cnt FROM customers")
        q2.query_one(".query-editor", TextArea).load_text("SELECT COUNT(*) AS cnt FROM orders")

        workspace.active = q1.pane_id
        await pilot.pause(0.1)
        await q1.execute_current_query()

        workspace.active = q2.pane_id
        await pilot.pause(0.1)
        await q2.execute_current_query()
        await pilot.pause(0.1)

        assert q1.raw_rows == [(10,)]
        assert q2.raw_rows == [(15,)]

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
        grid = pane.query_one(".data-grid", DataTable)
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


async def test_keyboard_navigation_and_table_shortcuts(tmp_path: Path) -> None:
    app, _ = _make_app(tmp_path)
    async with app.run_test(size=(120, 40)) as pilot:
        await pilot.pause(0.2)
        conn_id = next(iter(app.drivers.keys()))

        # F6 cycles out of the SQL editor into result grid then sidebar
        query_pane = app.query_one(QueryTabPane)
        assert app.focused is query_pane.query_one(".query-editor", TextArea)
        await pilot.press("f6")
        assert app.focused is query_pane.query_one(".query-grid", DataTable)
        await pilot.press("f6")
        assert app.focused is app.query_one("#schema-tree", Tree)

        # Opening a table tab focuses its data grid
        await app.open_table_tab(conn_id, "main", "orders", "table")
        await pilot.pause(0.3)
        table_pane = app.query_one(TableTabPane)
        assert app.focused is table_pane.query_one(".data-grid", DataTable)

        # '/' focuses filter input; typing s/d/1 must not trigger table shortcuts
        await pilot.press("slash")
        assert app.focused is table_pane.query_one(".filter-input", Input)
        await pilot.press(*list("status = 'paid' AND id > 1"))
        await pilot.pause(0.1)
        assert table_pane.query_one(".filter-input", Input).value == "status = 'paid' AND id > 1"
        assert table_pane.sort_col is None

        # Escape returns focus to the grid; 's' sorts current column
        await pilot.press("escape")
        assert app.focused is table_pane.query_one(".data-grid", DataTable)

        # Apply valid filter via Enter returns focus to grid; 'c' clears it
        await pilot.press("slash")
        table_pane.query_one(".filter-input", Input).value = "status = 'paid'"
        await pilot.press("enter")
        await pilot.pause(0.2)
        assert table_pane.where_clause == "status = 'paid'"
        assert table_pane.total_rows == 7
        assert app.focused is table_pane.query_one(".data-grid", DataTable)

        await pilot.press("c")
        await pilot.pause(0.2)
        assert table_pane.where_clause == ""
        assert table_pane.total_rows == 15

        # Invalid filter keeps focus in filter input; Ctrl+L clears and returns to grid
        await pilot.press("slash")
        table_pane.query_one(".filter-input", Input).value = "status ==="
        await pilot.press("enter")
        await pilot.pause(0.2)
        assert app.focused is table_pane.query_one(".filter-input", Input)
        assert table_pane.query_one(".table-error").has_class("visible")

        await pilot.press("ctrl+l")
        await pilot.pause(0.2)
        assert table_pane.where_clause == ""
        assert table_pane.total_rows == 15
        assert app.focused is table_pane.query_one(".data-grid", DataTable)

        await pilot.press("s")
        await pilot.pause(0.2)
        assert table_pane.sort_col == table_pane.columns[0]
        assert table_pane.sort_dir == "ASC"

        # '2' switches to Columns sub-tab and focuses it; '1' switches back
        await pilot.press("2")
        await pilot.pause(0.2)
        subtabs = table_pane.query_one(".table-subtabs", TabbedContent)
        assert subtabs.active == f"{table_pane.pane_id}-tab-columns"
        assert app.focused is table_pane.query_one(".cols-grid", DataTable)

        await pilot.press("1")
        await pilot.pause(0.2)
        assert subtabs.active == f"{table_pane.pane_id}-tab-data"


async def test_offline_saved_connection_prompts_password_and_uses_keyring(tmp_path: Path) -> None:
    cfg_path = tmp_path / "connections.json"
    secrets = FakeSecretStore()
    store = ConnectionStore(cfg_path, secrets=secrets)
    pg_profile = ConnectionProfile(
        id="pg1",
        name="prod-pg",
        dialect="postgresql",
        host="db.local",
        port=5432,
        database="app",
        username="alice",
        save_password=False,
    )
    store.upsert(pg_profile)

    app = CarinaApp(store=store)
    captured: dict[str, str] = {}

    async def _fake_connect(profile: ConnectionProfile, *, persist: bool = True, refresh: bool = True) -> bool:
        captured["password"] = profile.password
        captured["persist"] = str(persist)
        if persist:
            store.upsert(profile)
            store.save_secret(profile)
        return True

    async with app.run_test(size=(120, 40)) as pilot:
        await pilot.pause(0.2)
        tree = app.query_one("#schema-tree", Tree)
        labels = [str(node.label) for node in tree.root.children]
        assert any("prod-pg [pg] (offline)" in label for label in labels)

        with patch.object(app, "connect_profile", side_effect=_fake_connect):
            await app.connect_saved_profile("pg1")
            await pilot.pause(0.2)
            assert isinstance(app.screen, PasswordPromptModal)

            app.screen.query_one("#prompt-password", Input).value = "s3cr3t"
            app.screen.query_one("#prompt-save-password", Checkbox).value = True
            await pilot.click("#btn-pw-ok")
            await pilot.pause(0.2)

    assert captured["password"] == "s3cr3t"
    assert secrets.data.get("pg1") == "s3cr3t"
    assert "s3cr3t" not in cfg_path.read_text(encoding="utf-8")


async def test_workspace_restore_and_persisted_query_history(tmp_path: Path) -> None:
    db_path = ensure_demo_db(tmp_path / "demo.db")
    cfg_path = tmp_path / "connections.json"
    secrets = FakeSecretStore()
    store = ConnectionStore(cfg_path, secrets=secrets)
    profile = ConnectionProfile(id="demo1", name="demo", dialect="sqlite", file_path=str(db_path))
    store.upsert(profile)

    # Run 1: open table tab with filter/sort and query tab with executed SQL
    app1 = CarinaApp(store=store)
    async with app1.run_test(size=(120, 40)) as pilot:
        await pilot.pause(0.3)
        await app1.open_table_tab("demo1", "main", "orders", "table")
        await pilot.pause(0.2)
        t_pane = app1.query_one(TableTabPane)
        await t_pane.apply_filter("status = 'paid'")
        await t_pane._toggle_sort("total")
        await pilot.pause(0.2)

        await app1.open_query_tab("demo1", initial_sql="SELECT COUNT(*) FROM customers")
        await pilot.pause(0.2)
        q_pane = app1.query_one(QueryTabPane)
        await q_pane.execute_current_query()
        await pilot.pause(0.2)

    # Run 2: relaunch without target; state and history must be restored
    app2 = CarinaApp(store=store)
    async with app2.run_test(size=(120, 40)) as pilot:
        await pilot.pause(0.4)
        workspace = app2.query_one("#workspace-tabs", TabbedContent)
        restored_table = workspace.query_one(TableTabPane)
        restored_query = workspace.query_one(QueryTabPane)

        assert restored_table.table_name == "orders"
        assert restored_table.where_clause == "status = 'paid'"
        assert restored_table.sort_col == "total"
        assert restored_table.sort_dir == "ASC"
        assert restored_query.current_sql() == "SELECT COUNT(*) FROM customers"
        assert workspace.active == restored_query.pane_id

        # Alt+H opens QueryHistoryModal with persisted entry
        await pilot.press("alt+h")
        await pilot.pause(0.2)
        assert isinstance(app2.screen, QueryHistoryModal)
        await pilot.press("escape")
        await pilot.pause(0.1)

        # Alt+Up recalls history directly in the editor
        restored_query.query_one(".query-editor", TextArea).load_text("")
        await pilot.press("alt+up")
        await pilot.pause(0.1)
        assert restored_query.current_sql() == "SELECT COUNT(*) FROM customers"


async def test_sql_autocomplete_popup_and_acceptance(tmp_path: Path) -> None:
    app, _ = _make_app(tmp_path)
    async with app.run_test(size=(120, 40)) as pilot:
        await pilot.pause(0.3)
        q_pane = app.query_one(QueryTabPane)
        editor = q_pane.query_one(".query-editor", TextArea)
        popup = q_pane.query_one(".sql-autocomplete", OptionList)

        # Tab on an empty line indents and keeps focus inside editor
        await pilot.press("tab")
        await pilot.pause(0.1)
        assert app.focused is editor
        assert editor.text.startswith(" ")
        editor.load_text("")

        # Tab after 'SELECT * FROM ' opens popup; Tab/Shift+Tab cycle; Enter accepts
        editor.load_text("SELECT * FROM ")
        editor.move_cursor((0, len("SELECT * FROM ")))
        await pilot.press("tab")
        await pilot.pause(0.1)
        assert popup.display is True
        assert app.focused is editor
        assert popup.highlighted == 0

        await pilot.press("tab")
        await pilot.pause(0.1)
        assert popup.display is True
        assert app.focused is editor
        assert popup.highlighted == 1

        await pilot.press("shift+tab")
        await pilot.pause(0.1)
        assert popup.display is True
        assert popup.highlighted == 0

        await pilot.press("enter")
        await pilot.pause(0.1)
        assert popup.display is False
        assert editor.text == "SELECT * FROM customers"

        # Typing prefix opens popup; Enter accepts selected item
        editor.load_text("")
        await pilot.press(*list("SELECT * FROM cu"))
        await pilot.pause(0.1)
        assert popup.display is True
        await pilot.press("enter")
        await pilot.pause(0.1)
        assert editor.text == "SELECT * FROM customers"
        assert popup.display is False

        # Test alias dot completion with Tab cycling + Enter accept + Escape dismiss
        editor.load_text("SELECT o. FROM orders o")
        editor.move_cursor((0, len("SELECT o.")))
        await pilot.pause(0.1)
        await pilot.press("ctrl+space")
        await pilot.pause(0.1)
        assert popup.display is True
        await pilot.press("tab")
        await pilot.press("enter")
        await pilot.pause(0.1)
        assert popup.display is False
        assert editor.text.startswith("SELECT o.id FROM orders o")

        await pilot.press("ctrl+space")
        await pilot.pause(0.1)
        assert popup.display is True
        await pilot.press("escape")
        await pilot.pause(0.1)
        assert popup.display is False


async def test_insert_view_copy_and_page_size(tmp_path: Path) -> None:
    app, _ = _make_app(tmp_path)
    async with app.run_test(size=(120, 40)) as pilot:
        await pilot.pause(0.3)
        conn_id = next(iter(app.drivers.keys()))
        await app.open_table_tab(conn_id, "main", "customers", "table")
        await pilot.pause(0.3)

        table_pane = app.query_one(TableTabPane)
        assert table_pane.page_size == 100

        # Cycle page size with 'p'
        await pilot.press("p")
        await pilot.pause(0.2)
        assert table_pane.page_size == 250

        # View cell with 'v'
        await pilot.press("v")
        await pilot.pause(0.2)
        assert isinstance(app.screen, CellDetailModal)
        await pilot.press("escape")
        await pilot.pause(0.1)

        # View JSON cell directly (must not raise LanguageDoesNotExist)
        app.push_screen(CellDetailModal("payload", '{"a": 1, "b": [2, 3]}'))
        await pilot.pause(0.2)
        assert isinstance(app.screen, CellDetailModal)
        assert '"a": 1' in app.screen.query_one("#cell-detail-text", TextArea).text
        await pilot.press("escape")
        await pilot.pause(0.1)

        # Copy cell with 'y'
        await pilot.press("y")
        await pilot.pause(0.1)
        assert app.clipboard == "1"

        # Insert row with 'i'
        await pilot.press("i")
        await pilot.pause(0.2)
        assert isinstance(app.screen, InsertRowModal)
        # Skip col 0 (id PK), fill name, email, country, created_at
        app.screen.query_one("#ins-col-1", Input).value = "New Customer"
        app.screen.query_one("#ins-col-2", Input).value = "new.customer@example.com"
        app.screen.query_one("#ins-col-3", Input).value = "JP"
        app.screen.query_one("#ins-col-4", Input).value = "2026-07-01"
        await pilot.pause(0.1)
        await pilot.click("#btn-ins-ok")
        await pilot.pause(0.3)
        assert table_pane.total_rows == 11


async def test_query_statement_at_cursor_and_sql_file_io(tmp_path: Path) -> None:
    app, _ = _make_app(tmp_path)
    script_path = tmp_path / "sample.sql"
    async with app.run_test(size=(120, 40)) as pilot:
        await pilot.pause(0.3)
        q_pane = app.query_one(QueryTabPane)
        editor = q_pane.query_one(".query-editor", TextArea)

        script = "SELECT COUNT(*) AS cnt FROM customers;\nSELECT COUNT(*) AS cnt FROM orders;"
        editor.load_text(script)
        editor.move_cursor((1, 5))
        await pilot.press("f9")
        await pilot.pause(0.2)
        assert q_pane.raw_rows == [(15,)]

        # Save SQL file via Ctrl+S
        await pilot.press("ctrl+s")
        await pilot.pause(0.2)
        assert isinstance(app.screen, FilePathModal)
        app.screen.query_one("#file-path-input", Input).value = str(script_path)
        await pilot.click("#btn-file-ok")
        await pilot.pause(0.2)
        assert script_path.read_text(encoding="utf-8") == script

        # Clear and reload SQL file via Ctrl+O
        editor.load_text("")
        await pilot.press("ctrl+o")
        await pilot.pause(0.2)
        assert isinstance(app.screen, FilePathModal)
        app.screen.query_one("#file-path-input", Input).value = str(script_path)
        await pilot.click("#btn-file-ok")
        await pilot.pause(0.2)
        assert editor.text == script


async def test_quick_jump_disconnect_and_delete_connection(tmp_path: Path) -> None:
    db_path = ensure_demo_db(tmp_path / "demo.db")
    cfg_path = tmp_path / "connections.json"
    secrets = FakeSecretStore()
    store = ConnectionStore(cfg_path, secrets=secrets)
    demo = ConnectionProfile(id="demo1", name="demo", dialect="sqlite", file_path=str(db_path))
    store.upsert(demo)
    secrets.set_password("pg1", "secret")
    pg = ConnectionProfile(
        id="pg1",
        name="prod-pg",
        dialect="postgresql",
        host="db.local",
        database="app",
        username="alice",
        save_password=True,
    )
    store.upsert(pg)

    app = CarinaApp(store=store)
    async with app.run_test(size=(120, 40)) as pilot:
        await pilot.pause(0.3)

        # Quick jump via Ctrl+K opens orders table
        await pilot.press("ctrl+k")
        await pilot.pause(0.2)
        assert isinstance(app.screen, QuickJumpModal)
        app.screen.query_one("#jump-filter", Input).value = "orders"
        await pilot.pause(0.1)
        await pilot.press("enter")
        await pilot.pause(0.3)
        table_pane = app.query_one(TableTabPane)
        assert table_pane.table_name == "orders"

        # Disconnect closes demo's tabs and removes driver
        await app.disconnect_connection("demo1")
        await pilot.pause(0.2)
        assert "demo1" not in app.drivers
        assert list(app.query(TableTabPane)) == []

        # Delete pg1 via confirmation modal removes profile and keyring secret
        app.request_delete_connection("pg1")
        await pilot.pause(0.2)
        assert isinstance(app.screen, ConfirmSqlModal)
        await pilot.click("#btn-confirm-ok")
        await pilot.pause(0.2)
        assert "pg1" not in app.profiles
        assert "pg1" not in secrets.data
        assert [p.id for p in store.load()] == ["demo1"]


async def test_edit_connection_preserves_keyring_password_and_ssl_mode_safe(tmp_path: Path) -> None:
    cfg_path = tmp_path / "connections.json"
    secrets = FakeSecretStore()
    store = ConnectionStore(cfg_path, secrets=secrets)
    secrets.set_password("pg1", "saved-pw")
    pg = ConnectionProfile(
        id="pg1",
        name="prod-pg",
        dialect="postgresql",
        host="db.local",
        database="app",
        username="alice",
        save_password=True,
        ssl_mode="allow",
    )
    store.upsert(pg)

    app = CarinaApp(store=store)
    async with app.run_test(size=(120, 40)) as pilot:
        await pilot.pause(0.2)
        app.action_edit_connection("pg1")
        await pilot.pause(0.2)
        assert isinstance(app.screen, ConnectionModal)
        built = app.screen._build_profile()
        assert built.password == "saved-pw"
        assert built.ssl_mode == "allow"
        app.pop_screen()

        # Unknown ssl_mode falls back cleanly without crashing Select
        weird = ConnectionProfile(
            id="pg2",
            name="weird",
            dialect="postgresql",
            host="db.local",
            database="app",
            username="alice",
            ssl_mode="unknown-mode",
        )
        app.push_screen(ConnectionModal(weird))
        await pilot.pause(0.2)
        assert isinstance(app.screen, ConnectionModal)
        assert app.screen._build_profile().ssl_mode == ""


async def test_markup_brackets_safe_and_sidebar_keys_and_ddl_refresh(tmp_path: Path) -> None:
    db_a = ensure_demo_db(tmp_path / "a.db")
    db_b = ensure_demo_db(tmp_path / "b.db")
    secrets = FakeSecretStore()
    store = ConnectionStore(tmp_path / "connections.json", secrets=secrets)
    store.upsert(ConnectionProfile(id="a", name="conn-a", dialect="sqlite", file_path=str(db_a)))
    store.upsert(ConnectionProfile(id="b", name="conn-b", dialect="sqlite", file_path=str(db_b)))

    app = CarinaApp(store=store)
    async with app.run_test(size=(120, 40)) as pilot:
        await pilot.pause(0.4)

        # Literal [/] must not raise MarkupError in EditCellModal / ConfirmSqlModal / TableTabPane
        app.push_screen(
            EditCellModal(
                dialect="sqlite",
                schema="main",
                table="orders",
                column="notes",
                data_type="TEXT",
                nullable=True,
                current_value="bad [/] tag",
                pk_values={"id": 1},
            )
        )
        await pilot.pause(0.1)
        app.pop_screen()
        app.push_screen(ConfirmSqlModal("Test", "SELECT '[/]';"))
        await pilot.pause(0.1)
        app.pop_screen()

        # Run DDL in Query tab -> sidebar auto-refreshes to list audit_tmp
        await app.open_query_tab("a", initial_sql="CREATE TABLE audit_tmp (id INTEGER PRIMARY KEY);")
        await pilot.pause(0.2)
        q_pane = app.query_one(QueryTabPane)
        await q_pane.execute_current_query()
        await pilot.pause(0.3)
        assert any(
            o.name == "audit_tmp" for o in app.schema_objects["a"]["main"]
        )

        # Sidebar 'd' disconnects active connection 'a', active ID rolls to 'b'
        tree = app.query_one("#schema-tree", Tree)
        tree.focus()
        tree.move_cursor_to_line(0)
        await pilot.pause(0.1)
        await pilot.press("d")
        await pilot.pause(0.3)
        assert "a" not in app.drivers
        assert "b" in app.drivers
        sidebar = app.query_one("#sidebar")
        assert sidebar._active_connection_id == "b"

        # Sidebar 'delete' opens ConfirmSqlModal
        tree.move_cursor_to_line(0)
        await pilot.pause(0.1)
        await pilot.press("delete")
        await pilot.pause(0.2)
        assert isinstance(app.screen, ConfirmSqlModal)


async def test_table_filter_autocomplete(tmp_path: Path) -> None:
    app, _ = _make_app(tmp_path)
    async with app.run_test(size=(120, 40)) as pilot:
        await pilot.pause(0.3)
        conn_id = next(iter(app.drivers.keys()))
        await app.open_table_tab(conn_id, "main", "customers", "table")
        await pilot.pause(0.3)

        table_pane = app.query_one(TableTabPane)
        inp = table_pane.query_one(".filter-input", Input)
        popup = table_pane.query_one(".filter-autocomplete", OptionList)

        await pilot.press("slash")
        assert app.focused is inp

        # Tab opens popup with columns; Tab/Shift+Tab cycle; Enter accepts without submitting
        await pilot.press("tab")
        await pilot.pause(0.1)
        assert popup.display is True
        assert popup.highlighted == 0
        await pilot.press("tab")
        await pilot.pause(0.1)
        assert popup.highlighted == 1
        await pilot.press("shift+tab")
        await pilot.pause(0.1)
        assert popup.highlighted == 0

        await pilot.press("enter")
        await pilot.pause(0.1)
        assert popup.display is False
        assert app.focused is inp
        assert inp.value == "country"
        assert table_pane.where_clause == ""

        # Typing inside quotes suppresses popup; Enter applies filter and returns to grid
        await pilot.press(*list(" = 'VN'"))
        await pilot.pause(0.1)
        assert popup.display is False
        await pilot.press("enter")
        await pilot.pause(0.2)
        assert table_pane.where_clause == "country = 'VN'"
        assert table_pane.total_rows == 5
        assert app.focused is table_pane.query_one(".data-grid", DataTable)


async def test_connection_modal_requires_sqlite_path(tmp_path: Path) -> None:
    app, _ = _make_app(tmp_path)
    async with app.run_test(size=(120, 40)) as pilot:
        await pilot.pause(0.2)
        await pilot.press("ctrl+n")
        await pilot.pause(0.2)
        assert isinstance(app.screen, ConnectionModal)

        await pilot.click("#btn-conn-test")
        await pilot.pause(0.1)
        status_text = str(app.screen.query_one("#conn-status").render())
        assert "SQLite file path is required" in status_text


async def test_postgres_sidebar_database_switch(tmp_path: Path) -> None:
    from carinasql.db.base import DatabaseDriver, TableObject
    from carinasql.ui.sidebar import Sidebar

    class _FakePgDriver(DatabaseDriver):
        dialect = "postgresql"

        def __init__(self, profile: ConnectionProfile) -> None:
            super().__init__(profile)
            self._db = profile.database or "postgres"

        def connect(self) -> None:
            self._conn = object()

        def close(self) -> None:
            self._conn = None

        def _valid_column_names(self, cur, schema, table):
            return {"id"}

        def list_schemas(self):
            return ["public"]

        def list_objects(self, schema):
            if self._db == "comic_dev":
                return [TableObject(schema="public", name="comics", object_type="table")]
            return []

        def list_databases(self):
            return ["comic_dev", "postgres"]

        def current_database(self):
            return self._db

        def switch_database(self, database: str) -> None:
            self._db = database
            self.profile.database = database

        def get_columns(self, schema, table):
            return []

        def get_indexes(self, schema, table):
            return []

        def get_foreign_keys(self, schema, table):
            return []

        def get_ddl(self, schema, table):
            return ""

    store = ConnectionStore(tmp_path / "connections.json", secrets=FakeSecretStore())
    profile = ConnectionProfile(id="pg1", name="local-pg", dialect="postgresql", database="postgres")
    app = CarinaApp(store=store)
    driver = _FakePgDriver(profile)
    driver.connect()

    async with app.run_test(size=(120, 40)) as pilot:
        app.profiles[profile.id] = profile
        app.drivers[profile.id] = driver
        await app.refresh_sidebar()
        await app.open_query_tab("pg1", initial_sql="SELECT 1")
        await pilot.pause(0.2)

        tree = app.query_one("#schema-tree", Tree)
        conn_node = tree.root.children[0]
        db_labels = [str(n.label) for n in conn_node.children]
        assert "comic_dev" in db_labels
        assert "postgres (active)" in db_labels

        await app.switch_connection_database("pg1", "comic_dev")
        await pilot.pause(0.2)
        assert driver.current_database() == "comic_dev"
        q_pane = app.query_one(QueryTabPane)
        assert "comic_dev" in str(q_pane.query_one(".query-conn-label").render())
        conn_node2 = tree.root.children[0]
        assert "comic_dev (active)" in [str(n.label) for n in conn_node2.children]
