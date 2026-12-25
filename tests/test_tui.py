"""End-to-end Textual Pilot tests for CarinaSQL multi-tab workflows."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import patch

from textual.widgets import (
    Button,
    Checkbox,
    DataTable,
    Input,
    OptionList,
    Select,
    Static,
    TabbedContent,
    TextArea,
    Tree,
)

from carinasql.config import ConnectionProfile, ConnectionStore, SecretStore
from carinasql.db.demo import ensure_demo_db
from carinasql.state import SavedTab, WorkspaceState, WorkspaceStore
from carinasql.ui.app import CarinaApp
from carinasql.ui.modals import (
    CellDetailModal,
    ConfirmSqlModal,
    ConnectionModal,
    CsvImportModal,
    EditCellModal,
    ExportModal,
    FilePathModal,
    InsertRowModal,
    ObjectActionsModal,
    PasswordPromptModal,
    QueryHistoryModal,
    QuickJumpModal,
    RunScriptModal,
    SqlNameModal,
    TableDesignerModal,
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
        assert str(app.screen.query_one("#btn-edit-apply", Button).label) == "Stage"

        edit_input = app.screen.query_one("#edit-cell-input", Input)
        edit_input.value = "An Updated"
        await pilot.click("#btn-edit-apply")
        await pilot.pause(0.2)

        # Edit is staged in memory; database stays unchanged until Save is confirmed
        assert pane.has_staged_changes() is True
        assert not pane.query_one(".staged-bar").has_class("hidden")
        check_before = app.drivers[conn_id].execute_query("SELECT name FROM customers WHERE id = 1")
        assert check_before.rows == [("An Nguyen",)]

        await pilot.press("ctrl+s")
        await pilot.pause(0.2)
        assert isinstance(app.screen, ConfirmSqlModal)
        preview = str(app.screen.query_one(".modal-preview").render())
        assert 'UPDATE "main"."customers"' in preview
        assert "An Updated" in preview
        await pilot.click("#btn-confirm-ok")
        await pilot.pause(0.3)

        assert pane.has_staged_changes() is False
        assert pane.query_one(".staged-bar").has_class("hidden")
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
            o.name == "audit_tmp" for o in app.schema_objects[("a", "")]["main"]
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


def _make_fake_pg_driver_cls(db_data: dict[str, dict[str, list[tuple[int, str]]]], opened: list[str], closed: list[str]):
    from dataclasses import replace

    from carinasql.db.base import ColumnInfo, DatabaseDriver, PageResult, TableObject

    class _FakePgDriver(DatabaseDriver):
        dialect = "postgresql"
        supports_multi_database = True

        def __init__(self, profile: ConnectionProfile) -> None:
            super().__init__(profile)
            self._db = profile.database or "postgres"

        def connect(self) -> None:
            self._conn = object()
            opened.append(self._db)

        def close(self) -> None:
            if self._conn is not None:
                self._conn = None
                closed.append(self._db)

        def current_database(self) -> str:
            return self._db

        def open_database(self, database: str) -> _FakePgDriver:
            child = _FakePgDriver(replace(self.profile, database=database))
            child.connect()
            return child

        def _valid_column_names(self, cur, schema, table):
            return {"id", "label"}

        def list_databases(self) -> list[str]:
            return sorted(db_data.keys())

        def list_schemas(self) -> list[str]:
            return ["public"]

        def list_objects(self, schema: str) -> list[TableObject]:
            return [
                TableObject(schema="public", name=tbl, object_type="table")
                for tbl in sorted(db_data.get(self._db, {}).keys())
            ]

        def list_all_columns(self, schema: str) -> dict[str, list[str]]:
            return {
                tbl: ["id", "label", f"{self._db}_col"]
                for tbl in db_data.get(self._db, {})
            }

        def get_columns(self, schema: str, table: str) -> list[ColumnInfo]:
            return [
                ColumnInfo("id", "integer", False, None, True),
                ColumnInfo("label", "text", False, None, False),
            ]

        def get_indexes(self, schema: str, table: str):
            return []

        def get_foreign_keys(self, schema: str, table: str):
            return []

        def get_ddl(self, schema: str, table: str) -> str:
            return f"CREATE TABLE public.{table} (id integer PRIMARY KEY, label text);"

        def fetch_page(
            self,
            schema: str,
            table: str,
            page: int = 1,
            page_size: int = 100,
            where: str = "",
            sort_col: str | None = None,
            sort_dir: str = "ASC",
            cached_total: int | None = None,
        ) -> PageResult:
            rows = list(db_data.get(self._db, {}).get(table, []))
            return PageResult(
                columns=["id", "label"],
                rows=rows,
                total_rows=len(rows),
                page=page,
                page_size=page_size,
                elapsed_ms=1.0,
            )

    return _FakePgDriver


async def test_postgres_concurrent_multi_database_tabs_and_disconnect(tmp_path: Path) -> None:
    from carinasql.ui.modals import DatabasePickerModal

    db_data = {
        "comic_dev": {"items": [(1, "from_comic")]},
        "postgres": {"items": [(2, "from_postgres")]},
    }
    opened: list[str] = []
    closed: list[str] = []
    fake_cls = _make_fake_pg_driver_cls(db_data, opened, closed)

    store = ConnectionStore(tmp_path / "connections.json", secrets=FakeSecretStore())
    profile = ConnectionProfile(id="pg1", name="local-pg", dialect="postgresql", database="postgres")
    app = CarinaApp(store=store)
    driver = fake_cls(profile)
    driver.connect()

    async with app.run_test(size=(120, 40)) as pilot:
        app.profiles[profile.id] = profile
        app.drivers[profile.id] = driver
        app.db_drivers[(profile.id, "postgres")] = driver
        await app.refresh_sidebar()
        await pilot.pause(0.2)

        tree = app.query_one("#schema-tree", Tree)
        conn_node = tree.root.children[0]
        assert [str(n.label) for n in conn_node.children] == ["comic_dev", "postgres *"]
        assert conn_node.children[0].is_expanded is False
        assert conn_node.children[1].is_expanded is True

        # Lazy expand comic_dev via Right arrow while keeping postgres open and cursor on comic_dev
        tree.focus()
        tree.move_cursor(conn_node.children[0], animate=False)
        await pilot.pause(0.05)
        await pilot.press("right")
        await pilot.pause(0.3)

        assert ("pg1", "comic_dev") in app.db_drivers
        assert ("pg1", "postgres") in app.db_drivers
        conn_node2 = tree.root.children[0]
        assert [str(n.label) for n in conn_node2.children] == ["comic_dev *", "postgres *"]
        assert conn_node2.children[0].is_expanded is True
        assert conn_node2.children[1].is_expanded is True
        assert tree.cursor_node is not None
        assert tree.cursor_node.data is not None
        assert tree.cursor_node.data.name == "comic_dev"

        # Open same-named table in both databases side by side
        p_comic = await app.open_table_tab("pg1", "public", "items", "table", database="comic_dev")
        p_pg = await app.open_table_tab("pg1", "public", "items", "table", database="postgres")
        await pilot.pause(0.2)
        assert p_comic is not None and p_pg is not None and p_comic != p_pg

        workspace = app.query_one("#workspace-tabs", TabbedContent)
        tbl_panes = {p.database: p for p in workspace.query(TableTabPane)}
        assert set(tbl_panes.keys()) == {"comic_dev", "postgres"}
        assert tbl_panes["comic_dev"].raw_rows == [(1, "from_comic")]
        assert tbl_panes["postgres"].raw_rows == [(2, "from_postgres")]

        # Separate autocomplete catalogs per database
        assert "comic_dev_col" in app.catalogs[("pg1", "comic_dev")].tables["items"]
        assert "postgres_col" not in app.catalogs[("pg1", "comic_dev")].tables["items"]
        assert "postgres_col" in app.catalogs[("pg1", "postgres")].tables["items"]

        # Query tab bound to comic_dev switches to postgres via Alt+D without closing table tabs
        await app.open_query_tab("pg1", database="comic_dev", initial_sql="SELECT 1")
        await pilot.pause(0.2)
        q_pane = workspace.query_one(QueryTabPane)
        assert q_pane.database == "comic_dev"
        assert "comic_dev" in str(q_pane.query_one(".btn-query-db", Button).label)

        await pilot.press("alt+d")
        await pilot.pause(0.15)
        assert isinstance(app.screen, DatabasePickerModal)
        await pilot.press("down")
        await pilot.press("enter")
        await pilot.pause(0.2)
        assert q_pane.database == "postgres"
        assert "postgres" in str(q_pane.query_one(".btn-query-db", Button).label)
        assert len(list(workspace.query(TableTabPane))) == 2

        # Quick Jump lists tables from both databases
        await pilot.press("ctrl+k")
        await pilot.pause(0.15)
        assert isinstance(app.screen, QuickJumpModal)
        jump_opts = app.screen.query_one("#jump-list", OptionList)
        labels = [str(jump_opts.get_option_at_index(i).prompt) for i in range(jump_opts.option_count)]
        assert any("comic_dev.public" in lbl for lbl in labels)
        assert any("postgres.public" in lbl for lbl in labels)
        await pilot.press("escape")
        await pilot.pause(0.1)

        # Disconnect comic_dev only: keeps postgres driver & postgres table/query tabs open
        tree.focus()
        comic_node = tree.root.children[0].children[0]
        tree.move_cursor(comic_node, animate=False)
        await pilot.pause(0.05)
        await pilot.press("d")
        await pilot.pause(0.2)
        assert ("pg1", "comic_dev") not in app.db_drivers
        assert ("pg1", "postgres") in app.db_drivers
        remaining_tbls = [p.database for p in workspace.query(TableTabPane)]
        assert remaining_tbls == ["postgres"]
        assert len(list(workspace.query(QueryTabPane))) == 1
        assert "comic_dev" in closed

        # Disconnect server node: closes remaining DB drivers and tabs
        tree.move_cursor(tree.root.children[0], animate=False)
        await pilot.pause(0.05)
        await pilot.press("d")
        await pilot.pause(0.2)
        assert "pg1" not in app.drivers
        assert not app.db_drivers
        assert list(workspace.query(TableTabPane)) == []
        assert list(workspace.query(QueryTabPane)) == []
        assert "postgres" in closed


async def test_postgres_multi_database_workspace_restore(tmp_path: Path) -> None:
    db_data = {
        "comic_dev": {"items": [(1, "from_comic")]},
        "postgres": {"items": [(2, "from_postgres")]},
    }
    opened: list[str] = []
    closed: list[str] = []
    fake_cls = _make_fake_pg_driver_cls(db_data, opened, closed)

    secrets = FakeSecretStore()
    store = ConnectionStore(tmp_path / "connections.json", secrets=secrets)
    profile = ConnectionProfile(
        id="pg1",
        name="local-pg",
        dialect="postgresql",
        host="127.0.0.1",
        database="postgres",
        username="minh",
        save_password=True,
    )
    store.upsert(profile)
    secrets.set_password("pg1", "secret")

    ws_store = WorkspaceStore(tmp_path / "workspace.json")
    ws_store.save(
        WorkspaceState(
            active_index=1,
            tabs=[
                SavedTab(
                    kind="table",
                    connection_id="pg1",
                    database="comic_dev",
                    schema="public",
                    table_name="items",
                ),
                SavedTab(
                    kind="query",
                    connection_id="pg1",
                    database="postgres",
                    title="PG Query",
                    sql="SELECT 2",
                ),
            ],
        )
    )

    with patch("carinasql.ui.app.create_driver", side_effect=lambda p: fake_cls(p)):
        app = CarinaApp(store=store, workspace_store=ws_store)
        async with app.run_test(size=(120, 40)) as pilot:
            await pilot.pause(0.4)
            assert ("pg1", "postgres") in app.db_drivers
            assert ("pg1", "comic_dev") in app.db_drivers
            workspace = app.query_one("#workspace-tabs", TabbedContent)
            tbl = workspace.query_one(TableTabPane)
            q_pane = workspace.query_one(QueryTabPane)
            assert tbl.database == "comic_dev"
            assert tbl.raw_rows == [(1, "from_comic")]
            assert q_pane.database == "postgres"
            assert q_pane.current_sql() == "SELECT 2"
            assert workspace.active == q_pane.pane_id


async def test_staged_batch_edits_deletes_revert_and_rollback(tmp_path: Path) -> None:
    app, _ = _make_app(tmp_path)
    async with app.run_test(size=(120, 40)) as pilot:
        await pilot.pause(0.2)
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
        await app.open_table_tab(conn_id, "main", "customers", "table")
        await pilot.pause(0.3)

        pane = app.query_one(TableTabPane)
        grid = pane.query_one(".data-grid", DataTable)
        staged_bar = pane.query_one(".staged-bar")
        assert staged_bar.has_class("hidden")

        # Stage 2 column edits on row 0 + 1 row delete on row 10, then revert with 'u'
        grid.move_cursor(row=0, column=1)
        pane.open_edit_selected_cell()
        await pilot.pause(0.15)
        app.screen.query_one("#edit-cell-input", Input).value = "An Batch"
        await pilot.click("#btn-edit-apply")
        await pilot.pause(0.1)

        grid.move_cursor(row=0, column=3)
        pane.open_edit_selected_cell()
        await pilot.pause(0.15)
        app.screen.query_one("#edit-cell-input", Input).value = "SG"
        await pilot.click("#btn-edit-apply")
        await pilot.pause(0.1)

        grid.move_cursor(row=10, column=0)
        await pilot.press("d")
        await pilot.pause(0.1)
        assert not staged_bar.has_class("hidden")
        assert "2 cell edit(s), 1 row delete(s)" in str(pane.query_one(".staged-info").render())
        assert str(grid.get_cell_at((0, 1))).startswith("* ")
        assert str(grid.get_cell_at((10, 0))).startswith("- ")

        await pilot.press("u")
        await pilot.pause(0.15)
        assert staged_bar.has_class("hidden")
        assert pane.has_staged_changes() is False
        assert str(grid.get_cell_at((0, 1))) == "An Nguyen"
        assert str(grid.get_cell_at((10, 0))) == "11"

        # Re-stage 2 edits on row 0 + delete on row 10, verify combined UPDATE + DELETE preview and commit
        grid.move_cursor(row=0, column=1)
        pane.open_edit_selected_cell()
        await pilot.pause(0.15)
        app.screen.query_one("#edit-cell-input", Input).value = "An Batch"
        await pilot.click("#btn-edit-apply")
        await pilot.pause(0.1)

        grid.move_cursor(row=0, column=3)
        pane.open_edit_selected_cell()
        await pilot.pause(0.15)
        app.screen.query_one("#edit-cell-input", Input).value = "SG"
        await pilot.click("#btn-edit-apply")
        await pilot.pause(0.1)

        grid.move_cursor(row=10, column=0)
        await pilot.press("d")
        await pilot.pause(0.1)

        await pilot.press("ctrl+s")
        await pilot.pause(0.2)
        assert isinstance(app.screen, ConfirmSqlModal)
        preview = str(app.screen.query_one(".modal-preview").render())
        assert preview.count("UPDATE ") == 1
        assert '"name" = \'An Batch\', "country" = \'SG\'' in preview
        assert 'DELETE FROM "main"."customers" WHERE "id" = 11;' in preview
        await pilot.click("#btn-confirm-ok")
        await pilot.pause(0.3)

        assert pane.has_staged_changes() is False
        assert app.drivers[conn_id].execute_query(
            "SELECT name, country FROM customers WHERE id = 1"
        ).rows == [("An Batch", "SG")]
        assert pane.total_rows == 10

        # Failing batch (UNIQUE email collision on row 1) rolls back row 0 and retains staged state
        grid.move_cursor(row=0, column=1)
        pane.open_edit_selected_cell()
        await pilot.pause(0.15)
        app.screen.query_one("#edit-cell-input", Input).value = "ShouldRollback"
        await pilot.click("#btn-edit-apply")
        await pilot.pause(0.1)

        grid.move_cursor(row=1, column=2)
        pane.open_edit_selected_cell()
        await pilot.pause(0.15)
        app.screen.query_one("#edit-cell-input", Input).value = "an.nguyen@example.com"
        await pilot.click("#btn-edit-apply")
        await pilot.pause(0.1)

        await pilot.press("ctrl+s")
        await pilot.pause(0.2)
        assert isinstance(app.screen, ConfirmSqlModal)
        await pilot.click("#btn-confirm-ok")
        await pilot.pause(0.3)

        assert pane.has_staged_changes() is True
        assert app.drivers[conn_id].execute_query(
            "SELECT name FROM customers WHERE id = 1"
        ).rows == [("An Batch",)]

        # Closing tab with staged changes asks confirmation
        await pilot.press("ctrl+w")
        await pilot.pause(0.2)
        assert isinstance(app.screen, ConfirmSqlModal)
        await pilot.click("#btn-confirm-cancel")
        await pilot.pause(0.1)
        assert len(list(app.query(TableTabPane))) == 1


async def test_duplicate_row_prefills_non_pk_and_inserts(tmp_path: Path) -> None:
    app, _ = _make_app(tmp_path)
    async with app.run_test(size=(120, 40)) as pilot:
        await pilot.pause(0.2)
        conn_id = next(iter(app.drivers.keys()))
        await app.open_table_tab(conn_id, "main", "orders", "table")
        await pilot.pause(0.3)

        pane = app.query_one(TableTabPane)
        grid = pane.query_one(".data-grid", DataTable)
        grid.move_cursor(row=0, column=0)
        await pilot.pause(0.1)

        await pilot.press("ctrl+d")
        await pilot.pause(0.2)
        assert isinstance(app.screen, InsertRowModal)
        # col 0 is PK id (left blank); cols 1..5 are pre-filled
        assert app.screen.query_one("#ins-col-0", Input).value == ""
        assert app.screen.query_one("#ins-col-1", Input).value == "1"
        assert app.screen.query_one("#ins-col-2", Input).value == "paid"
        assert app.screen.query_one("#ins-col-3", Input).value == "168.0"
        assert app.screen.query_one("#ins-col-4", Input).value == "Leave at front desk"
        assert app.screen.query_one("#ins-col-5", Input).value == "2026-04-10"

        await pilot.click("#btn-ins-ok")
        await pilot.pause(0.3)
        assert pane.total_rows == 16


async def test_fk_navigation_opens_and_reuses_filtered_target_table(tmp_path: Path) -> None:
    app, _ = _make_app(tmp_path)
    async with app.run_test(size=(120, 40)) as pilot:
        await pilot.pause(0.2)
        conn_id = next(iter(app.drivers.keys()))
        await app.open_table_tab(conn_id, "main", "orders", "table")
        await pilot.pause(0.3)

        workspace = app.query_one("#workspace-tabs", TabbedContent)
        orders_pane = workspace.query_one(TableTabPane)
        orders_grid = orders_pane.query_one(".data-grid", DataTable)

        # Follow orders.customer_id = 1 -> opens customers filtered to "id" = 1
        orders_grid.move_cursor(row=0, column=1)
        await pilot.pause(0.1)
        await pilot.press("g")
        await pilot.pause(0.3)

        tbl_panes = {p.table_name: p for p in workspace.query(TableTabPane)}
        assert set(tbl_panes.keys()) == {"orders", "customers"}
        customers_pane = tbl_panes["customers"]
        assert workspace.active == customers_pane.pane_id
        assert customers_pane.where_clause == '"id" = 1'
        assert customers_pane.total_rows == 1

        # Switch back to orders, follow customer_id = 2 -> reuses existing customers tab
        workspace.active = orders_pane.pane_id
        await pilot.pause(0.1)
        orders_grid.focus()
        orders_grid.move_cursor(row=1, column=1)
        await pilot.pause(0.1)
        await pilot.press("g")
        await pilot.pause(0.3)

        assert len(list(workspace.query(TableTabPane))) == 2
        assert workspace.active == customers_pane.pane_id
        assert customers_pane.where_clause == '"id" = 2'
        assert customers_pane.total_rows == 1

        # Pressing 'g' on non-FK column keeps active tab on orders without crashing
        workspace.active = orders_pane.pane_id
        await pilot.pause(0.1)
        orders_grid.focus()
        orders_grid.move_cursor(row=0, column=2)
        await pilot.pause(0.1)
        await pilot.press("g")
        await pilot.pause(0.15)
        assert workspace.active == orders_pane.pane_id


def _find_tree_node(tree: Tree, *, kind: str, name: str = "", schema: str = "", database: str = ""):
    def _walk(node):
        for child in node.children:
            data = child.data
            if data is not None and data.kind == kind:
                if (
                    (not name or data.name == name)
                    and (not schema or data.schema == schema)
                    and (not database or data.database == database)
                ):
                    return child
            found = _walk(child)
            if found is not None:
                return found
        return None

    return _walk(tree.root)


async def test_sidebar_actions_table_open_ddl_copy_and_sql_generators(tmp_path: Path) -> None:
    app, _ = _make_app(tmp_path)
    copied: list[str] = []
    app.copy_to_clipboard = lambda text: copied.append(text)  # type: ignore[method-assign]

    async with app.run_test(size=(120, 40)) as pilot:
        await pilot.pause(0.3)
        tree = app.query_one("#schema-tree", Tree)
        tbl_node = _find_tree_node(tree, kind="object", name="customers", schema="main")
        assert tbl_node is not None
        tree.focus()
        tree.move_cursor(tbl_node, animate=False)
        await pilot.pause(0.1)

        # Open action menu with 'a' and check all 9 table actions
        await pilot.press("a")
        await pilot.pause(0.15)
        assert isinstance(app.screen, ObjectActionsModal)
        opt_list = app.screen.query_one("#actions-list", OptionList)
        labels = [str(opt_list.get_option_at_index(i).prompt) for i in range(opt_list.option_count)]
        assert labels == [
            "Open Data",
            "View DDL",
            "Copy Qualified Name",
            "Generate SELECT",
            "Generate INSERT",
            "Import CSV...",
            "Alter Table...",
            "Rename Table...",
            "Truncate Table...",
            "Drop Table...",
        ]

        # Filter to View DDL and open directly on DDL sub-tab
        app.screen.query_one("#actions-filter", Input).value = "ddl"
        await pilot.pause(0.1)
        await pilot.press("enter")
        await pilot.pause(0.35)
        workspace = app.query_one("#workspace-tabs", TabbedContent)
        pane = workspace.query_one(TableTabPane)
        subtabs = pane.query_one(".table-subtabs", TabbedContent)
        assert subtabs.active == f"{pane.pane_id}-tab-ddl"

        # Switch to Data sub-tab, then invoke View DDL on already-open tab
        pane.select_subtab(0)
        await pilot.pause(0.1)
        assert subtabs.active == f"{pane.pane_id}-tab-data"
        tree.focus()
        tbl_node = _find_tree_node(tree, kind="object", name="customers", schema="main")
        assert tbl_node is not None
        tree.move_cursor(tbl_node, animate=False)
        await pilot.pause(0.1)
        await pilot.press("a")
        await pilot.pause(0.15)
        app.screen.query_one("#actions-filter", Input).value = "ddl"
        await pilot.pause(0.1)
        await pilot.press("enter")
        await pilot.pause(0.2)
        assert subtabs.active == f"{pane.pane_id}-tab-ddl"

        # Copy Qualified Name
        tree.focus()
        await pilot.press("a")
        await pilot.pause(0.15)
        app.screen.query_one("#actions-filter", Input).value = "copy"
        await pilot.pause(0.1)
        await pilot.press("enter")
        await pilot.pause(0.15)
        assert copied == ['"main"."customers"']

        # Generate SELECT
        tree.focus()
        await pilot.press("a")
        await pilot.pause(0.15)
        app.screen.query_one("#actions-filter", Input).value = "select"
        await pilot.pause(0.1)
        await pilot.press("enter")
        await pilot.pause(0.25)
        q_panes = list(workspace.query(QueryTabPane))
        assert any('FROM "main"."customers"' in q.current_sql() and "SELECT" in q.current_sql() for q in q_panes)

        # Generate INSERT
        tree.focus()
        tree.move_cursor(_find_tree_node(tree, kind="object", name="customers", schema="main"), animate=False)
        await pilot.pause(0.1)
        await pilot.press("a")
        await pilot.pause(0.15)
        app.screen.query_one("#actions-filter", Input).value = "insert"
        await pilot.pause(0.1)
        await pilot.press("enter")
        await pilot.pause(0.25)
        q_panes = list(workspace.query(QueryTabPane))
        assert any('INSERT INTO "main"."customers"' in q.current_sql() for q in q_panes)


async def test_sidebar_actions_rename_truncate_drop_table_and_view(tmp_path: Path) -> None:
    app, _ = _make_app(tmp_path)
    async with app.run_test(size=(120, 40)) as pilot:
        await pilot.pause(0.3)
        conn_id = next(iter(app.drivers.keys()))
        driver = app.drivers[conn_id]
        driver.execute_ddl('CREATE TABLE "main"."temp_items" (id INTEGER PRIMARY KEY, label TEXT)')
        driver.execute_ddl('INSERT INTO "main"."temp_items" (label) VALUES (\'alpha\')')
        driver.execute_ddl('CREATE VIEW "main"."v_temp_items" AS SELECT id, label FROM "main"."temp_items"')
        await app.refresh_sidebar()
        await pilot.pause(0.3)

        tree = app.query_one("#schema-tree", Tree)
        workspace = app.query_one("#workspace-tabs", TabbedContent)

        # View menu omits Generate INSERT, Rename Table, and Truncate Table
        view_node = _find_tree_node(tree, kind="object", name="v_temp_items", schema="main")
        assert view_node is not None
        tree.focus()
        tree.move_cursor(view_node, animate=False)
        await pilot.pause(0.1)
        await pilot.press("a")
        await pilot.pause(0.15)
        assert isinstance(app.screen, ObjectActionsModal)
        v_opts = app.screen.query_one("#actions-list", OptionList)
        v_labels = [str(v_opts.get_option_at_index(i).prompt) for i in range(v_opts.option_count)]
        assert v_labels == [
            "Open Data",
            "View DDL",
            "Copy Qualified Name",
            "Generate SELECT",
            "Drop View...",
        ]

        # Drop View via action menu after opening view tab
        await pilot.press("escape")
        await pilot.pause(0.1)
        await app.open_table_tab(conn_id, "main", "v_temp_items", "view")
        await pilot.pause(0.2)
        tree.focus()
        tree.move_cursor(_find_tree_node(tree, kind="object", name="v_temp_items", schema="main"), animate=False)
        await pilot.pause(0.1)
        await pilot.press("a")
        await pilot.pause(0.15)
        app.screen.query_one("#actions-filter", Input).value = "drop"
        await pilot.pause(0.1)
        await pilot.press("enter")
        await pilot.pause(0.15)
        assert isinstance(app.screen, ConfirmSqlModal)
        assert 'DROP VIEW "main"."v_temp_items";' in str(app.screen.query_one(".modal-preview").render())
        await pilot.click("#btn-confirm-ok")
        await pilot.pause(0.35)
        assert all(p.table_name != "v_temp_items" for p in workspace.query(TableTabPane))
        assert _find_tree_node(tree, kind="object", name="v_temp_items", schema="main") is None
        assert "v_temp_items" not in app.catalogs[(conn_id, "")].views

        # Open temp_items tab, then Rename Table via action menu (validating empty/unchanged name)
        await app.open_table_tab(conn_id, "main", "temp_items", "table")
        await pilot.pause(0.2)
        tree.focus()
        tree.move_cursor(_find_tree_node(tree, kind="object", name="temp_items", schema="main"), animate=False)
        await pilot.pause(0.1)
        await pilot.press("a")
        await pilot.pause(0.15)
        app.screen.query_one("#actions-filter", Input).value = "rename"
        await pilot.pause(0.1)
        await pilot.press("enter")
        await pilot.pause(0.15)
        assert isinstance(app.screen, SqlNameModal)
        # Unchanged name rejected
        await pilot.click("#btn-name-ok")
        await pilot.pause(0.1)
        assert "different" in str(app.screen.query_one("#sql-name-status").render()).lower()
        # Empty name rejected
        name_inp = app.screen.query_one("#sql-name-input", Input)
        name_inp.value = "   "
        await pilot.click("#btn-name-ok")
        await pilot.pause(0.1)
        assert "empty" in str(app.screen.query_one("#sql-name-status").render()).lower()
        # Valid name updates live preview and chains to ConfirmSqlModal
        name_inp.value = "temp_items_v2"
        await pilot.pause(0.1)
        assert 'ALTER TABLE "main"."temp_items" RENAME TO "temp_items_v2";' in str(
            app.screen.query_one("#sql-name-preview").render()
        )
        await pilot.click("#btn-name-ok")
        await pilot.pause(0.15)
        assert isinstance(app.screen, ConfirmSqlModal)
        assert 'ALTER TABLE "main"."temp_items" RENAME TO "temp_items_v2";' in str(
            app.screen.query_one(".modal-preview").render()
        )
        await pilot.click("#btn-confirm-ok")
        await pilot.pause(0.35)
        assert all(p.table_name != "temp_items" for p in workspace.query(TableTabPane))
        assert _find_tree_node(tree, kind="object", name="temp_items", schema="main") is None
        assert _find_tree_node(tree, kind="object", name="temp_items_v2", schema="main") is not None
        assert "temp_items_v2" in app.catalogs[(conn_id, "")].tables
        assert "temp_items" not in app.catalogs[(conn_id, "")].tables

        # Open renamed table and Truncate Table (SQLite DELETE FROM)
        await app.open_table_tab(conn_id, "main", "temp_items_v2", "table")
        await pilot.pause(0.25)
        renamed_pane = next(p for p in workspace.query(TableTabPane) if p.table_name == "temp_items_v2")
        assert renamed_pane.total_rows == 1
        tree.focus()
        tree.move_cursor(_find_tree_node(tree, kind="object", name="temp_items_v2", schema="main"), animate=False)
        await pilot.pause(0.1)
        await pilot.press("a")
        await pilot.pause(0.15)
        app.screen.query_one("#actions-filter", Input).value = "truncate"
        await pilot.pause(0.1)
        await pilot.press("enter")
        await pilot.pause(0.15)
        assert isinstance(app.screen, ConfirmSqlModal)
        assert 'DELETE FROM "main"."temp_items_v2";' in str(app.screen.query_one(".modal-preview").render())
        await pilot.click("#btn-confirm-ok")
        await pilot.pause(0.35)
        assert renamed_pane.total_rows == 0

        # Drop renamed table and verify tab closed + sidebar/catalog refreshed
        tree.focus()
        tree.move_cursor(_find_tree_node(tree, kind="object", name="temp_items_v2", schema="main"), animate=False)
        await pilot.pause(0.1)
        await pilot.press("a")
        await pilot.pause(0.15)
        app.screen.query_one("#actions-filter", Input).value = "drop"
        await pilot.pause(0.1)
        await pilot.press("enter")
        await pilot.pause(0.15)
        assert isinstance(app.screen, ConfirmSqlModal)
        assert 'DROP TABLE "main"."temp_items_v2";' in str(app.screen.query_one(".modal-preview").render())
        await pilot.click("#btn-confirm-ok")
        await pilot.pause(0.35)
        assert all(p.table_name != "temp_items_v2" for p in workspace.query(TableTabPane))
        assert _find_tree_node(tree, kind="object", name="temp_items_v2", schema="main") is None
        assert "temp_items_v2" not in app.catalogs[(conn_id, "")].tables


async def test_sidebar_actions_postgres_create_and_drop_database(tmp_path: Path) -> None:
    from dataclasses import replace

    from carinasql.db.base import ColumnInfo, DatabaseDriver, PageResult, TableObject

    db_data: dict[str, dict[str, list[tuple[int, str]]]] = {
        "comic_dev": {"items": [(1, "a")]},
        "postgres": {"items": [(2, "b")]},
    }
    ddl_log: list[tuple[str, str, bool]] = []
    closed: list[str] = []

    class _FakePgDdlDriver(DatabaseDriver):
        dialect = "postgresql"
        supports_multi_database = True

        def __init__(self, profile: ConnectionProfile) -> None:
            super().__init__(profile)
            self._db = profile.database or "postgres"

        def connect(self) -> None:
            self._conn = object()

        def close(self) -> None:
            if self._conn is not None:
                self._conn = None
                closed.append(self._db)

        def current_database(self) -> str:
            return self._db

        def open_database(self, database: str) -> _FakePgDdlDriver:
            child = _FakePgDdlDriver(replace(self.profile, database=database))
            child.connect()
            return child

        def _valid_column_names(self, cur, schema, table):
            return {"id", "label"}

        def list_databases(self) -> list[str]:
            return sorted(db_data.keys())

        def list_schemas(self) -> list[str]:
            return ["public"]

        def list_objects(self, schema: str) -> list[TableObject]:
            return [TableObject("public", t, "table") for t in sorted(db_data.get(self._db, {}))]

        def list_all_columns(self, schema: str) -> dict[str, list[str]]:
            return {t: ["id", "label"] for t in db_data.get(self._db, {})}

        def get_columns(self, schema: str, table: str) -> list[ColumnInfo]:
            return [ColumnInfo("id", "integer", False, None, True)]

        def get_indexes(self, schema: str, table: str):
            return []

        def get_foreign_keys(self, schema: str, table: str):
            return []

        def get_ddl(self, schema: str, table: str) -> str:
            return f"CREATE TABLE public.{table} (id integer PRIMARY KEY);"

        def execute_ddl(self, sql: str, *, autocommit: bool = False) -> None:
            ddl_log.append((self._db, sql, autocommit))
            if sql.startswith("CREATE DATABASE "):
                name = sql.split('"')[1]
                db_data[name] = {}
            elif sql.startswith("DROP DATABASE "):
                name = sql.split('"')[1]
                db_data.pop(name, None)

        def fetch_page(self, schema, table, page=1, page_size=100, where="", sort_col=None, sort_dir="ASC", cached_total=None):
            rows = list(db_data.get(self._db, {}).get(table, []))
            return PageResult(["id", "label"], rows, len(rows), page, page_size, 1.0)

    store = ConnectionStore(tmp_path / "connections.json", secrets=FakeSecretStore())
    profile = ConnectionProfile(id="pg1", name="pg", dialect="postgresql", database="postgres")
    app = CarinaApp(store=store)
    driver = _FakePgDdlDriver(profile)
    driver.connect()

    async with app.run_test(size=(120, 40)) as pilot:
        app.profiles[profile.id] = profile
        app.drivers[profile.id] = driver
        app.db_drivers[(profile.id, "postgres")] = driver
        await app.refresh_sidebar()
        await pilot.pause(0.25)

        tree = app.query_one("#schema-tree", Tree)
        workspace = app.query_one("#workspace-tabs", TabbedContent)

        # Create database from connection node
        tree.focus()
        tree.move_cursor(tree.root.children[0], animate=False)
        await pilot.pause(0.1)
        await pilot.press("a")
        await pilot.pause(0.15)
        app.screen.query_one("#actions-filter", Input).value = "create database"
        await pilot.pause(0.1)
        await pilot.press("enter")
        await pilot.pause(0.15)
        assert isinstance(app.screen, SqlNameModal)
        app.screen.query_one("#sql-name-input", Input).value = "analytics"
        await pilot.pause(0.1)
        assert 'CREATE DATABASE "analytics";' in str(app.screen.query_one("#sql-name-preview").render())
        await pilot.click("#btn-name-ok")
        await pilot.pause(0.3)
        assert "analytics" in db_data
        assert ddl_log[-1] == ("postgres", 'CREATE DATABASE "analytics"', True)
        assert _find_tree_node(tree, kind="database", name="analytics") is not None

        # Open analytics tab, then Drop Database analytics (closes tab & driver before DROP)
        await app.open_table_tab("pg1", "public", "items", "table", database="comic_dev")
        await pilot.pause(0.25)
        comic_node = _find_tree_node(tree, kind="database", name="comic_dev")
        assert comic_node is not None
        tree.focus()
        tree.move_cursor(comic_node, animate=False)
        await pilot.pause(0.1)
        await pilot.press("a")
        await pilot.pause(0.15)
        app.screen.query_one("#actions-filter", Input).value = "drop database"
        await pilot.pause(0.1)
        await pilot.press("enter")
        await pilot.pause(0.15)
        assert isinstance(app.screen, ConfirmSqlModal)
        assert 'DROP DATABASE "comic_dev";' in str(app.screen.query_one(".modal-preview").render())
        await pilot.click("#btn-confirm-ok")
        await pilot.pause(0.35)
        assert "comic_dev" in closed
        assert ("pg1", "comic_dev") not in app.db_drivers
        assert all(p.database != "comic_dev" for p in workspace.query(TableTabPane))
        assert ddl_log[-1] == ("postgres", 'DROP DATABASE "comic_dev"', True)
        assert _find_tree_node(tree, kind="database", name="comic_dev") is None


async def test_sidebar_actions_mysql_create_and_drop_database(tmp_path: Path) -> None:
    from carinasql.db.base import ColumnInfo, DatabaseDriver, PageResult, TableObject

    schemas: dict[str, list[str]] = {"shop": ["orders"]}
    ddl_log: list[tuple[str, bool]] = []

    class _FakeMyDdlDriver(DatabaseDriver):
        dialect = "mysql"

        def connect(self) -> None:
            self._conn = object()

        def _valid_column_names(self, cur, schema, table):
            return {"id"}

        def list_schemas(self) -> list[str]:
            return sorted(schemas.keys())

        def list_objects(self, schema: str) -> list[TableObject]:
            return [TableObject(schema, t, "table") for t in schemas.get(schema, [])]

        def list_all_columns(self, schema: str) -> dict[str, list[str]]:
            return {t: ["id"] for t in schemas.get(schema, [])}

        def get_columns(self, schema: str, table: str) -> list[ColumnInfo]:
            return [ColumnInfo("id", "int", False, None, True)]

        def get_indexes(self, schema: str, table: str):
            return []

        def get_foreign_keys(self, schema: str, table: str):
            return []

        def get_ddl(self, schema: str, table: str) -> str:
            return f"CREATE TABLE `{schema}`.`{table}` (`id` int PRIMARY KEY);"

        def execute_ddl(self, sql: str, *, autocommit: bool = False) -> None:
            ddl_log.append((sql, autocommit))
            if sql.startswith("CREATE DATABASE "):
                name = sql.split("`")[1]
                schemas[name] = []
            elif sql.startswith("DROP DATABASE "):
                name = sql.split("`")[1]
                schemas.pop(name, None)

        def fetch_page(self, schema, table, page=1, page_size=100, where="", sort_col=None, sort_dir="ASC", cached_total=None):
            return PageResult(["id"], [(1,)], 1, page, page_size, 1.0)

    store = ConnectionStore(tmp_path / "connections.json", secrets=FakeSecretStore())
    profile = ConnectionProfile(id="my1", name="my", dialect="mysql", database="shop")
    app = CarinaApp(store=store)
    driver = _FakeMyDdlDriver(profile)
    driver.connect()

    async with app.run_test(size=(120, 40)) as pilot:
        app.profiles[profile.id] = profile
        app.drivers[profile.id] = driver
        await app.refresh_sidebar()
        await pilot.pause(0.25)

        tree = app.query_one("#schema-tree", Tree)
        workspace = app.query_one("#workspace-tabs", TabbedContent)
        await app.open_table_tab("my1", "shop", "orders", "table")
        await pilot.pause(0.2)

        schema_node = _find_tree_node(tree, kind="schema", schema="shop")
        assert schema_node is not None
        tree.focus()
        tree.move_cursor(schema_node, animate=False)
        await pilot.pause(0.1)
        await pilot.press("a")
        await pilot.pause(0.15)
        assert isinstance(app.screen, ObjectActionsModal)
        opt_list = app.screen.query_one("#actions-list", OptionList)
        labels = [str(opt_list.get_option_at_index(i).prompt) for i in range(opt_list.option_count)]
        assert labels == [
            "New SQL Tab",
            "Run SQL Script...",
            "Create Table...",
            "Copy Qualified Name",
            "Create Database...",
            "Drop Database...",
        ]

        # Create database via MySQL schema menu
        app.screen.query_one("#actions-filter", Input).value = "create database"
        await pilot.pause(0.1)
        await pilot.press("enter")
        await pilot.pause(0.15)
        assert isinstance(app.screen, SqlNameModal)
        app.screen.query_one("#sql-name-input", Input).value = "reporting"
        await pilot.pause(0.1)
        assert "CREATE DATABASE `reporting`;" in str(app.screen.query_one("#sql-name-preview").render())
        await pilot.click("#btn-name-ok")
        await pilot.pause(0.3)
        assert ddl_log[-1] == ("CREATE DATABASE `reporting`", True)
        assert _find_tree_node(tree, kind="schema", schema="reporting") is not None

        # Drop shop database closes its open orders tab and removes schema node
        tree.focus()
        shop_node = _find_tree_node(tree, kind="schema", schema="shop")
        assert shop_node is not None
        tree.move_cursor(shop_node, animate=False)
        await pilot.pause(0.1)
        await pilot.press("a")
        await pilot.pause(0.15)
        app.screen.query_one("#actions-filter", Input).value = "drop"
        await pilot.pause(0.1)
        await pilot.press("enter")
        await pilot.pause(0.15)
        assert isinstance(app.screen, ConfirmSqlModal)
        assert "DROP DATABASE `shop`;" in str(app.screen.query_one(".modal-preview").render())
        await pilot.click("#btn-confirm-ok")
        await pilot.pause(0.3)
        assert ddl_log[-1] == ("DROP DATABASE `shop`", True)
        assert all(p.schema != "shop" for p in workspace.query(TableTabPane))
        assert _find_tree_node(tree, kind="schema", schema="shop") is None


async def test_query_tab_multi_result_sets_explain_and_format(tmp_path: Path) -> None:
    app, _ = _make_app(tmp_path)
    async with app.run_test(size=(120, 36)) as pilot:
        await pilot.pause(0.2)
        q_pane = app.query_one("#workspace-tabs", TabbedContent).query_one(QueryTabPane)
        editor = q_pane.query_one(".query-editor", TextArea)
        grid = q_pane.query_one(".query-grid", DataTable)

        sql = (
            "SELECT id, name FROM customers ORDER BY id LIMIT 2;\n"
            "SELECT id, status FROM orders ORDER BY id LIMIT 3;"
        )
        editor.load_text(sql)
        await pilot.press("f5")
        await pilot.pause(0.3)

        buttons = list(q_pane.query(".btn-result-set"))
        assert len(buttons) == 2
        assert str(buttons[0].label) == "Result 1 (2)"
        assert str(buttons[1].label) == "Result 2 (3)"
        assert q_pane.columns == ["id", "name"]
        assert len(q_pane.raw_rows) == 2
        assert buttons[0].has_class("btn-result-active")

        # Click Result 2 button
        await pilot.click(buttons[1])
        await pilot.pause(0.1)
        assert q_pane.columns == ["id", "status"]
        assert len(q_pane.raw_rows) == 3
        assert buttons[1].has_class("btn-result-active")

        # Keyboard [ / ] switches result sets when grid is focused
        grid.focus()
        await pilot.pause(0.05)
        await pilot.press("[")
        await pilot.pause(0.05)
        assert q_pane.columns == ["id", "name"]
        await pilot.press("]")
        await pilot.pause(0.05)
        assert q_pane.columns == ["id", "status"]

        # F8 EXPLAIN runs without adding the EXPLAIN statement to history
        history_before = list(q_pane._history)
        editor.focus()
        editor.move_cursor((0, 0))
        await pilot.press("f8")
        await pilot.pause(0.3)
        status_text = str(q_pane.query_one(".query-status").render())
        assert status_text.startswith("EXPLAIN:")
        assert len(q_pane.raw_rows) >= 1
        assert list(q_pane._history) == history_before

        # Alt+F formats full SQL text
        editor.load_text("select id,name from customers where country='VN' and id>1")
        await pilot.press("alt+f")
        await pilot.pause(0.1)
        assert "SELECT\n" in editor.text
        assert "\nFROM customers\n" in editor.text

        # Alt+F formats only selected range when selection is active
        from textual.widgets.text_area import Selection

        editor.load_text("-- keep\nselect a,b from t;")
        editor.selection = Selection((1, 0), (1, 17))
        await pilot.press("alt+f")
        await pilot.pause(0.1)
        assert editor.text.startswith("-- keep\nSELECT\n")


async def test_query_tab_cancel_active_query(tmp_path: Path) -> None:
    import threading

    from carinasql.db import QueryCancelledError

    app, _ = _make_app(tmp_path)
    async with app.run_test(size=(120, 36)) as pilot:
        await pilot.pause(0.2)
        q_pane = app.query_one("#workspace-tabs", TabbedContent).query_one(QueryTabPane)
        editor = q_pane.query_one(".query-editor", TextArea)
        real_exec = q_pane.driver.execute_query
        real_cancel = q_pane.driver.cancel_query
        started = threading.Event()
        cancelled = threading.Event()

        def _slow_exec(sql: str, **kwargs: object):
            if "SLOW_SENTINEL" in sql:
                started.set()
                if cancelled.wait(timeout=5.0):
                    raise QueryCancelledError("Query cancelled.")
            return real_exec(sql, **kwargs)  # type: ignore[arg-type]

        def _fast_cancel() -> bool:
            cancelled.set()
            return True

        q_pane.driver.execute_query = _slow_exec  # type: ignore[method-assign]
        q_pane.driver.cancel_query = _fast_cancel  # type: ignore[method-assign]
        try:
            editor.load_text("SELECT 'SLOW_SENTINEL'")
            await pilot.press("f5")
            assert started.wait(timeout=2.0)
            await pilot.pause(0.1)

            assert q_pane.query_one(".btn-run", Button).has_class("hidden")
            assert not q_pane.query_one(".btn-cancel", Button).has_class("hidden")

            await pilot.press("alt+c")
            await pilot.pause(0.3)

            assert cancelled.is_set()
            assert not q_pane.query_one(".btn-run", Button).has_class("hidden")
            assert q_pane.query_one(".btn-cancel", Button).has_class("hidden")
            assert "cancelled" in str(q_pane.query_one(".query-status").render()).lower()

            # Follow-up query works on the same connection
            editor.load_text("SELECT 99 AS ok")
            await pilot.press("f5")
            await pilot.pause(0.3)
            assert q_pane.raw_rows == [(99,)]
        finally:
            q_pane.driver.execute_query = real_exec  # type: ignore[method-assign]
            q_pane.driver.cancel_query = real_cancel  # type: ignore[method-assign]


async def test_export_modal_full_table_and_query_active_set(tmp_path: Path) -> None:
    import json

    from textual.widgets import Select

    app, _ = _make_app(tmp_path)
    async with app.run_test(size=(120, 36)) as pilot:
        await pilot.pause(0.2)
        conn_id = next(iter(app.drivers.keys()))
        await app.open_table_tab(conn_id, "main", "orders", "table", page_size=5)
        await pilot.pause(0.3)

        workspace = app.query_one("#workspace-tabs", TabbedContent)
        tbl_pane = workspace.query_one(TableTabPane)
        await tbl_pane.apply_filter("status = 'paid'")
        await pilot.pause(0.2)
        assert len(tbl_pane.raw_rows) == 5
        assert tbl_pane.total_rows > 5

        # Export ALL matching rows as SQL INSERT (syncs extension & shows target table input)
        sql_path = tmp_path / "orders_paid.csv"
        tbl_pane.open_export()
        await pilot.pause(0.2)
        assert isinstance(app.screen, ExportModal)
        assert app.screen.query_one("#export-scope", Select).value == "all"
        assert app.screen.query_one("#export-table-field").has_class("hidden")

        app.screen.query_one("#export-path-input", Input).value = str(sql_path)
        app.screen.query_one("#export-format", Select).value = "sql"
        await pilot.pause(0.1)
        assert not app.screen.query_one("#export-table-field").has_class("hidden")
        expected_sql_path = sql_path.with_suffix(".sql")
        assert app.screen.query_one("#export-path-input", Input).value == str(expected_sql_path)
        app.screen.query_one("#export-table-input", Input).value = "orders_backup"
        await pilot.click("#btn-export-ok")
        await pilot.pause(0.3)

        sql_lines = [
            line
            for line in expected_sql_path.read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]
        assert len(sql_lines) == tbl_pane.total_rows
        assert sql_lines[0].startswith('INSERT INTO "main"."orders_backup"')

        # Export active result set (Result 2) from QueryTabPane as JSON
        q_pane = workspace.query_one(QueryTabPane)
        workspace.active = q_pane.pane_id
        await pilot.pause(0.1)
        q_pane.query_one(".query-editor", TextArea).load_text(
            "SELECT id FROM customers LIMIT 2; SELECT id, country FROM customers ORDER BY id LIMIT 4;"
        )
        await q_pane.execute_current_query()
        await pilot.pause(0.2)
        q_pane.select_result_set(1)
        await pilot.pause(0.1)

        json_path = tmp_path / "res2.csv"
        q_pane.open_export()
        await pilot.pause(0.2)
        assert isinstance(app.screen, ExportModal)
        app.screen.query_one("#export-path-input", Input).value = str(json_path)
        app.screen.query_one("#export-format", Select).value = "json"
        await pilot.pause(0.1)
        expected_json_path = json_path.with_suffix(".json")
        assert app.screen.query_one("#export-path-input", Input).value == str(expected_json_path)
        await pilot.click("#btn-export-ok")
        await pilot.pause(0.3)

        parsed = json.loads(expected_json_path.read_text(encoding="utf-8"))
        assert len(parsed) == 4
        assert set(parsed[0].keys()) == {"id", "country"}


async def test_autocomplete_join_on_multiline_cte_and_suppression(tmp_path: Path) -> None:
    app, _ = _make_app(tmp_path)
    async with app.run_test(size=(120, 36)) as pilot:
        await pilot.pause(0.4)
        conn_id = next(iter(app.drivers.keys()))
        catalog = app.catalogs[(conn_id, "")]
        assert any(
            fk.table == "orders" and fk.ref_table == "customers"
            for fk in catalog.foreign_keys
        )

        q_pane = app.query_one("#workspace-tabs", TabbedContent).query_one(QueryTabPane)
        editor = q_pane.query_one(".query-editor", TextArea)
        popup = q_pane.query_one(".sql-autocomplete", OptionList)
        editor.focus()

        # JOIN ... ON auto-suggests FK predicate and Enter inserts it
        join_sql = "SELECT * FROM orders o JOIN customers c ON "
        editor.load_text(join_sql)
        editor.move_cursor((0, len(join_sql) - 1))
        await pilot.press("space")
        await pilot.pause(0.1)
        assert popup.display is True
        assert "c.id = o.customer_id" in str(popup.get_option_at_index(0).prompt)
        await pilot.press("enter")
        await pilot.pause(0.1)
        assert "c.id = o.customer_id" in editor.text

        # Multi-line FROM suggests matching tables
        editor.load_text("SELECT *\nFROM\n  ")
        editor.move_cursor((2, 2))
        await pilot.press("o")
        await pilot.pause(0.1)
        assert popup.display is True
        labels = [str(popup.get_option_at_index(i).prompt) for i in range(popup.option_count)]
        assert any(lbl.startswith("orders [table]") for lbl in labels)
        assert any(lbl.startswith("order_items [table]") for lbl in labels)

        # Comment and string suppress popup
        editor.load_text("SELECT * FROM orders -- ")
        editor.move_cursor((0, len(editor.text)))
        await pilot.press("o")
        await pilot.pause(0.1)
        assert popup.display is False

        editor.load_text("SELECT * FROM orders WHERE status = '")
        editor.move_cursor((0, len(editor.text)))
        await pilot.press("o")
        await pilot.pause(0.1)
        assert popup.display is False

        # CTE name suggested after FROM
        cte_sql = "WITH top_o AS (SELECT id, total FROM orders) SELECT * FROM t"
        editor.load_text(cte_sql)
        editor.move_cursor((0, len(cte_sql)))
        await pilot.press("o")
        await pilot.pause(0.1)
        assert popup.display is True
        assert "top_o [cte]" in str(popup.get_option_at_index(0).prompt)


async def test_connection_modal_ssh_fields_validation_and_keyring(tmp_path: Path) -> None:
    from textual.widgets import Select

    secrets = FakeSecretStore()
    store = ConnectionStore(tmp_path / "connections.json", secrets=secrets)
    app = CarinaApp(store=store)
    async with app.run_test(size=(120, 36)) as pilot:
        await pilot.pause(0.2)
        await pilot.press("ctrl+n")
        await pilot.pause(0.2)
        assert isinstance(app.screen, ConnectionModal)

        app.screen.query_one("#conn-dialect", Select).value = "postgresql"
        await pilot.pause(0.1)
        assert app.screen.query_one("#ssh-fields").has_class("hidden")

        app.screen.query_one("#conn-ssh-enabled", Checkbox).value = True
        await pilot.pause(0.1)
        assert not app.screen.query_one("#ssh-fields").has_class("hidden")

        # Empty SSH host triggers validation error
        app.screen.query_one("#conn-name", Input).value = "prod-ssh"
        app.screen.query_one("#conn-ssh-host", Input).value = ""
        await pilot.click("#btn-conn-save")
        await pilot.pause(0.1)
        assert "SSH host" in str(app.screen.query_one("#conn-status").render())

        # Invalid SSH port triggers validation error
        app.screen.query_one("#conn-ssh-host", Input).value = "bastion.example.com"
        app.screen.query_one("#conn-ssh-port", Input).value = "70000"
        await pilot.click("#btn-conn-save")
        await pilot.pause(0.1)
        assert "1 and 65535" in str(app.screen.query_one("#conn-status").render())

        # Valid SSH profile is stored without plaintext passphrase/password in JSON
        app.screen.query_one("#conn-ssh-port", Input).value = "2222"
        app.screen.query_one("#conn-ssh-user", Input).value = "ubuntu"
        app.screen.query_one("#conn-ssh-key", Input).value = "~/.ssh/id_ed25519"
        app.screen.query_one("#conn-password", Input).value = "db-pw-xyz"
        app.screen.query_one("#conn-save-password", Checkbox).value = True
        app.screen.query_one("#conn-ssh-passphrase", Input).value = "ssh-pw-xyz"
        app.screen.query_one("#conn-save-ssh-passphrase", Checkbox).value = True

        profile = app.screen._build_profile()
        assert profile.uses_ssh_tunnel is True
        assert profile.ssh_port == 2222
        store.upsert(profile)
        assert store.save_secret(profile) is True
        raw_json = store.path.read_text(encoding="utf-8")
        assert "db-pw-xyz" not in raw_json
        assert "ssh-pw-xyz" not in raw_json
        assert secrets.data[f"{profile.id}:ssh"] == "ssh-pw-xyz"


async def test_resizable_sidebar_and_query_editor_persist_in_workspace(tmp_path: Path) -> None:
    from carinasql.ui.splitter import PaneSplitter

    db_path = ensure_demo_db(tmp_path / "demo.db")
    store = ConnectionStore(tmp_path / "connections.json", secrets=FakeSecretStore())
    store.upsert(ConnectionProfile(id="d1", name="demo", dialect="sqlite", file_path=str(db_path)))

    app1 = CarinaApp(store=store)
    async with app1.run_test(size=(120, 36)) as pilot:
        await pilot.pause(0.3)
        await app1.open_query_tab("d1", initial_sql="SELECT 1")
        await pilot.pause(0.2)
        q_pane = app1.query_one("#workspace-tabs", TabbedContent).query_one(QueryTabPane)

        # Keyboard resize: sidebar +4 cols, editor +10%
        await pilot.press("alt+right", "alt+right")
        await pilot.pause(0.1)
        assert app1._sidebar_width == 34

        await pilot.press("ctrl+down", "ctrl+down")
        await pilot.pause(0.1)
        assert q_pane._editor_percent == 50

        # Mouse drag simulation via PaneSplitter callbacks
        sidebar_splitter = app1.query_one("#sidebar-splitter", PaneSplitter)
        sidebar_splitter._on_drag(4)
        sidebar_splitter._on_drag_end()  # type: ignore[misc]
        await pilot.pause(0.1)
        assert app1._sidebar_width == 38

        editor_splitter = q_pane.query_one(".editor-splitter", PaneSplitter)
        editor_splitter._on_drag(3)
        editor_splitter._on_drag_end()  # type: ignore[misc]
        await pilot.pause(0.1)
        assert q_pane._editor_percent > 50
        saved_pct = q_pane._editor_percent

        # Toggling sidebar hides splitter too
        await pilot.press("ctrl+b")
        await pilot.pause(0.1)
        assert sidebar_splitter.has_class("hidden")
        await pilot.press("ctrl+b")
        await pilot.pause(0.1)
        assert not sidebar_splitter.has_class("hidden")

    # Restart restores sidebar_width and query_editor_percent from workspace.json
    app2 = CarinaApp(store=store)
    async with app2.run_test(size=(120, 36)) as pilot:
        await pilot.pause(0.4)
        assert app2._sidebar_width == 38
        assert app2._query_editor_percent == saved_pct
        q_pane2 = app2.query_one("#workspace-tabs", TabbedContent).query_one(QueryTabPane)
        assert q_pane2._editor_percent == saved_pct


async def test_issue7_regressions_ssh_adopt_altd_fk_escape_and_keyring_warning(
    tmp_path: Path,
) -> None:
    from carinasql.db import ColumnInfo, ForeignKeyInfo, TableObject
    from carinasql.db.postgres import PostgresDriver
    from carinasql.ui.modals import DatabasePickerModal
    from carinasql.ui.sidebar_actions import _execute_drop_database

    # 1. Pressing Alt+D while a query is running does not open DatabasePickerModal
    app_pg = CarinaApp(store=ConnectionStore(tmp_path / "pg_c.json", secrets=FakeSecretStore()))

    class _FakeMultiDbDriver(PostgresDriver):
        def __init__(self, db: str, tunnel: object) -> None:
            super().__init__(
                ConnectionProfile(
                    id="pg1",
                    name="pg",
                    dialect="postgresql",
                    host="db.internal",
                    database=db,
                    ssh_enabled=True,
                    ssh_host="bastion.local",
                ),
                tunnel=tunnel,
            )
            self._current_database = db
            self.ddl_log: list[str] = []
            self.closed = False

        def connect(self) -> None:
            pass

        def is_connected(self) -> bool:
            return not self.closed

        def close(self) -> None:
            self.closed = True
            self._close_owned_tunnel()

        def list_databases(self) -> list[str]:
            return ["analytics", "main_db"]

        def list_schemas(self) -> list[str]:
            return ["public"]

        def list_objects(self, schema: str) -> list[TableObject]:
            return []

        def list_all_columns(self, schema: str) -> dict[str, list[str]]:
            return {}

        def list_all_foreign_keys(self, schema: str) -> dict[str, list[ForeignKeyInfo]]:
            return {}

        def execute_ddl(self, sql: str, *, autocommit: bool = False) -> None:
            assert self._tunnel is not None and self._tunnel.is_running
            self.ddl_log.append(sql)

    class _Tunnel:
        def __init__(self) -> None:
            self.is_running = True
            self.close_calls = 0

        @property
        def local_address(self) -> tuple[str, int]:
            return ("127.0.0.1", 45000)

        def close(self) -> None:
            self.is_running = False
            self.close_calls += 1

    tunnel = _Tunnel()
    d_main = _FakeMultiDbDriver("main_db", tunnel)
    d_main._owns_tunnel = True
    d_sib = _FakeMultiDbDriver("analytics", tunnel)

    async with app_pg.run_test(size=(120, 36)) as pilot:
        await pilot.pause(0.2)
        app_pg.profiles["pg1"] = d_main.profile
        app_pg.drivers["pg1"] = d_main
        app_pg.db_drivers[("pg1", "main_db")] = d_main
        app_pg.db_drivers[("pg1", "analytics")] = d_sib
        app_pg.server_databases["pg1"] = ["analytics", "main_db"]

        await app_pg.open_query_tab("pg1", database="main_db")
        await pilot.pause(0.2)
        q_pane = app_pg.query_one("#workspace-tabs", TabbedContent).query_one(QueryTabPane)
        q_pane._query_running = True
        await pilot.press("alt+d")
        await pilot.pause(0.1)
        assert not isinstance(app_pg.screen, DatabasePickerModal)
        q_pane._query_running = False

        # 2. Dropping the primary PG DB transfers SSH tunnel ownership to the surviving sibling
        await _execute_drop_database(app_pg, "pg1", "main_db", 'DROP DATABASE "main_db"')
        await pilot.pause(0.1)
        assert tunnel.is_running is True
        assert tunnel.close_calls == 0
        assert d_sib._owns_tunnel is True
        assert d_sib.ddl_log == ['DROP DATABASE "main_db"']

    # 3. MySQL FK navigation escapes backslashes in target WHERE clause
    app_my, _ = _make_app(tmp_path)
    async with app_my.run_test(size=(120, 36)) as pilot:
        await pilot.pause(0.2)
        conn_id = next(iter(app_my.drivers.keys()))
        opened: list[tuple[str, str, str, str, str]] = []
        await app_my.open_table_tab(conn_id, "main", "orders", "table")
        await pilot.pause(0.3)
        pane = app_my.query_one("#workspace-tabs", TabbedContent).query_one(TableTabPane)
        pane.driver.dialect = "mysql"  # type: ignore[misc]
        pane.columns = ["code"]
        pane.raw_rows = [("C:\\dept\\a",)]
        pane.columns_meta = [ColumnInfo("code", "varchar(50)", False, None, True)]
        pane.foreign_keys_meta = [
            ForeignKeyInfo("code", "departments", "code", "RESTRICT", "RESTRICT", "main")
        ]
        pane._on_open_table = lambda *args: opened.append(args)
        pane.query_one(".data-grid", DataTable).move_cursor(row=0, column=0)
        await pane.action_follow_fk()
        assert opened == [(conn_id, "", "main", "departments", "`code` = 'C:\\\\dept\\\\a'")]
        pane.driver.dialect = "sqlite"  # type: ignore[misc]

    # 4. Warning notification fires when OS keyring is unavailable for SSH passphrase only
    class _UnavailableSecrets(FakeSecretStore):
        def set_password(self, profile_id: str, password: str) -> bool:
            return False

    app_warn = CarinaApp(
        store=ConnectionStore(tmp_path / "warn_c.json", secrets=_UnavailableSecrets())
    )
    notices: list[str] = []
    async with app_warn.run_test(size=(120, 36)) as pilot:
        await pilot.pause(0.2)
        app_warn.notify = lambda msg, **_: notices.append(str(msg))  # type: ignore[method-assign]
        ssh_only_profile = ConnectionProfile(
            name="sq",
            dialect="postgresql",
            host="db.internal",
            username="u",
            password="",
            save_password=False,
            ssh_enabled=True,
            ssh_host="bastion.local",
            ssh_passphrase="secret-ssh-pass",
            save_ssh_passphrase=True,
        )
        fake_drv = _FakeMultiDbDriver("postgres", tunnel)
        with patch("carinasql.ui.app.create_driver", return_value=fake_drv):
            assert await app_warn.connect_profile(ssh_only_profile, persist=True, refresh=False)
        assert any("OS keyring unavailable" in n for n in notices)


async def test_read_only_mode_env_tags_and_query_row_limit_export(tmp_path: Path) -> None:
    db_path = ensure_demo_db(tmp_path / "issue9.db")
    cfg_path = tmp_path / "connections.json"
    store = ConnectionStore(cfg_path, secrets=FakeSecretStore())
    ws = WorkspaceStore(tmp_path / "workspace.json")

    app = CarinaApp(store=store, workspace_store=ws)
    notices: list[str] = []
    async with app.run_test(size=(120, 36)) as pilot:
        await pilot.pause(0.2)
        app.notify = lambda msg, **_: notices.append(str(msg))  # type: ignore[method-assign]

        # 1. Create a production + read-only SQLite connection through ConnectionModal
        await pilot.press("ctrl+n")
        await pilot.pause(0.2)
        assert isinstance(app.screen, ConnectionModal)
        app.screen.query_one("#conn-name", Input).value = "prod-db"
        app.screen.query_one("#conn-file", Input).value = str(db_path)
        app.screen.query_one("#conn-environment", Select).value = "production"
        app.screen.query_one("#conn-read-only", Checkbox).value = True
        await pilot.click("#btn-conn-save")
        await pilot.pause(0.4)

        saved = store.load()
        assert len(saved) == 1
        assert saved[0].read_only is True
        assert saved[0].environment == "production"
        conn_id = saved[0].id

        # 2. Sidebar connection label shows [PROD] and [RO]
        tree = app.query_one("#schema-tree", Tree)
        conn_node = _find_tree_node(tree, kind="connection")
        assert conn_node is not None
        assert conn_node.data.connection_id == conn_id
        conn_text = str(conn_node.label)
        assert "[PROD]" in conn_text
        assert "[RO]" in conn_text

        # 3. Table tab disables mutating buttons, displays badge, and blocks edits/inserts
        await app.open_table_tab(conn_id, "main", "customers", "table")
        await pilot.pause(0.3)
        workspace = app.query_one("#workspace-tabs", TabbedContent)
        t_pane = workspace.query_one(TableTabPane)
        badge = t_pane.query_one(".conn-env-badge", Static)
        assert not badge.has_class("hidden")
        assert "[PROD]" in str(badge.render())
        assert "[RO]" in str(badge.render())
        for selector in (".btn-insert", ".btn-duplicate", ".btn-edit", ".btn-delete"):
            assert t_pane.query_one(selector, Button).disabled is True
        t_pane.open_edit_selected_cell()
        t_pane.open_insert_row()
        t_pane.open_duplicate_selected_row()
        assert not isinstance(app.screen, (EditCellModal, InsertRowModal))
        assert any("read-only" in n.lower() for n in notices)

        # 4. Sidebar object action menu hides mutating DDL actions when read-only
        tbl_node = _find_tree_node(tree, kind="object", name="customers")
        assert tbl_node is not None
        tree.focus()
        tree.move_cursor(tbl_node, animate=False)
        await pilot.pause(0.1)
        await pilot.press("a")
        await pilot.pause(0.15)
        assert isinstance(app.screen, ObjectActionsModal)
        opt_list = app.screen.query_one("#actions-list", OptionList)
        labels = [str(opt_list.get_option_at_index(i).prompt) for i in range(opt_list.option_count)]
        assert "Open Data" in labels
        assert "Rename Table..." not in labels
        assert "Truncate Table..." not in labels
        assert "Drop Table..." not in labels
        await pilot.press("escape")
        await pilot.pause(0.1)

        # 5. Query tab shows env/ro tag, cycles row limit with Alt+L, truncates, and streams export
        await app.open_query_tab(conn_id, database="")
        await pilot.pause(0.25)
        q_pane = workspace.query_one(QueryTabPane)
        conn_label = str(q_pane.query_one(".query-conn-label", Static).render())
        assert "[PROD]" in conn_label
        assert "[RO]" in conn_label
        assert q_pane.query_one(".query-toolbar").has_class("env-prod")
        assert str(q_pane.query_one(".btn-row-limit", Button).label) == "Lim:1k"

        await pilot.press("alt+l")
        await pilot.pause(0.05)
        assert str(q_pane.query_one(".btn-row-limit", Button).label) == "Lim:5k"
        await pilot.press("alt+l")
        await pilot.press("alt+l")
        await pilot.pause(0.05)
        assert str(q_pane.query_one(".btn-row-limit", Button).label) == "Lim:All"

        # Use a small row limit directly to verify truncation UI and full streaming export
        q_pane._row_limit = 5
        q_pane.query_one(".btn-row-limit", Button).label = "Lim:5"
        editor = q_pane.query_one(".query-editor", TextArea)
        editor.load_text("SELECT id, name FROM customers ORDER BY id")
        await pilot.press("f5")
        await pilot.pause(0.3)

        assert len(q_pane.raw_rows) == 5
        status_text = str(q_pane.query_one(".query-status", Static).render())
        assert "5+ rows (limit 5)" in status_text

        export_path = tmp_path / "full_query.csv"
        q_pane.open_export()
        await pilot.pause(0.15)
        assert isinstance(app.screen, ExportModal)
        scope_select = app.screen.query_one("#export-scope", Select)
        assert scope_select.value == "all"
        app.screen.query_one("#export-path-input", Input).value = str(export_path)
        await pilot.click("#btn-export-ok")
        await pilot.pause(0.3)

        lines = export_path.read_text(encoding="utf-8").splitlines()
        # 1 header + all 10 seeded customers (beyond row_limit=5)
        assert len(lines) == 11


async def test_manual_transaction_commit_rollback_guards_and_aborted_ui(tmp_path: Path) -> None:
    from carinasql.db import DatabaseError
    from carinasql.ui.modals import TransactionPromptModal

    app, _ = _make_app(tmp_path)
    async with app.run_test(size=(120, 36)) as pilot:
        await pilot.pause(0.25)
        conn_id = next(iter(app.drivers.keys()))
        workspace = app.query_one("#workspace-tabs", TabbedContent)
        q_pane = workspace.query_one(QueryTabPane)
        editor = q_pane.query_one(".query-editor", TextArea)

        # Default mode is Auto:ON and transaction bar is hidden
        assert str(q_pane.query_one(".btn-autocommit", Button).label) == "Auto:ON"
        assert q_pane.query_one(".txn-bar").has_class("hidden")
        assert q_pane.query_one(".txn-badge").has_class("hidden")

        # Toggle to Manual mode (Alt+T) -> opens dedicated session
        await pilot.press("alt+t")
        await pilot.pause(0.2)
        assert q_pane.is_manual_mode() is True
        assert q_pane.driver is not app.drivers[conn_id]
        assert str(q_pane.query_one(".btn-autocommit", Button).label) == "Manual"
        assert not q_pane.query_one(".txn-bar").has_class("hidden")
        assert q_pane.query_one(".btn-txn-commit", Button).disabled is True
        assert q_pane.query_one(".btn-txn-rollback", Button).disabled is True

        # UPDATE in manual mode shows TXN OPEN badge and stays isolated from primary driver
        editor.load_text("UPDATE customers SET name = 'Rollback Me' WHERE id = 1")
        await pilot.press("f5")
        await pilot.pause(0.25)
        assert q_pane.has_open_transaction() is True
        assert not q_pane.query_one(".txn-badge").has_class("hidden")
        assert "TXN OPEN" in str(q_pane.query_one(".txn-badge", Static).render())
        assert q_pane.query_one(".btn-txn-commit", Button).disabled is False
        assert q_pane.query_one(".btn-txn-rollback", Button).disabled is False
        assert app.drivers[conn_id].execute_query(
            "SELECT name FROM customers WHERE id = 1"
        ).rows == [("An Nguyen",)]

        # Alt+R rolls back leaving DB unchanged
        await pilot.press("alt+r")
        await pilot.pause(0.25)
        assert q_pane.has_open_transaction() is False
        assert q_pane.query_one(".txn-badge").has_class("hidden")
        assert app.drivers[conn_id].execute_query(
            "SELECT name FROM customers WHERE id = 1"
        ).rows == [("An Nguyen",)]

        # UPDATE + Alt+M commits and persists change
        editor.load_text("UPDATE customers SET name = 'Saved Manual' WHERE id = 1")
        await pilot.press("f5")
        await pilot.pause(0.25)
        await pilot.press("alt+m")
        await pilot.pause(0.25)
        assert q_pane.has_open_transaction() is False
        assert app.drivers[conn_id].execute_query(
            "SELECT name FROM customers WHERE id = 1"
        ).rows == [("Saved Manual",)]

        # Toggling Manual -> Auto:ON with open transaction opens TransactionPromptModal
        editor.load_text("UPDATE customers SET name = 'Auto Guard' WHERE id = 1")
        await pilot.press("f5")
        await pilot.pause(0.25)
        await pilot.press("alt+t")
        await pilot.pause(0.15)
        assert isinstance(app.screen, TransactionPromptModal)
        await pilot.click("#btn-txn-cancel")
        await pilot.pause(0.1)
        assert q_pane.is_manual_mode() is True
        assert q_pane.has_open_transaction() is True

        # Ctrl+W close-tab guard: Cancel keeps tab, Rollback & Close reverts and closes
        await pilot.press("ctrl+w")
        await pilot.pause(0.15)
        assert isinstance(app.screen, TransactionPromptModal)
        await pilot.click("#btn-txn-cancel")
        await pilot.pause(0.1)
        assert q_pane.pane_id in app._tab_order

        await pilot.press("ctrl+w")
        await pilot.pause(0.15)
        assert isinstance(app.screen, TransactionPromptModal)
        await pilot.click("#btn-txn-rollback")
        await pilot.pause(0.25)
        assert q_pane.pane_id not in app._tab_order
        assert app.drivers[conn_id].execute_query(
            "SELECT name FROM customers WHERE id = 1"
        ).rows == [("Saved Manual",)]

        # Open a new query tab, commit via Ctrl+W -> Commit & Close
        q2_id = await app.open_query_tab(conn_id)
        assert q2_id is not None
        await pilot.pause(0.2)
        q2 = workspace.get_pane(q2_id)
        assert isinstance(q2, QueryTabPane)
        await pilot.press("alt+t")
        await pilot.pause(0.2)
        q2.query_one(".query-editor", TextArea).load_text(
            "UPDATE customers SET name = 'Commit On Close' WHERE id = 1"
        )
        await pilot.press("f5")
        await pilot.pause(0.25)
        await pilot.press("ctrl+w")
        await pilot.pause(0.15)
        assert isinstance(app.screen, TransactionPromptModal)
        await pilot.click("#btn-txn-commit")
        await pilot.pause(0.25)
        assert q2_id not in app._tab_order
        assert app.drivers[conn_id].execute_query(
            "SELECT name FROM customers WHERE id = 1"
        ).rows == [("Commit On Close",)]

        # Disconnect confirmation guard when transaction is open
        q3_id = await app.open_query_tab(conn_id)
        assert q3_id is not None
        await pilot.pause(0.2)
        q3 = workspace.get_pane(q3_id)
        assert isinstance(q3, QueryTabPane)
        await pilot.press("alt+t")
        await pilot.pause(0.2)
        q3.query_one(".query-editor", TextArea).load_text(
            "UPDATE customers SET name = 'Disc Guard' WHERE id = 1"
        )
        await pilot.press("f5")
        await pilot.pause(0.25)
        app.request_disconnect_connection(conn_id)
        await pilot.pause(0.15)
        assert isinstance(app.screen, TransactionPromptModal)
        await pilot.click("#btn-txn-cancel")
        await pilot.pause(0.1)
        assert conn_id in app.drivers

        # Simulated aborted transaction (PostgreSQL INERROR): Commit disabled, Rollback enabled
        state_holder = {"state": "aborted"}

        def _fake_state() -> str:
            return state_holder["state"]

        def _fail_exec(sql: str, **kwargs: object):
            raise DatabaseError(
                "current transaction is aborted\n"
                "Transaction is aborted — run ROLLBACK (Alt+R or Rollback) to recover."
            )

        q3.driver.transaction_state = _fake_state  # type: ignore[method-assign]
        q3.driver.execute_query = _fail_exec  # type: ignore[method-assign]
        q3.query_one(".query-editor", TextArea).load_text("SELECT 1/0")
        await pilot.press("f5")
        await pilot.pause(0.25)
        assert "TXN ABORTED" in str(q3.query_one(".txn-badge", Static).render())
        assert q3.query_one(".txn-bar").has_class("txn-aborted")
        assert q3.query_one(".btn-txn-commit", Button).disabled is True
        assert q3.query_one(".btn-txn-rollback", Button).disabled is False

        # Close-tab modal while aborted hides Commit button
        await pilot.press("ctrl+w")
        await pilot.pause(0.15)
        assert isinstance(app.screen, TransactionPromptModal)
        assert len(app.screen.query("#btn-txn-commit")) == 0
        assert len(app.screen.query("#btn-txn-rollback")) == 1
        def _fake_rollback() -> None:
            state_holder["state"] = "idle"

        q3.driver.rollback_transaction = _fake_rollback  # type: ignore[method-assign]
        await pilot.click("#btn-txn-rollback")
        await pilot.pause(0.25)
        assert state_holder["state"] == "idle"
        assert q3_id not in app._tab_order


async def test_extended_objects_sidebar_ddl_modal_and_sessions_modal(tmp_path: Path) -> None:
    from textual.widgets import DataTable

    from carinasql.db import SchemaObject, SessionInfo
    from carinasql.ui.modals import ObjectDdlModal, QuickJumpModal, SessionsModal

    app, _ = _make_app(tmp_path)
    async with app.run_test(size=(120, 36)) as pilot:
        await pilot.pause(0.25)
        conn_id = next(iter(app.drivers.keys()))
        driver = app.drivers[conn_id]
        profile = app.profiles[conn_id]

        # Stub extended objects and sessions on the live driver
        ext_items = [
            SchemaObject(schema="main", name="mv_summary", object_type="materialized_view"),
            SchemaObject(
                schema="main",
                name="calc",
                object_type="function",
                signature="a integer",
                specific_name="101",
            ),
            SchemaObject(
                schema="main",
                name="calc",
                object_type="function",
                signature="a text",
                specific_name="102",
            ),
            SchemaObject(
                schema="main",
                name="trg_touch",
                object_type="trigger",
                table_name="customers",
                specific_name="201",
            ),
        ]
        driver.list_extended_objects = lambda schema: ext_items if schema == "main" else []  # type: ignore[method-assign]
        driver.get_object_ddl = lambda obj: f"CREATE {obj.object_type.upper()} {obj.name} ({obj.signature});"  # type: ignore[method-assign]

        # Force sidebar refresh and inspect extended groups (collapsed by default)
        await app.refresh_sidebar()
        await pilot.pause(0.2)
        tree = app.query_one("#schema-tree", Tree)
        conn_node = tree.root.children[0]
        schema_node = conn_node.children[0]
        group_labels = [str(c.label) for c in schema_node.children]
        assert "Tables (4)" in group_labels
        assert "Views (1)" in group_labels
        assert "Mat Views (1)" in group_labels
        assert "Functions (2)" in group_labels
        assert "Triggers (1)" in group_labels
        assert not any(label.startswith("Procedures") for label in group_labels)
        assert not any(label.startswith("Sequences") for label in group_labels)

        fn_group = next(c for c in schema_node.children if str(c.label) == "Functions (2)")
        assert fn_group.is_expanded is False
        assert [str(c.label) for c in fn_group.children] == ["calc(a integer)", "calc(a text)"]

        # Quick-jump stays scoped to tables/views only
        await pilot.press("ctrl+k")
        await pilot.pause(0.15)
        assert isinstance(app.screen, QuickJumpModal)
        jump_list = app.screen.query_one("#jump-list", OptionList)
        jump_labels = [
            str(jump_list.get_option_at_index(i).prompt) for i in range(jump_list.option_count)
        ]
        assert not any("mv_summary" in lbl or "calc" in lbl or "trg_touch" in lbl for lbl in jump_labels)
        await pilot.press("escape")
        await pilot.pause(0.1)

        # Selecting an extended object opens ObjectDdlModal; Open in SQL creates a query tab
        await app.open_object_ddl(conn_id, ext_items[0])
        await pilot.pause(0.15)
        assert isinstance(app.screen, ObjectDdlModal)
        assert "mv_summary" in app.screen.query_one("#object-ddl-text", TextArea).text
        await pilot.click("#btn-ddl-query")
        await pilot.pause(0.2)
        workspace = app.query_one("#workspace-tabs", TabbedContent)
        active_pane = workspace.get_pane(workspace.active)
        assert isinstance(active_pane, QueryTabPane)
        assert "mv_summary" in active_pane.current_sql()

        # SQLite connection action menu hides Active Sessions
        tree.focus()
        tree.move_cursor(conn_node, animate=False)
        await pilot.pause(0.1)
        await pilot.press("a")
        await pilot.pause(0.15)
        assert isinstance(app.screen, ObjectActionsModal)
        act_list = app.screen.query_one("#actions-list", OptionList)
        act_labels = [str(act_list.get_option_at_index(i).prompt) for i in range(act_list.option_count)]
        assert "Active Sessions..." not in act_labels
        await pilot.press("escape")
        await pilot.pause(0.1)

        # Simulate PostgreSQL driver with Active Sessions
        profile.dialect = "postgresql"
        driver.dialect = "postgresql"
        driver.supports_sessions = True
        cancelled: list[tuple[int, bool]] = []
        session_rows = [
            SessionInfo(
                pid=101,
                user="app",
                database="shop",
                state="active",
                duration="00:00:12",
                query="SELECT pg_sleep(30)",
                client_addr="10.0.0.5",
                is_current=False,
            ),
            SessionInfo(
                pid=102,
                user="app",
                database="shop",
                state="active",
                duration="00:00:00",
                query="SELECT * FROM pg_stat_activity",
                client_addr="10.0.0.6",
                is_current=True,
            ),
        ]

        def _fake_list_sessions() -> list[SessionInfo]:
            return list(session_rows)

        def _fake_cancel(pid: int, *, terminate: bool = False) -> str:
            cancelled.append((pid, terminate))
            return f"{'Terminated' if terminate else 'Cancelled'} {pid}"

        driver.list_sessions = _fake_list_sessions  # type: ignore[method-assign]
        driver.cancel_session = _fake_cancel  # type: ignore[method-assign]

        # Open via connection action menu
        await pilot.press("a")
        await pilot.pause(0.15)
        assert isinstance(app.screen, ObjectActionsModal)
        act_list = app.screen.query_one("#actions-list", OptionList)
        act_labels = [str(act_list.get_option_at_index(i).prompt) for i in range(act_list.option_count)]
        assert "Active Sessions..." in act_labels
        sess_idx = act_labels.index("Active Sessions...")
        act_list.highlighted = sess_idx
        await pilot.click("#btn-actions-ok")
        await pilot.pause(0.25)

        assert isinstance(app.screen, SessionsModal)
        tbl = app.screen.query_one("#sessions-table", DataTable)
        assert tbl.row_count == 2
        assert "pg_sleep(30)" in str(app.screen.query_one("#session-query-preview", Static).render())

        # Cancel Query on non-current session goes through ConfirmSqlModal
        await pilot.press("c")
        await pilot.pause(0.15)
        assert isinstance(app.screen, ConfirmSqlModal)
        await pilot.click("#btn-confirm-ok")
        await pilot.pause(0.25)
        assert isinstance(app.screen, SessionsModal)
        assert cancelled == [(101, False)]

        # Kill Session on non-current session goes through ConfirmSqlModal
        await pilot.press("k")
        await pilot.pause(0.15)
        assert isinstance(app.screen, ConfirmSqlModal)
        await pilot.click("#btn-confirm-ok")
        await pilot.pause(0.25)
        assert cancelled == [(101, False), (101, True)]

        # Selecting current session blocks self-cancel
        tbl.move_cursor(row=1, animate=False)
        await pilot.pause(0.1)
        await pilot.press("c")
        await pilot.pause(0.15)
        assert isinstance(app.screen, SessionsModal)
        assert cancelled == [(101, False), (101, True)]
        assert "Cannot cancel" in str(app.screen.query_one("#sessions-status", Static).render())
        await pilot.press("escape")
        await pilot.pause(0.1)

        # Read-only mode hides Cancel/Kill buttons and blocks c/k keys
        profile.read_only = True
        app.open_sessions_modal(conn_id)
        await pilot.pause(0.25)
        assert isinstance(app.screen, SessionsModal)
        assert len(app.screen.query("#btn-sessions-cancel")) == 0
        assert len(app.screen.query("#btn-sessions-kill")) == 0
        await pilot.press("c")
        await pilot.pause(0.1)
        assert isinstance(app.screen, SessionsModal)
        assert "read-only" in str(app.screen.query_one("#sessions-status", Static).render()).lower()
        assert cancelled == [(101, False), (101, True)]


async def test_csv_import_modal_from_table_tab_and_sidebar(tmp_path: Path) -> None:
    db_path = ensure_demo_db(tmp_path / "demo.db")
    profile = ConnectionProfile(name="demo", dialect="sqlite", file_path=str(db_path))
    csv_ok = tmp_path / "new_customers.csv"
    csv_ok.write_text(
        "name,email,country,created_at\n"
        "Zoe Import,zoe@example.com,VN,2026-12-01\n"
        "Max Import,max@example.com,US,2026-12-02\n",
        encoding="utf-8",
    )
    csv_bad = tmp_path / "bad_customers.csv"
    csv_bad.write_text(
        "name,email,country,created_at\n"
        "Dup One,dup@example.com,VN,2026-12-01\n"
        "Dup Two,zoe@example.com,US,2026-12-02\n",
        encoding="utf-8",
    )

    app = CarinaApp(initial_profile=profile, store=ConnectionStore(tmp_path / "conns.json"))
    async with app.run_test(size=(120, 36)) as pilot:
        await pilot.pause(0.25)
        conn_id = profile.id
        await app.open_table_tab(conn_id, "main", "customers", "table")
        await pilot.pause(0.25)
        tabs = app.query_one("#workspace-tabs", TabbedContent)
        pane = tabs.get_pane(tabs.active)
        assert isinstance(pane, TableTabPane)
        before_rows = pane.total_rows

        # Open CSV import modal via button
        await pilot.click(".btn-import")
        await pilot.pause(0.15)
        assert isinstance(app.screen, CsvImportModal)
        app.screen.query_one("#csv-path-input", Input).value = str(csv_ok)
        await pilot.click("#btn-csv-load")
        await pilot.pause(0.25)
        assert app.screen.query_one("#csv-preview-table", DataTable).row_count == 2
        assert app.screen.query_one("#btn-csv-ok", Button).disabled is False
        await pilot.click("#btn-csv-ok")
        await pilot.pause(0.3)

        assert not isinstance(app.screen, CsvImportModal)
        assert pane.total_rows == before_rows + 2

        # Constraint failure rolls back and keeps modal open with error
        pane.open_import_csv()
        await pilot.pause(0.15)
        assert isinstance(app.screen, CsvImportModal)
        app.screen.query_one("#csv-path-input", Input).value = str(csv_bad)
        await pilot.click("#btn-csv-load")
        await pilot.pause(0.25)
        await pilot.click("#btn-csv-ok")
        await pilot.pause(0.3)
        assert isinstance(app.screen, CsvImportModal)
        err_text = str(app.screen.query_one("#csv-import-status", Static).render())
        assert "Batch" in err_text or "UNIQUE" in err_text
        assert pane.total_rows == before_rows + 2
        await pilot.press("escape")
        await pilot.pause(0.1)

        # Disabled on views
        await app.open_table_tab(conn_id, "main", "customer_order_summary", "view")
        await pilot.pause(0.25)
        view_pane = tabs.get_pane(tabs.active)
        assert isinstance(view_pane, TableTabPane)
        assert view_pane.query_one(".btn-import", Button).disabled is True

        # Disabled in read-only mode and hidden from sidebar actions
        profile.read_only = True
        await app.open_table_tab(conn_id, "main", "orders", "table")
        await pilot.pause(0.2)
        ro_pane = tabs.get_pane(tabs.active)
        assert isinstance(ro_pane, TableTabPane)
        assert ro_pane.query_one(".btn-import", Button).disabled is True

        from carinasql.ui.sidebar import SidebarTarget
        from carinasql.ui.sidebar_actions import _build_sidebar_actions, _filter_readonly

        tbl_target = SidebarTarget(
            kind="object",
            connection_id=conn_id,
            schema="main",
            name="customers",
            object_type="table",
        )
        _, _, tbl_actions = _build_sidebar_actions(tbl_target, profile)
        filtered = _filter_readonly(tbl_actions, profile)
        assert "import_csv" in {a.action_id for a in tbl_actions}
        assert "import_csv" not in {a.action_id for a in filtered}


async def test_streaming_sql_script_runner_in_query_tab_and_cancel(tmp_path: Path) -> None:
    import threading
    import time as time_mod

    from carinasql.db import QueryCancelledError
    from carinasql.ui.sidebar import SidebarTarget
    from carinasql.ui.sidebar_actions import _build_sidebar_actions, _filter_readonly

    db_path = ensure_demo_db(tmp_path / "script_demo.db")
    profile = ConnectionProfile(name="demo", dialect="sqlite", file_path=str(db_path))
    script_ok = tmp_path / "seed.sql"
    script_ok.write_text(
        "CREATE TABLE script_items (id INTEGER PRIMARY KEY, label TEXT);\n"
        "INSERT INTO script_items VALUES (1, 'one');\n"
        "INSERT INTO script_items VALUES (2, 'two');\n",
        encoding="utf-8",
    )
    script_bad = tmp_path / "bad.sql"
    script_bad.write_text(
        "INSERT INTO script_items VALUES (3, 'three');\n"
        "INSERT INTO missing_tbl VALUES (99);\n",
        encoding="utf-8",
    )

    app = CarinaApp(initial_profile=profile, store=ConnectionStore(tmp_path / "conns.json"))
    async with app.run_test(size=(120, 36)) as pilot:
        await pilot.pause(0.25)
        tabs = app.query_one("#workspace-tabs", TabbedContent)
        q_pane = tabs.get_pane(tabs.active)
        assert isinstance(q_pane, QueryTabPane)
        editor = q_pane.query_one(".query-editor", TextArea)
        editor.load_text("SELECT 'keep me';")

        # Run valid streaming script from disk
        q_pane.action_run_sql_script()
        await pilot.pause(0.15)
        assert isinstance(app.screen, RunScriptModal)
        app.screen.query_one("#script-path-input", Input).value = str(script_ok)
        await pilot.click("#btn-script-ok")
        await pilot.pause(0.4)

        assert editor.text == "SELECT 'keep me';"
        status_text = str(q_pane.query_one(".query-status", Static).render())
        assert "3 statements" in status_text
        # Sidebar refreshed with newly created table
        assert any(
            o.name == "script_items"
            for o in app.schema_objects.get((profile.id, ""), {}).get("main", [])
        )

        # Failing script reports statement index and rolls back
        q_pane.action_run_sql_script()
        await pilot.pause(0.15)
        assert isinstance(app.screen, RunScriptModal)
        app.screen.query_one("#script-path-input", Input).value = str(script_bad)
        await pilot.click("#btn-script-ok")
        await pilot.pause(0.35)
        err_text = str(q_pane.query_one(".query-error", Static).render())
        assert "Statement #2" in err_text
        assert q_pane.driver.fetch_page("main", "script_items").total_rows == 2

        # Alt+C cancels an in-flight script execution
        cancel_event = threading.Event()
        orig_exec = q_pane._shared_driver.execute_script_file
        orig_cancel = q_pane._shared_driver.cancel_query

        def _slow_script(*args, **kwargs):
            for _ in range(50):
                if cancel_event.is_set():
                    raise QueryCancelledError("cancelled")
                time_mod.sleep(0.02)
            return orig_exec(*args, **kwargs)

        def _fake_cancel():
            cancel_event.set()
            return orig_cancel()

        q_pane._shared_driver.execute_script_file = _slow_script  # type: ignore[method-assign]
        q_pane._shared_driver.cancel_query = _fake_cancel  # type: ignore[method-assign]
        try:
            q_pane.action_run_sql_script()
            await pilot.pause(0.15)
            assert isinstance(app.screen, RunScriptModal)
            app.screen.query_one("#script-path-input", Input).value = str(script_ok)
            await pilot.click("#btn-script-ok")
            await pilot.pause(0.1)
            await pilot.press("alt+c")
            await pilot.pause(0.25)
            assert cancel_event.is_set()
            assert "cancelled" in str(q_pane.query_one(".query-status", Static).render()).lower()
        finally:
            q_pane._shared_driver.execute_script_file = orig_exec  # type: ignore[method-assign]
            q_pane._shared_driver.cancel_query = orig_cancel  # type: ignore[method-assign]

        # Read-only hides Run SQL Script... in sidebar action menu
        ro_profile = ConnectionProfile(
            name="demo-ro", dialect="sqlite", file_path=str(db_path), read_only=True
        )
        conn_target = SidebarTarget(
            kind="connection",
            connection_id=profile.id,
            connected=True,
        )
        _, _, conn_actions = _build_sidebar_actions(conn_target, ro_profile)
        filtered = _filter_readonly(conn_actions, ro_profile)
        assert "run_sql_script" in {a.action_id for a in conn_actions}
        assert "run_sql_script" not in {a.action_id for a in filtered}


async def test_table_designer_create_and_alter_table_and_readonly(tmp_path: Path) -> None:
    from carinasql.ui.sidebar import SidebarTarget
    from carinasql.ui.sidebar_actions import _build_sidebar_actions, _filter_readonly

    db_path = ensure_demo_db(tmp_path / "designer.db")
    profile = ConnectionProfile(name="demo", dialect="sqlite", file_path=str(db_path))
    app = CarinaApp(initial_profile=profile, store=ConnectionStore(tmp_path / "conns.json"))

    async with app.run_test(size=(120, 36)) as pilot:
        await pilot.pause(0.3)
        conn_id = profile.id
        tree = app.query_one("#schema-tree", Tree)
        schema_node = _find_tree_node(tree, kind="schema", schema="main")
        assert schema_node is not None
        tree.focus()
        tree.move_cursor(schema_node, animate=False)
        await pilot.pause(0.1)

        # Open Create Table... from schema action menu
        await pilot.press("a")
        await pilot.pause(0.15)
        assert isinstance(app.screen, ObjectActionsModal)
        app.screen.query_one("#actions-filter", Input).value = "create table"
        await pilot.pause(0.1)
        await pilot.press("enter")
        await pilot.pause(0.2)
        assert isinstance(app.screen, TableDesignerModal)

        app.screen.query_one("#td-table-name", Input).value = "notes"
        # Column 1: id INTEGER PRIMARY KEY
        app.screen.query_one("#td-col-name", Input).value = "id"
        app.screen.query_one("#td-col-type", Input).value = "INTEGER"
        app.screen.query_one("#td-col-nullable", Checkbox).value = False
        app.screen.query_one("#td-col-pk", Checkbox).value = True
        await pilot.click("#btn-td-add-col")
        await pilot.pause(0.1)
        # Column 2: customer_id INTEGER NOT NULL
        app.screen.query_one("#td-col-name", Input).value = "customer_id"
        app.screen.query_one("#td-col-type", Input).value = "INTEGER"
        app.screen.query_one("#td-col-nullable", Checkbox).value = False
        await pilot.click("#btn-td-add-col")
        await pilot.pause(0.1)
        # Column 3: body TEXT DEFAULT ''
        app.screen.query_one("#td-col-name", Input).value = "body"
        app.screen.query_one("#td-col-type", Input).value = "TEXT"
        app.screen.query_one("#td-col-default", Input).value = "''"
        app.screen.query_one("#td-col-nullable", Checkbox).value = True
        await pilot.click("#btn-td-add-col")
        await pilot.pause(0.1)

        # Switch to Indexes tab and add an index
        await pilot.click("#--content-tab-td-tab-indexes")
        await pilot.pause(0.15)
        app.screen.query_one("#td-idx-name", Input).value = "idx_notes_cust"
        app.screen.query_one("#td-idx-cols", Input).value = "customer_id"
        await pilot.click("#btn-td-add-idx")
        await pilot.pause(0.1)

        # Switch to Foreign Keys tab and add FK to customers(id)
        await pilot.click("#--content-tab-td-tab-fks")
        await pilot.pause(0.15)
        app.screen.query_one("#td-fk-col", Input).value = "customer_id"
        app.screen.query_one("#td-fk-ref-table", Input).value = "customers"
        app.screen.query_one("#td-fk-ref-col", Input).value = "id"
        await pilot.click("#btn-td-add-fk")
        await pilot.pause(0.1)

        preview_text = str(app.screen.query_one("#td-sql-preview", Static).render())
        assert 'CREATE TABLE "main"."notes"' in preview_text
        assert 'CREATE INDEX "main"."idx_notes_cust" ON "notes" ("customer_id")' in preview_text
        assert app.screen.query_one("#btn-td-ok", Button).disabled is False

        await pilot.click("#btn-td-ok")
        await pilot.pause(0.15)
        assert isinstance(app.screen, ConfirmSqlModal)
        await pilot.click("#btn-confirm-ok")
        await pilot.pause(0.35)

        assert _find_tree_node(tree, kind="object", name="notes", schema="main") is not None
        catalog = app.catalogs[(conn_id, "")]
        assert "notes" in catalog.tables
        assert catalog.tables["notes"] == ["id", "customer_id", "body"]

        # Open notes in a TableTabPane and set sort_col='body' to verify rename remapping
        await app.open_table_tab(conn_id, "main", "notes", "table")
        await pilot.pause(0.25)
        tabs = app.query_one("#workspace-tabs", TabbedContent)
        notes_pane = tabs.get_pane(tabs.active)
        assert isinstance(notes_pane, TableTabPane)
        notes_pane.sort_col = "body"

        # Open Alter Table... from sidebar
        notes_node = _find_tree_node(tree, kind="object", name="notes", schema="main")
        assert notes_node is not None
        tree.focus()
        tree.move_cursor(notes_node, animate=False)
        await pilot.pause(0.1)
        await pilot.press("a")
        await pilot.pause(0.15)
        assert isinstance(app.screen, ObjectActionsModal)
        app.screen.query_one("#actions-filter", Input).value = "alter table"
        await pilot.pause(0.1)
        await pilot.press("enter")
        await pilot.pause(0.25)
        assert isinstance(app.screen, TableDesignerModal)

        # Verify SQLite FK tab shows unsupported notice and omits FK buttons
        await pilot.click("#--content-tab-td-tab-fks")
        await pilot.pause(0.15)
        assert len(app.screen.query("#td-fk-unsupported")) == 1
        assert len(app.screen.query("#btn-td-add-fk")) == 0
        assert len(app.screen.query("#btn-td-del-fk")) == 0

        # Add column 'tag' and rename 'body' -> 'content'
        await pilot.click("#--content-tab-td-tab-columns")
        await pilot.pause(0.15)
        app.screen.query_one("#td-col-name", Input).value = "tag"
        app.screen.query_one("#td-col-type", Input).value = "TEXT"
        await pilot.click("#btn-td-add-col")
        await pilot.pause(0.1)

        cols_tbl = app.screen.query_one("#td-cols-table", DataTable)
        cols_tbl.move_cursor(row=2, animate=False)
        await pilot.pause(0.05)
        app.screen.query_one("#td-col-name", Input).value = "content"
        await pilot.click("#btn-td-rename-col")
        await pilot.pause(0.1)

        # Drop old index and add new index
        await pilot.click("#--content-tab-td-tab-indexes")
        await pilot.pause(0.15)
        idx_tbl = app.screen.query_one("#td-idx-table", DataTable)
        idx_tbl.move_cursor(row=0, animate=False)
        await pilot.pause(0.05)
        await pilot.click("#btn-td-del-idx")
        await pilot.pause(0.1)
        app.screen.query_one("#td-idx-name", Input).value = "idx_notes_tag"
        app.screen.query_one("#td-idx-cols", Input).value = "tag"
        await pilot.click("#btn-td-add-idx")
        await pilot.pause(0.1)

        await pilot.click("#btn-td-ok")
        await pilot.pause(0.15)
        assert isinstance(app.screen, ConfirmSqlModal)
        await pilot.click("#btn-confirm-ok")
        await pilot.pause(0.4)

        assert notes_pane.sort_col == "content"
        assert [c.name for c in notes_pane.columns_meta] == ["id", "customer_id", "content", "tag"]
        assert app.catalogs[(conn_id, "")].tables["notes"] == [
            "id",
            "customer_id",
            "content",
            "tag",
        ]
        drv = app.drivers[conn_id]
        assert [ix.name for ix in drv.get_indexes("main", "notes")] == ["idx_notes_tag"]

        # Read-only hides both Create Table... and Alter Table...
        ro_profile = ConnectionProfile(
            name="demo-ro", dialect="sqlite", file_path=str(db_path), read_only=True
        )
        schema_target = SidebarTarget(kind="schema", connection_id=conn_id, schema="main")
        _, _, sch_actions = _build_sidebar_actions(schema_target, ro_profile)
        assert "create_table" in {a.action_id for a in sch_actions}
        assert "create_table" not in {a.action_id for a in _filter_readonly(sch_actions, ro_profile)}

        tbl_target = SidebarTarget(
            kind="object", connection_id=conn_id, schema="main", name="notes", object_type="table"
        )
        _, _, tbl_actions = _build_sidebar_actions(tbl_target, ro_profile)
        assert "alter_table" in {a.action_id for a in tbl_actions}
        assert "alter_table" not in {a.action_id for a in _filter_readonly(tbl_actions, ro_profile)}
