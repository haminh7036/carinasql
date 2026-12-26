"""Textual Pilot tests for connections, passwords, SSH fields, and multi-database drivers."""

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
    TabbedContent,
    Tree,
)
from tui_helpers import FakeSecretStore, make_demo_app, make_fake_pg_driver_cls

from carinasql.config import ConnectionProfile, ConnectionStore
from carinasql.db import ColumnInfo, ForeignKeyInfo, TableObject
from carinasql.db.postgres import PostgresDriver
from carinasql.state import SavedTab, WorkspaceState, WorkspaceStore
from carinasql.ui.app import CarinaApp
from carinasql.ui.modals import (
    ConnectionModal,
    DatabasePickerModal,
    PasswordPromptModal,
    QuickJumpModal,
)
from carinasql.ui.sidebar_actions import _execute_drop_database
from carinasql.ui.tabs.query_tab import QueryTabPane
from carinasql.ui.tabs.table_tab import TableTabPane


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


async def test_connection_modal_requires_sqlite_path(tmp_path: Path) -> None:
    app, _ = make_demo_app(tmp_path)
    async with app.run_test(size=(120, 40)) as pilot:
        await pilot.pause(0.2)
        await pilot.press("ctrl+n")
        await pilot.pause(0.2)
        assert isinstance(app.screen, ConnectionModal)

        await pilot.click("#btn-conn-test")
        await pilot.pause(0.1)
        status_text = str(app.screen.query_one("#conn-status").render())
        assert "SQLite file path is required" in status_text


async def test_postgres_concurrent_multi_database_tabs_and_disconnect(tmp_path: Path) -> None:
    db_data = {
        "comic_dev": {"items": [(1, "from_comic")]},
        "postgres": {"items": [(2, "from_postgres")]},
    }
    opened: list[str] = []
    closed: list[str] = []
    fake_cls = make_fake_pg_driver_cls(db_data, opened, closed)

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
    fake_cls = make_fake_pg_driver_cls(db_data, opened, closed)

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


async def test_connection_modal_ssh_fields_validation_and_keyring(tmp_path: Path) -> None:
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


async def test_issue7_regressions_ssh_adopt_altd_fk_escape_and_keyring_warning(
    tmp_path: Path,
) -> None:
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
    app_my, _ = make_demo_app(tmp_path)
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


async def test_password_retry_wipe_on_disconnect_and_refresh_missing_db_preserves_tunnel(
    tmp_path: Path,
) -> None:
    # 1. Failed password retry does not mutate saved profile; disconnect wipes in-memory secrets
    store = ConnectionStore(tmp_path / "retry.json", secrets=FakeSecretStore())
    pg = ConnectionProfile(
        id="pg_retry",
        name="pg-retry",
        dialect="postgresql",
        host="db.local",
        database="app",
        username="alice",
        save_password=False,
    )
    store.upsert(pg)
    app = CarinaApp(store=store)

    async def _fail_connect(
        profile: ConnectionProfile, *, persist: bool = True, refresh: bool = True
    ) -> bool:
        return False

    async with app.run_test(size=(120, 36)) as pilot:
        await pilot.pause(0.2)
        with patch.object(app, "connect_profile", side_effect=_fail_connect):
            await app.connect_saved_profile("pg_retry")
            await pilot.pause(0.15)
            assert isinstance(app.screen, PasswordPromptModal)
            app.screen.query_one("#prompt-password", Input).value = "wrong"
            await pilot.click("#btn-pw-ok")
            await pilot.pause(0.15)
        assert app.profiles["pg_retry"].password == ""

        # Calling connect_saved_profile again must re-prompt for password
        await app.connect_saved_profile("pg_retry")
        await pilot.pause(0.15)
        assert isinstance(app.screen, PasswordPromptModal)
        await pilot.press("escape")
        await pilot.pause(0.1)

        # Disconnect clears in-memory password & ssh_passphrase
        app.profiles["pg_retry"].password = "temp-db-pw"
        app.profiles["pg_retry"].ssh_passphrase = "temp-ssh-pw"
        await app.disconnect_connection("pg_retry")
        await pilot.pause(0.1)
        assert app.profiles["pg_retry"].password == ""
        assert app.profiles["pg_retry"].ssh_passphrase == ""

    # 2. refresh_sidebar() dropping missing primary DB preserves SSH tunnel and closes stale tab
    class _Tunnel:
        def __init__(self) -> None:
            self.is_running = True
            self.close_calls = 0

        @property
        def local_address(self) -> tuple[str, int]:
            return ("127.0.0.1", 45001)

        def close(self) -> None:
            self.is_running = False
            self.close_calls += 1

    visible_dbs = ["main_db", "analytics"]

    class _RefreshPgDriver(PostgresDriver):
        def __init__(self, db: str, tunnel: _Tunnel) -> None:
            super().__init__(
                ConnectionProfile(
                    id="pg_ref",
                    name="pg-ref",
                    dialect="postgresql",
                    host="db.internal",
                    database=db,
                    ssh_enabled=True,
                    ssh_host="bastion.local",
                ),
                tunnel=tunnel,
            )
            self._current_database = db
            self.closed = False

        def connect(self) -> None:
            pass

        def is_connected(self) -> bool:
            return not self.closed

        def close(self) -> None:
            self.closed = True
            self._close_owned_tunnel()

        def list_databases(self) -> list[str]:
            return list(visible_dbs)

        def list_schemas(self) -> list[str]:
            return ["public"]

        def list_objects(self, schema: str) -> list[TableObject]:
            return [TableObject("public", "items", "table")]

        def list_all_columns(self, schema: str) -> dict[str, list[str]]:
            return {"items": ["id"]}

        def list_all_foreign_keys(self, schema: str) -> dict[str, list[ForeignKeyInfo]]:
            return {}

        def get_columns(self, schema: str, table: str) -> list[ColumnInfo]:
            return [ColumnInfo("id", "integer", False, None, True)]

        def get_indexes(self, schema: str, table: str):
            return []

        def get_foreign_keys(self, schema: str, table: str):
            return []

        def get_ddl(self, schema: str, table: str) -> str:
            return "CREATE TABLE public.items (id integer);"

        def fetch_page(self, *args, **kwargs):
            from carinasql.db.base import PageResult

            return PageResult(["id"], [(1,)], 1, 1, 100, 1.0)

    tunnel = _Tunnel()
    d_main = _RefreshPgDriver("main_db", tunnel)
    d_main._owns_tunnel = True
    d_sib = _RefreshPgDriver("analytics", tunnel)

    app2 = CarinaApp(store=ConnectionStore(tmp_path / "ref.json", secrets=FakeSecretStore()))
    async with app2.run_test(size=(120, 36)) as pilot:
        await pilot.pause(0.15)
        app2.profiles["pg_ref"] = d_main.profile
        app2.drivers["pg_ref"] = d_main
        app2.db_drivers[("pg_ref", "main_db")] = d_main
        app2.db_drivers[("pg_ref", "analytics")] = d_sib
        await app2.open_table_tab("pg_ref", "public", "items", "table", database="main_db")
        await pilot.pause(0.2)

        # Simulate main_db disappearing on the server
        visible_dbs[:] = ["analytics"]
        await app2.refresh_sidebar()
        await pilot.pause(0.25)

        assert ("pg_ref", "main_db") not in app2.db_drivers
        assert ("pg_ref", "analytics") in app2.db_drivers
        assert d_main.closed is True
        assert d_sib.closed is False
        assert tunnel.is_running is True
        assert tunnel.close_calls == 0
        assert d_sib._owns_tunnel is True
        assert list(app2.query(TableTabPane)) == []
