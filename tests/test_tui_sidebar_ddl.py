"""Textual Pilot tests for sidebar actions, DDL modals, sessions, and table designer."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

from textual.widgets import (
    Button,
    Checkbox,
    DataTable,
    Input,
    OptionList,
    Static,
    TabbedContent,
    TextArea,
    Tree,
)
from tui_helpers import FakeSecretStore, find_tree_node, make_demo_app

from carinasql.config import ConnectionProfile, ConnectionStore
from carinasql.db import SchemaObject, SessionInfo
from carinasql.db.base import ColumnInfo, DatabaseDriver, PageResult, TableObject
from carinasql.db.demo import ensure_demo_db
from carinasql.ui.app import CarinaApp
from carinasql.ui.modals import (
    ConfirmSqlModal,
    EditCellModal,
    ObjectActionsModal,
    ObjectDdlModal,
    QuickJumpModal,
    SessionsModal,
    SqlNameModal,
    TableDesignerModal,
)
from carinasql.ui.sidebar import SidebarTarget
from carinasql.ui.sidebar_actions import _build_sidebar_actions, _filter_readonly
from carinasql.ui.tabs.query_tab import QueryTabPane
from carinasql.ui.tabs.table_tab import TableTabPane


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


async def test_sidebar_actions_table_open_ddl_copy_and_sql_generators(tmp_path: Path) -> None:
    app, _ = make_demo_app(tmp_path)
    copied: list[str] = []
    app.copy_to_clipboard = lambda text: copied.append(text)  # type: ignore[method-assign]

    async with app.run_test(size=(120, 40)) as pilot:
        await pilot.pause(0.3)
        tree = app.query_one("#schema-tree", Tree)
        tbl_node = find_tree_node(tree, kind="object", name="customers", schema="main")
        assert tbl_node is not None
        tree.focus()
        tree.move_cursor(tbl_node, animate=False)
        await pilot.pause(0.1)

        # Open action menu with 'a' and check all 10 table actions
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
        tbl_node = find_tree_node(tree, kind="object", name="customers", schema="main")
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
        tree.move_cursor(find_tree_node(tree, kind="object", name="customers", schema="main"), animate=False)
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
    app, _ = make_demo_app(tmp_path)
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
        view_node = find_tree_node(tree, kind="object", name="v_temp_items", schema="main")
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
        tree.move_cursor(find_tree_node(tree, kind="object", name="v_temp_items", schema="main"), animate=False)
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
        assert find_tree_node(tree, kind="object", name="v_temp_items", schema="main") is None
        assert "v_temp_items" not in app.catalogs[(conn_id, "")].views

        # Open temp_items tab, then Rename Table via action menu (validating empty/unchanged name)
        await app.open_table_tab(conn_id, "main", "temp_items", "table")
        await pilot.pause(0.2)
        tree.focus()
        tree.move_cursor(find_tree_node(tree, kind="object", name="temp_items", schema="main"), animate=False)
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
        await pilot.pause(0.1)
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
        assert find_tree_node(tree, kind="object", name="temp_items", schema="main") is None
        assert find_tree_node(tree, kind="object", name="temp_items_v2", schema="main") is not None
        assert "temp_items_v2" in app.catalogs[(conn_id, "")].tables
        assert "temp_items" not in app.catalogs[(conn_id, "")].tables

        # Open renamed table and Truncate Table (SQLite DELETE FROM)
        await app.open_table_tab(conn_id, "main", "temp_items_v2", "table")
        await pilot.pause(0.25)
        renamed_pane = next(p for p in workspace.query(TableTabPane) if p.table_name == "temp_items_v2")
        assert renamed_pane.total_rows == 1
        tree.focus()
        tree.move_cursor(find_tree_node(tree, kind="object", name="temp_items_v2", schema="main"), animate=False)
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
        tree.move_cursor(find_tree_node(tree, kind="object", name="temp_items_v2", schema="main"), animate=False)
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
        assert find_tree_node(tree, kind="object", name="temp_items_v2", schema="main") is None
        assert "temp_items_v2" not in app.catalogs[(conn_id, "")].tables


async def test_sidebar_actions_postgres_create_and_drop_database(tmp_path: Path) -> None:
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
        assert find_tree_node(tree, kind="database", name="analytics") is not None

        # Open tab, then Drop Database comic_dev (closes tab & driver before DROP)
        await app.open_table_tab("pg1", "public", "items", "table", database="comic_dev")
        await pilot.pause(0.25)
        comic_node = find_tree_node(tree, kind="database", name="comic_dev")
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
        assert find_tree_node(tree, kind="database", name="comic_dev") is None


async def test_sidebar_actions_mysql_create_and_drop_database(tmp_path: Path) -> None:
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

        schema_node = find_tree_node(tree, kind="schema", schema="shop")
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
        assert find_tree_node(tree, kind="schema", schema="reporting") is not None

        # Drop shop database closes its open orders tab and removes schema node
        tree.focus()
        shop_node = find_tree_node(tree, kind="schema", schema="shop")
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
        assert find_tree_node(tree, kind="schema", schema="shop") is None


async def test_extended_objects_sidebar_ddl_modal_and_sessions_modal(tmp_path: Path) -> None:
    app, _ = make_demo_app(tmp_path)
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


async def test_table_designer_create_and_alter_table_and_readonly(tmp_path: Path) -> None:
    db_path = ensure_demo_db(tmp_path / "designer.db")
    profile = ConnectionProfile(name="demo", dialect="sqlite", file_path=str(db_path))
    app = CarinaApp(initial_profile=profile, store=ConnectionStore(tmp_path / "conns.json"))

    async with app.run_test(size=(120, 36)) as pilot:
        await pilot.pause(0.3)
        conn_id = profile.id
        tree = app.query_one("#schema-tree", Tree)
        schema_node = find_tree_node(tree, kind="schema", schema="main")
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

        assert find_tree_node(tree, kind="object", name="notes", schema="main") is not None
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
        notes_node = find_tree_node(tree, kind="object", name="notes", schema="main")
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


async def test_sessions_modal_refresh_preserves_inflight_cancel(tmp_path: Path) -> None:
    import threading

    app, _ = make_demo_app(tmp_path)
    cancel_started = threading.Event()
    release_cancel = threading.Event()
    cancelled: list[tuple[int, bool]] = []

    def _list_sessions() -> list[SessionInfo]:
        return [
            SessionInfo(
                pid=101,
                user="app",
                database="shop",
                state="active",
                duration="00:00:10",
                query="SELECT pg_sleep(10)",
                client_addr="10.0.0.1",
                is_current=False,
            )
        ]

    def _slow_cancel(pid: int, terminate: bool) -> str:
        cancel_started.set()
        release_cancel.wait(timeout=3.0)
        cancelled.append((pid, terminate))
        return f"Cancelled {pid}"

    async with app.run_test(size=(120, 36)) as pilot:
        await pilot.pause(0.2)
        pg_profile = ConnectionProfile(name="pg", dialect="postgresql", database="shop")
        app.push_screen(
            SessionsModal(
                profile=pg_profile,
                load_sessions=_list_sessions,
                cancel_session=_slow_cancel,
            )
        )
        await pilot.pause(0.2)
        assert isinstance(app.screen, SessionsModal)

        await pilot.press("c")
        await pilot.pause(0.15)
        assert isinstance(app.screen, ConfirmSqlModal)
        await pilot.click("#btn-confirm-ok")
        assert cancel_started.wait(timeout=2.0)

        # Triggering refresh while cancel is in flight must not abort the cancel worker
        await pilot.press("r")
        await pilot.pause(0.1)
        release_cancel.set()
        await pilot.pause(0.35)

        assert cancelled == [(101, False)]
        assert "Cancelled 101" in str(app.screen.query_one("#sessions-status", Static).render())
