"""Main Textual application for CarinaSQL."""

from __future__ import annotations

import asyncio
from collections.abc import Iterable
from pathlib import Path
from typing import Literal

from rich.text import Text
from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical
from textual.widget import Widget
from textual.widgets import Button, Footer, Header, Static, TabbedContent, TabPane

from carinasql import APP_NAME, __version__
from carinasql.config import ConnectionProfile, ConnectionStore
from carinasql.db import DatabaseDriver, DatabaseError, TableObject, create_driver
from carinasql.sql_complete import ForeignKeyRef, SchemaCatalog
from carinasql.sql_utils import (
    build_create_database_statement,
    build_drop_database_statement,
    build_drop_object_statement,
    build_insert_template,
    build_rename_table_statement,
    build_select_template,
    build_truncate_table_statement,
    qualify_table,
    quote_ident,
    sanitize_dom_id,
)
from carinasql.state import (
    DEFAULT_QUERY_EDITOR_PERCENT,
    DEFAULT_SIDEBAR_WIDTH,
    MAX_SIDEBAR_WIDTH,
    MIN_SIDEBAR_WIDTH,
    HistoryStore,
    SavedTab,
    WorkspaceState,
    WorkspaceStore,
)
from carinasql.ui.modals import (
    ActionOption,
    ConfirmSqlModal,
    ConnectionModal,
    DatabasePickerModal,
    ObjectActionsModal,
    PasswordPromptModal,
    QuickJumpModal,
    SqlNameModal,
)
from carinasql.ui.sidebar import NodeKey, SchemaSnapshot, Sidebar, SidebarTarget
from carinasql.ui.splitter import PaneSplitter
from carinasql.ui.tabs.query_tab import QueryTabPane
from carinasql.ui.tabs.table_tab import TableTabPane

DbKey = tuple[str, str]


def _close_unique_drivers(drivers: Iterable[DatabaseDriver]) -> None:
    seen: set[int] = set()
    for driver in drivers:
        if id(driver) in seen:
            continue
        seen.add(id(driver))
        try:
            driver.close()
        except Exception:
            pass


class CarinaApp(App[None]):
    """Terminal SQL database client."""

    TITLE = APP_NAME
    SUB_TITLE = f"v{__version__}"
    CSS_PATH = "app.tcss"

    BINDINGS = [
        Binding("ctrl+t", "new_query_tab", "SQL", priority=True),
        Binding("ctrl+w", "close_active_tab", "Close", priority=True),
        Binding("ctrl+n", "new_connection", "Conn", priority=True),
        Binding("ctrl+b", "toggle_sidebar", "Sidebar", priority=True),
        Binding("alt+left", "resize_sidebar(-2)", "Narrow Sidebar", show=False, priority=True),
        Binding("alt+right", "resize_sidebar(2)", "Widen Sidebar", show=False, priority=True),
        Binding("f6", "cycle_focus", "Focus", priority=True),
        Binding("ctrl+g", "cycle_focus", "Focus", show=False, priority=True),
        Binding("ctrl+k", "quick_jump", "Jump", priority=True),
        Binding("ctrl+left", "prev_tab", "Prev Tab", show=False),
        Binding("ctrl+right", "next_tab", "Next Tab", show=False),
        Binding("ctrl+pageup", "prev_tab", "Prev Tab", show=False, priority=True),
        Binding("ctrl+pagedown", "next_tab", "Next Tab", show=False, priority=True),
        Binding("alt+1", "switch_tab_index(0)", "Tab 1", show=False, priority=True),
        Binding("alt+2", "switch_tab_index(1)", "Tab 2", show=False, priority=True),
        Binding("alt+3", "switch_tab_index(2)", "Tab 3", show=False, priority=True),
        Binding("alt+4", "switch_tab_index(3)", "Tab 4", show=False, priority=True),
        Binding("alt+5", "switch_tab_index(4)", "Tab 5", show=False, priority=True),
        Binding("alt+6", "switch_tab_index(5)", "Tab 6", show=False, priority=True),
        Binding("alt+7", "switch_tab_index(6)", "Tab 7", show=False, priority=True),
        Binding("alt+8", "switch_tab_index(7)", "Tab 8", show=False, priority=True),
        Binding("alt+9", "switch_tab_index(8)", "Tab 9", show=False, priority=True),
        Binding("ctrl+q", "quit", "Quit"),
    ]

    def __init__(
        self,
        *,
        initial_profile: ConnectionProfile | None = None,
        store: ConnectionStore | None = None,
        persist_initial: bool = False,
        workspace_store: WorkspaceStore | None = None,
        history_store: HistoryStore | None = None,
    ) -> None:
        super().__init__()
        self._initial_profile = initial_profile
        self._persist_initial = persist_initial
        self._persist_workspace = initial_profile is None
        self.store = store if store is not None else ConnectionStore()
        config_dir = self.store.path.parent
        self.workspace_store = (
            workspace_store
            if workspace_store is not None
            else WorkspaceStore(config_dir / "workspace.json")
        )
        self.history_store = (
            history_store
            if history_store is not None
            else HistoryStore(config_dir / "history.json")
        )
        self.drivers: dict[str, DatabaseDriver] = {}
        self.db_drivers: dict[DbKey, DatabaseDriver] = {}
        self.server_databases: dict[str, list[str]] = {}
        self.profiles: dict[str, ConnectionProfile] = {}
        self.catalogs: dict[DbKey, SchemaCatalog] = {}
        self.schema_objects: dict[DbKey, dict[str, list[TableObject]]] = {}
        self._opening_dbs: set[DbKey] = set()
        self._tab_order: list[str] = []
        self._query_counter = 0
        self._sidebar_width: int = DEFAULT_SIDEBAR_WIDTH
        self._query_editor_percent: int = DEFAULT_QUERY_EDITOR_PERCENT

    def compose(self) -> ComposeResult:
        yield Header()
        with Horizontal(id="main-layout"):
            yield Sidebar(id="sidebar")
            yield PaneSplitter(
                "vertical",
                on_drag=self._on_sidebar_drag,
                on_drag_end=self.save_workspace,
                id="sidebar-splitter",
            )
            with TabbedContent(id="workspace-tabs"):
                with TabPane("Welcome", id="welcome-tab"):
                    with Vertical(id="welcome-pane"):
                        yield Static(f"{APP_NAME} v{__version__}", classes="welcome-title")
                        yield Static(
                            "Open table tabs and SQL query tabs side by side.\n"
                            "Ctrl+N: new connection  |  Ctrl+T: new SQL tab  |  Ctrl+W: close tab",
                            classes="welcome-body",
                        )
                        yield Static(
                            Text(
                                "Keys:\n"
                                "  Ctrl+N             New connection  |  Sidebar: a actions, e edit, d disconnect, Del delete\n"
                                "  Ctrl+T / Ctrl+W    New / close tab  |  Ctrl+K: jump to table/view\n"
                                "  Ctrl+B             Toggle sidebar  |  Alt+Left/Right: sidebar width\n"
                                "  F6 / Ctrl+G        Cycle focus  |  Ctrl+Up/Down: editor split\n"
                                "  Ctrl+PgUp/PgDn     Switch tabs (or Alt+1..9, Ctrl+Left/Right)\n"
                                "  F5 / Ctrl+R        Run SQL  |  F9: run stmt  |  F8: explain  |  Alt+F: format\n"
                                "  Alt+C              Cancel query  |  [/]: result sets  |  Ctrl+O/S: open/save .sql\n"
                                "  Alt+H              History  |  Tab / Ctrl+Space: autocomplete  |  x: export\n"
                                "  Table grid         /: filter (Enter/Ctrl+L/c)  s: sort  i: +row  Ctrl+D: dup\n"
                                "                     e: edit  d: del  Ctrl+S: save  u: revert  g: FK\n"
                                "                     v: view cell  y: copy cell  p: page size  [/]: page  1..5: sub-tabs"
                            ),
                            classes="welcome-body",
                        )
                        with Horizontal(classes="welcome-actions"):
                            yield Button(
                                "New Connection",
                                id="btn-welcome-conn",
                                classes="btn-primary",
                            )
        yield Footer()

    @property
    def _workspace_tabs(self) -> TabbedContent:
        return self.query_one("#workspace-tabs", TabbedContent)

    async def on_mount(self) -> None:
        self._tab_order.append("welcome-tab")
        for saved in self.store.load():
            self.profiles[saved.id] = saved

        if self._initial_profile is not None:
            connected = await self.connect_profile(
                self._initial_profile, persist=self._persist_initial
            )
            if connected:
                await self.open_query_tab(self._initial_profile.id)
            return

        ws = self.workspace_store.load()
        self._query_editor_percent = ws.query_editor_percent
        self.set_sidebar_width(ws.sidebar_width, persist=False)
        referenced_ids = {t.connection_id for t in ws.tabs}

        for profile in list(self.profiles.values()):
            if profile.dialect == "sqlite":
                if profile.file_path == ":memory:" or Path(profile.file_path).exists():
                    await self.connect_profile(profile, persist=False, refresh=False)
            elif profile.id in referenced_ids and profile.save_password:
                pw = await asyncio.to_thread(self.store.load_password, profile)
                if pw is not None:
                    profile.password = pw
                    if profile.uses_ssh_tunnel and profile.save_ssh_passphrase:
                        ssh_pw = await asyncio.to_thread(
                            self.store.load_ssh_passphrase, profile
                        )
                        if ssh_pw is not None:
                            profile.ssh_passphrase = ssh_pw
                    await self.connect_profile(profile, persist=False, refresh=False)

        opened_dbs: set[DbKey] = set()
        for tab in ws.tabs:
            if tab.connection_id not in self.drivers or not tab.database:
                continue
            key = (tab.connection_id, tab.database)
            if key in opened_dbs:
                continue
            opened_dbs.add(key)
            await self.ensure_database_driver(tab.connection_id, tab.database, refresh=False)

        await self.refresh_sidebar()

        restored_ids: list[str] = []
        for tab in ws.tabs:
            if tab.connection_id not in self.drivers:
                continue
            if tab.kind == "table" and tab.table_name:
                pane_id = await self.open_table_tab(
                    connection_id=tab.connection_id,
                    schema=tab.schema,
                    table_name=tab.table_name,
                    object_type=tab.object_type,
                    database=tab.database,
                    where_clause=tab.where_clause,
                    sort_col=tab.sort_col,
                    sort_dir=tab.sort_dir,
                    page=tab.page,
                    page_size=tab.page_size,
                    save=False,
                    focus=False,
                )
                if pane_id:
                    restored_ids.append(pane_id)
            elif tab.kind == "query":
                pane_id = await self.open_query_tab(
                    connection_id=tab.connection_id,
                    initial_sql=tab.sql,
                    database=tab.database,
                    title=tab.title or None,
                    save=False,
                    focus=False,
                )
                if pane_id:
                    restored_ids.append(pane_id)

        if restored_ids:
            idx = min(ws.active_index, len(restored_ids) - 1)
            self._workspace_tabs.active = restored_ids[idx]
            self.call_after_refresh(self._focus_active_pane)

    def on_unmount(self) -> None:
        self.save_workspace()
        _close_unique_drivers([*self.drivers.values(), *self.db_drivers.values()])
        self.drivers.clear()
        self.db_drivers.clear()

    def save_workspace(self) -> None:
        if not self._persist_workspace:
            return
        try:
            tabs_widget = self._workspace_tabs
        except Exception:
            return
        saved_tabs: list[SavedTab] = []
        active_tab_id = tabs_widget.active
        active_index = 0
        for pane_id in self._tab_order:
            if pane_id == "welcome-tab":
                continue
            try:
                pane = tabs_widget.get_pane(pane_id)
            except Exception:
                continue
            if pane_id == active_tab_id:
                active_index = len(saved_tabs)
            if isinstance(pane, TableTabPane):
                saved_tabs.append(
                    SavedTab(
                        kind="table",
                        connection_id=pane.connection_id,
                        database=pane.database,
                        schema=pane.schema,
                        table_name=pane.table_name,
                        object_type=pane.object_type,
                        where_clause=pane.where_clause,
                        sort_col=pane.sort_col,
                        sort_dir=pane.sort_dir,
                        page=pane.page,
                        page_size=pane.page_size,
                    )
                )
            elif isinstance(pane, QueryTabPane):
                saved_tabs.append(
                    SavedTab(
                        kind="query",
                        connection_id=pane.connection_id,
                        database=pane.database,
                        title=pane.title_text,
                        sql=pane.current_sql(),
                    )
                )
        try:
            self.workspace_store.save(
                WorkspaceState(
                    active_index=active_index,
                    tabs=saved_tabs,
                    sidebar_width=self._sidebar_width,
                    query_editor_percent=self._query_editor_percent,
                )
            )
        except OSError:
            pass

    def _max_sidebar_width(self) -> int:
        if self.size.width <= 0:
            return MAX_SIDEBAR_WIDTH
        return min(MAX_SIDEBAR_WIDTH, max(MIN_SIDEBAR_WIDTH, self.size.width - 40))

    def set_sidebar_width(self, width: int, *, persist: bool = True) -> None:
        clamped = max(MIN_SIDEBAR_WIDTH, min(self._max_sidebar_width(), width))
        self._sidebar_width = clamped
        if self.is_mounted:
            self.query_one("#sidebar", Sidebar).styles.width = clamped
        if persist:
            self.save_workspace()

    def action_resize_sidebar(self, delta: int) -> None:
        if not self.query_one("#sidebar", Sidebar).has_class("hidden"):
            self.set_sidebar_width(self._sidebar_width + delta, persist=True)

    def _on_sidebar_drag(self, delta: int) -> None:
        self.set_sidebar_width(self._sidebar_width + delta, persist=False)

    def _handle_editor_resized(self, percent: int) -> None:
        self._query_editor_percent = percent
        self.save_workspace()

    def _resolve_database(self, connection_id: str, database: str = "") -> str:
        primary = self.drivers.get(connection_id)
        if primary is None or not primary.supports_multi_database:
            return ""
        return database or primary.current_database()

    def _get_driver(self, connection_id: str, database: str = "") -> DatabaseDriver | None:
        primary = self.drivers.get(connection_id)
        if primary is None:
            return None
        if not primary.supports_multi_database:
            return primary
        self.db_drivers.setdefault((connection_id, primary.current_database()), primary)
        db = database or primary.current_database()
        return self.db_drivers.get((connection_id, db))

    def _pop_connection_state(self, connection_id: str) -> list[DatabaseDriver]:
        old_drivers: list[DatabaseDriver] = []
        primary = self.drivers.pop(connection_id, None)
        if primary is not None:
            old_drivers.append(primary)
        for key in [k for k in self.db_drivers if k[0] == connection_id]:
            old_drivers.append(self.db_drivers.pop(key))
        for key in [k for k in self.catalogs if k[0] == connection_id]:
            self.catalogs.pop(key, None)
        for key in [k for k in self.schema_objects if k[0] == connection_id]:
            self.schema_objects.pop(key, None)
        self.server_databases.pop(connection_id, None)
        return old_drivers

    async def _close_tabs_matching(
        self,
        connection_id: str,
        database: str | None = None,
        *,
        schema: str | None = None,
        table_name: str | None = None,
    ) -> None:
        tabs = self._workspace_tabs
        to_close: list[str] = []
        object_filter = schema is not None or table_name is not None
        for pane_id in list(self._tab_order):
            if pane_id == "welcome-tab":
                continue
            try:
                pane = tabs.get_pane(pane_id)
            except Exception:
                continue
            if object_filter:
                if not isinstance(pane, TableTabPane):
                    continue
                if pane.connection_id != connection_id:
                    continue
                if database is not None and pane.database != database:
                    continue
                if schema is not None and pane.schema != schema:
                    continue
                if table_name is not None and pane.table_name != table_name:
                    continue
                to_close.append(pane_id)
            else:
                if not isinstance(pane, (TableTabPane, QueryTabPane)):
                    continue
                if pane.connection_id != connection_id:
                    continue
                if database is None or pane.database == database:
                    to_close.append(pane_id)
        for pane_id in to_close:
            self._tab_order.remove(pane_id)
            await tabs.remove_pane(pane_id)
        if self._tab_order and tabs.active not in self._tab_order:
            tabs.active = self._tab_order[-1]

    def _find_open_table_pane(
        self,
        connection_id: str,
        database: str,
        schema: str,
        table_name: str,
    ) -> TableTabPane | None:
        tabs = self._workspace_tabs
        for pane_id in self._tab_order:
            if pane_id == "welcome-tab":
                continue
            try:
                pane = tabs.get_pane(pane_id)
            except Exception:
                continue
            if (
                isinstance(pane, TableTabPane)
                and pane.connection_id == connection_id
                and pane.database == database
                and pane.schema == schema
                and pane.table_name == table_name
            ):
                return pane
        return None

    async def ensure_database_driver(
        self,
        connection_id: str,
        database: str = "",
        *,
        refresh: bool = True,
        focus_key: NodeKey | None = None,
    ) -> DatabaseDriver | None:
        primary = self.drivers.get(connection_id)
        if primary is None:
            return None
        if not primary.supports_multi_database:
            return primary
        db = database or primary.current_database()
        existing = self._get_driver(connection_id, db)
        if existing is not None:
            return existing
        key = (connection_id, db)
        if key in self._opening_dbs:
            return None
        self._opening_dbs.add(key)
        try:
            child = await asyncio.to_thread(primary.open_database, db)
        except DatabaseError as exc:
            self.notify(f"Open database '{db}' failed: {exc}", severity="error")
            if refresh:
                await self.refresh_sidebar(focus_key=("database", connection_id, db, "", db))
            return None
        finally:
            self._opening_dbs.discard(key)

        self.db_drivers[key] = child
        if refresh:
            target_focus = focus_key or ("database", connection_id, db, "", db)
            await self.refresh_sidebar(focus_key=target_focus)
        return child

    async def connect_profile(
        self,
        profile: ConnectionProfile,
        *,
        persist: bool = True,
        refresh: bool = True,
    ) -> bool:
        driver = create_driver(profile)
        try:
            await asyncio.to_thread(driver.connect)
        except DatabaseError as exc:
            self.notify(f"Connection failed: {exc}", severity="error")
            return False

        old_drivers = self._pop_connection_state(profile.id)
        if old_drivers:
            await asyncio.to_thread(_close_unique_drivers, old_drivers)
            await self._close_tabs_matching(profile.id)

        self.drivers[profile.id] = driver
        if driver.supports_multi_database:
            self.db_drivers[(profile.id, driver.current_database())] = driver
        self.profiles[profile.id] = profile
        if persist:
            try:
                self.store.upsert(profile)
            except OSError as exc:
                self.notify(f"Could not save profile: {exc}", severity="warning")
            saved_secret = await asyncio.to_thread(self.store.save_secret, profile)
            if not saved_secret and profile.save_password and profile.password:
                self.notify(
                    "OS keyring unavailable; password kept for this session only.",
                    severity="warning",
                )

        if refresh:
            await self.refresh_sidebar()
        self.notify(f"Connected: {profile.name} ({profile.dialect})")
        return True

    async def connect_saved_profile(self, connection_id: str) -> None:
        profile = self.profiles.get(connection_id)
        if profile is None:
            return
        if profile.dialect == "sqlite":
            await self.connect_profile(profile, persist=False)
            return
        if profile.uses_ssh_tunnel and profile.save_ssh_passphrase and not profile.ssh_passphrase:
            ssh_pw = await asyncio.to_thread(self.store.load_ssh_passphrase, profile)
            if ssh_pw is not None:
                profile.ssh_passphrase = ssh_pw
        if profile.password:
            await self.connect_profile(profile, persist=False)
            return
        if profile.save_password:
            pw = await asyncio.to_thread(self.store.load_password, profile)
            if pw is not None:
                profile.password = pw
                await self.connect_profile(profile, persist=False)
                return

        prompt_ssh = profile.uses_ssh_tunnel and not profile.ssh_passphrase

        def _on_password(result: tuple[str, bool, str, bool] | None) -> None:
            if result is None:
                return
            password, save_to_keyring, ssh_pw, save_ssh = result
            profile.password = password
            if save_to_keyring:
                profile.save_password = True
            if ssh_pw:
                profile.ssh_passphrase = ssh_pw
            if save_ssh:
                profile.save_ssh_passphrase = True
            self.run_worker(
                self.connect_profile(profile, persist=save_to_keyring or save_ssh),
                exclusive=False,
            )

        self.push_screen(
            PasswordPromptModal(profile, prompt_ssh_passphrase=prompt_ssh),
            _on_password,
        )

    async def _load_catalog_columns(
        self,
        db_key: DbKey,
        driver: DatabaseDriver,
        schema_map: dict[str, list[TableObject]],
    ) -> None:
        conn_id, _ = db_key
        prev = self.catalogs.get(db_key)
        tables: dict[str, list[str]] = {}
        views: dict[str, list[str]] = {}
        fk_refs: list[ForeignKeyRef] = []
        seen_fks: set[tuple[str, str, str, str, str, str]] = set()
        for schema_name, objects in schema_map.items():
            try:
                all_cols = await asyncio.to_thread(driver.list_all_columns, schema_name)
            except DatabaseError:
                all_cols = {}
            try:
                all_fks = await asyncio.to_thread(driver.list_all_foreign_keys, schema_name)
            except DatabaseError:
                all_fks = {}
            for obj in objects:
                target = tables if obj.object_type == "table" else views
                if obj.name in all_cols:
                    target[obj.name] = all_cols[obj.name]
                elif prev is not None:
                    prev_source = prev.tables if obj.object_type == "table" else prev.views
                    target[obj.name] = list(prev_source.get(obj.name, []))
                else:
                    target[obj.name] = []
            for table_name, fks in all_fks.items():
                for fk in fks:
                    if not fk.ref_column:
                        continue
                    ref_schema = fk.ref_schema or schema_name
                    fk_key = (
                        schema_name,
                        table_name,
                        fk.column,
                        ref_schema,
                        fk.ref_table,
                        fk.ref_column,
                    )
                    if fk_key in seen_fks:
                        continue
                    seen_fks.add(fk_key)
                    fk_refs.append(
                        ForeignKeyRef(
                            table=table_name,
                            column=fk.column,
                            ref_table=fk.ref_table,
                            ref_column=fk.ref_column,
                            schema=schema_name,
                            ref_schema=ref_schema,
                        )
                    )
        still_active = conn_id in self.drivers and (
            not driver.supports_multi_database or db_key in self.db_drivers
        )
        if still_active:
            self.catalogs[db_key] = SchemaCatalog(
                tables=tables,
                views=views,
                schemas=list(schema_map.keys()),
                foreign_keys=fk_refs,
            )

    def _seed_catalog(
        self,
        db_key: DbKey,
        schema_map: dict[str, list[TableObject]],
    ) -> None:
        prev = self.catalogs.get(db_key)
        self.catalogs[db_key] = SchemaCatalog(
            tables={
                o.name: (prev.tables.get(o.name, []) if prev else [])
                for objs in schema_map.values()
                for o in objs
                if o.object_type == "table"
            },
            views={
                o.name: (prev.views.get(o.name, []) if prev else [])
                for objs in schema_map.values()
                for o in objs
                if o.object_type == "view"
            },
            schemas=list(schema_map.keys()),
            foreign_keys=list(prev.foreign_keys) if prev else [],
        )

    async def _introspect_driver(
        self,
        driver: DatabaseDriver,
    ) -> dict[str, list[TableObject]]:
        schema_names = await asyncio.to_thread(driver.list_schemas)
        schema_map: dict[str, list[TableObject]] = {}
        for schema_name in schema_names:
            objs = await asyncio.to_thread(driver.list_objects, schema_name)
            schema_map[schema_name] = objs
        return schema_map

    async def refresh_sidebar(self, *, focus_key: NodeKey | None = None) -> None:
        snapshots: list[SchemaSnapshot] = []
        catalog_tasks = []
        active_objects: dict[DbKey, dict[str, list[TableObject]]] = {}
        for conn_id, primary in list(self.drivers.items()):
            profile = self.profiles[conn_id]
            try:
                if primary.supports_multi_database:
                    self.db_drivers.setdefault((conn_id, primary.current_database()), primary)
                    databases = await asyncio.to_thread(primary.list_databases)
                    self.server_databases[conn_id] = databases
                    open_entries = [
                        (key, drv) for key, drv in list(self.db_drivers.items()) if key[0] == conn_id
                    ]
                    if databases:
                        valid_dbs = set(databases)
                        kept_entries: list[tuple[DbKey, DatabaseDriver]] = []
                        for key, drv in open_entries:
                            if key[1] in valid_dbs or len(open_entries) == 1:
                                kept_entries.append((key, drv))
                            else:
                                self.db_drivers.pop(key, None)
                                self.catalogs.pop(key, None)
                                if self.drivers.get(conn_id) is drv:
                                    self.drivers[conn_id] = kept_entries[0][1] if kept_entries else drv
                                await asyncio.to_thread(_close_unique_drivers, [drv])
                        open_entries = kept_entries

                    open_entries.sort(key=lambda item: item[0][1])
                    results = await asyncio.gather(
                        *(self._introspect_driver(drv) for _, drv in open_entries),
                        return_exceptions=True,
                    )
                    database_schemas: dict[str, dict[str, list[TableObject]]] = {}
                    for (db_key, db_drv), res in zip(open_entries, results):
                        if isinstance(res, DatabaseError):
                            self.notify(
                                f"Introspection failed for {profile.name}/{db_key[1]}: {res}",
                                severity="error",
                            )
                            continue
                        if isinstance(res, BaseException):
                            raise res
                        database_schemas[db_key[1]] = res
                        active_objects[db_key] = res
                        self._seed_catalog(db_key, res)
                        catalog_tasks.append(self._load_catalog_columns(db_key, db_drv, res))

                    snapshots.append(
                        SchemaSnapshot(
                            profile=profile,
                            connected=True,
                            databases=databases,
                            database_schemas=database_schemas,
                        )
                    )
                else:
                    schema_map = await self._introspect_driver(primary)
                    db_key = (conn_id, "")
                    active_objects[db_key] = schema_map
                    snapshots.append(
                        SchemaSnapshot(
                            profile=profile,
                            schemas=schema_map,
                            connected=True,
                        )
                    )
                    self._seed_catalog(db_key, schema_map)
                    catalog_tasks.append(self._load_catalog_columns(db_key, primary, schema_map))
            except DatabaseError as exc:
                self.notify(f"Introspection failed for {profile.name}: {exc}", severity="error")

        self.schema_objects = active_objects
        for conn_id, profile in self.profiles.items():
            if conn_id not in self.drivers:
                snapshots.append(SchemaSnapshot(profile=profile, schemas={}, connected=False))

        self.query_one("#sidebar", Sidebar).populate(snapshots, focus_key=focus_key)
        for task in catalog_tasks:
            self.run_worker(task, exclusive=False)

    def _active_target(self) -> tuple[str | None, str]:
        sidebar = self.query_one("#sidebar", Sidebar)
        if self.focused is not None and sidebar in self.focused.ancestors_with_self:
            conn_id, db = sidebar.active_target
            if conn_id is not None and conn_id in self.drivers:
                return (conn_id, self._resolve_database(conn_id, db))
        tabs = self._workspace_tabs
        active_id = tabs.active
        if active_id:
            try:
                pane = tabs.get_pane(active_id)
                if isinstance(pane, (TableTabPane, QueryTabPane)):
                    return (pane.connection_id, pane.database)
            except Exception:
                pass
        if self.drivers:
            conn_id = next(iter(self.drivers.keys()))
            return (conn_id, self._resolve_database(conn_id))
        return (None, "")

    def _focus_active_pane(self) -> None:
        tabs = self._workspace_tabs
        active_id = tabs.active
        if not active_id:
            return
        try:
            pane = tabs.get_pane(active_id)
        except Exception:
            return
        if isinstance(pane, (TableTabPane, QueryTabPane)):
            pane.focus_primary()
        elif active_id == "welcome-tab":
            self.query_one("#btn-welcome-conn", Button).focus()

    async def open_table_tab(
        self,
        connection_id: str,
        schema: str,
        table_name: str,
        object_type: Literal["table", "view"] = "table",
        *,
        database: str = "",
        where_clause: str = "",
        sort_col: str | None = None,
        sort_dir: str = "ASC",
        page: int = 1,
        page_size: int = 100,
        save: bool = True,
        focus: bool = True,
        force_filter: bool = False,
        subtab_index: int | None = None,
    ) -> str | None:
        if connection_id not in self.drivers:
            self.notify("Connection is not active.", severity="error")
            return None
        db = self._resolve_database(connection_id, database)
        driver = await self.ensure_database_driver(connection_id, db)
        if driver is None:
            return None

        pane_id = (
            sanitize_dom_id("tbl", connection_id, db, schema, table_name)
            if db
            else sanitize_dom_id("tbl", connection_id, schema, table_name)
        )
        tabs = self._workspace_tabs
        if pane_id in self._tab_order:
            tabs.active = pane_id
            try:
                existing = tabs.get_pane(pane_id)
            except Exception:
                existing = None
            if isinstance(existing, TableTabPane):
                if force_filter:
                    existing.request_apply_filter(where_clause)
                elif subtab_index is not None:
                    existing.select_subtab(subtab_index)
            if focus and not force_filter and subtab_index is None:
                self.call_after_refresh(self._focus_active_pane)
            return pane_id

        if driver.supports_multi_database and db:
            title = (
                f"{db}.{table_name}"
                if len(self.drivers) == 1
                else f"{driver.profile.name}/{db}.{table_name}"
            )
        else:
            title = table_name if len(self.drivers) == 1 else f"{driver.profile.name}.{table_name}"
        pane = TableTabPane(
            pane_id=pane_id,
            title=title,
            connection_id=connection_id,
            database=db,
            driver=driver,
            schema=schema,
            table_name=table_name,
            object_type=object_type,
            page_size=page_size,
            where_clause=where_clause,
            sort_col=sort_col,
            sort_dir=sort_dir,
            page=page,
            initial_subtab=subtab_index or 0,
            on_state_changed=self.save_workspace,
            on_open_table=self._handle_table_fk_open,
        )
        await tabs.add_pane(pane)
        self._tab_order.append(pane_id)
        tabs.active = pane_id
        if focus:
            self.call_after_refresh(pane.focus_primary)
        if save:
            self.save_workspace()
        return pane_id

    async def open_query_tab(
        self,
        connection_id: str | None = None,
        initial_sql: str = "",
        *,
        database: str = "",
        title: str | None = None,
        save: bool = True,
        focus: bool = True,
    ) -> str | None:
        if connection_id is None:
            conn_id, default_db = self._active_target()
            db = database or default_db
        else:
            conn_id = connection_id
            db = database
        if not conn_id or conn_id not in self.drivers:
            self.notify("Connect to a database first (Ctrl+N).", severity="warning")
            return None

        db = self._resolve_database(conn_id, db)
        driver = await self.ensure_database_driver(conn_id, db)
        if driver is None:
            return None
        db_key: DbKey = (conn_id, db)
        self._query_counter += 1
        pane_id = f"query-tab-{self._query_counter}"
        tab_title = title or f"Query {self._query_counter}"
        pane = QueryTabPane(
            pane_id=pane_id,
            title=tab_title,
            connection_id=conn_id,
            database=db,
            driver=driver,
            initial_sql=initial_sql,
            history_store=self.history_store,
            catalog_provider=lambda key=db_key: self.catalogs.get(key, SchemaCatalog({}, {})),
            on_state_changed=self.save_workspace,
            on_schema_changed=lambda: self.run_worker(self.refresh_sidebar(), exclusive=False),
            on_switch_database=self._prompt_query_tab_database,
            editor_percent=self._query_editor_percent,
            on_editor_resized=self._handle_editor_resized,
        )
        tabs = self._workspace_tabs
        await tabs.add_pane(pane)
        self._tab_order.append(pane_id)
        tabs.active = pane_id
        if focus:
            self.call_after_refresh(pane.focus_primary)
        if save:
            self.save_workspace()
        return pane_id

    def _prompt_query_tab_database(self, pane: QueryTabPane) -> None:
        databases = list(self.server_databases.get(pane.connection_id, []))
        if not databases and pane.database:
            databases = [pane.database]
        if not databases:
            self.notify("No databases available on this server.", severity="warning")
            return

        def _on_picked(target_db: str | None) -> None:
            if target_db is None or target_db == pane.database:
                return
            self.run_worker(
                self._rebind_query_tab_database(pane, target_db),
                exclusive=False,
            )

        self.push_screen(
            DatabasePickerModal(databases, current_database=pane.database),
            _on_picked,
        )

    async def _rebind_query_tab_database(self, pane: QueryTabPane, target_db: str) -> None:
        driver = await self.ensure_database_driver(pane.connection_id, target_db)
        if driver is None:
            return
        db_key: DbKey = (pane.connection_id, target_db)
        pane.rebind_driver(
            driver,
            target_db,
            lambda key=db_key: self.catalogs.get(key, SchemaCatalog({}, {})),
        )
        self.notify(f"{pane.title_text} -> {target_db}")

    def _handle_table_fk_open(
        self,
        connection_id: str,
        database: str,
        schema: str,
        table_name: str,
        where_clause: str,
    ) -> None:
        self.run_worker(
            self.open_table_tab(
                connection_id,
                schema,
                table_name,
                "table",
                database=database,
                where_clause=where_clause,
                force_filter=True,
            ),
            exclusive=False,
        )

    async def action_new_query_tab(self) -> None:
        await self.open_query_tab()

    async def _remove_tab_by_id(self, pane_id: str) -> None:
        if pane_id not in self._tab_order:
            return
        tabs = self._workspace_tabs
        idx = self._tab_order.index(pane_id)
        self._tab_order.pop(idx)
        await tabs.remove_pane(pane_id)
        if self._tab_order:
            next_idx = min(idx, len(self._tab_order) - 1)
            tabs.active = self._tab_order[next_idx]
            self.call_after_refresh(self._focus_active_pane)
        self.save_workspace()

    async def action_close_active_tab(self) -> None:
        tabs = self._workspace_tabs
        active_id = tabs.active
        if not active_id or active_id not in self._tab_order:
            return
        try:
            pane = tabs.get_pane(active_id)
        except Exception:
            pane = None
        if isinstance(pane, TableTabPane) and pane.has_staged_changes():
            def _on_confirm(confirmed: bool | None) -> None:
                if confirmed:
                    self.run_worker(self._remove_tab_by_id(active_id), exclusive=False)

            self.push_screen(
                ConfirmSqlModal(
                    "Unsaved Changes",
                    f"Close '{pane.table_name}' and discard staged changes "
                    f"({pane._staged_summary_text()})?",
                    confirm_label="Discard & Close",
                ),
                _on_confirm,
            )
            return
        await self._remove_tab_by_id(active_id)

    def action_new_connection(self) -> None:
        def _on_saved(profile: ConnectionProfile | None) -> None:
            if profile is not None:
                self.run_worker(self.connect_profile(profile, persist=True), exclusive=False)

        self.push_screen(ConnectionModal(), _on_saved)

    def action_edit_connection(self, connection_id: str) -> None:
        profile = self.profiles.get(connection_id)
        if profile is None:
            return
        self.run_worker(self._open_edit_connection(profile), exclusive=False)

    async def _open_edit_connection(self, profile: ConnectionProfile) -> None:
        fallback = ""
        fallback_ssh = ""
        if profile.dialect != "sqlite" and profile.save_password and not profile.password:
            fallback = await asyncio.to_thread(self.store.load_password, profile) or ""
        if (
            profile.uses_ssh_tunnel
            and profile.save_ssh_passphrase
            and not profile.ssh_passphrase
        ):
            fallback_ssh = (
                await asyncio.to_thread(self.store.load_ssh_passphrase, profile) or ""
            )

        def _on_saved(updated: ConnectionProfile | None) -> None:
            if updated is not None:
                self.run_worker(self.connect_profile(updated, persist=True), exclusive=False)

        self.push_screen(
            ConnectionModal(
                profile,
                fallback_password=fallback,
                fallback_ssh_passphrase=fallback_ssh,
            ),
            _on_saved,
        )

    def action_toggle_sidebar(self) -> None:
        sidebar = self.query_one("#sidebar", Sidebar)
        splitter = self.query_one("#sidebar-splitter", PaneSplitter)
        was_hidden = sidebar.has_class("hidden")
        sidebar.toggle_class("hidden")
        splitter.toggle_class("hidden")
        if was_hidden:
            self.call_after_refresh(self.query_one("#schema-tree").focus)
        elif self.focused is not None and sidebar in self.focused.ancestors_with_self:
            self.call_after_refresh(self._focus_active_pane)

    def action_cycle_focus(self) -> None:
        regions: list[Widget] = []
        sidebar = self.query_one("#sidebar", Sidebar)
        if not sidebar.has_class("hidden"):
            regions.append(self.query_one("#schema-tree", Widget))

        tabs = self._workspace_tabs
        active_id = tabs.active
        if active_id:
            try:
                pane = tabs.get_pane(active_id)
            except Exception:
                pane = None
            if isinstance(pane, (TableTabPane, QueryTabPane)):
                regions.extend(pane.focus_regions())
            elif active_id == "welcome-tab":
                regions.append(self.query_one("#btn-welcome-conn", Button))

        if not regions:
            return

        focused = self.focused
        current_idx = -1
        if focused is not None:
            for idx, region in enumerate(regions):
                if focused is region or region in focused.ancestors_with_self:
                    current_idx = idx
                    break
        next_region = regions[(current_idx + 1) % len(regions)]
        next_region.focus()

    def action_prev_tab(self) -> None:
        if len(self._tab_order) <= 1:
            return
        tabs = self._workspace_tabs
        try:
            idx = self._tab_order.index(tabs.active)
        except ValueError:
            idx = 0
        tabs.active = self._tab_order[(idx - 1) % len(self._tab_order)]
        self.call_after_refresh(self._focus_active_pane)

    def action_next_tab(self) -> None:
        if len(self._tab_order) <= 1:
            return
        tabs = self._workspace_tabs
        try:
            idx = self._tab_order.index(tabs.active)
        except ValueError:
            idx = 0
        tabs.active = self._tab_order[(idx + 1) % len(self._tab_order)]
        self.call_after_refresh(self._focus_active_pane)

    def action_switch_tab_index(self, index: int) -> None:
        if 0 <= index < len(self._tab_order):
            self._workspace_tabs.active = self._tab_order[index]
            self.call_after_refresh(self._focus_active_pane)

    async def on_sidebar_new_connection_requested(
        self, _: Sidebar.NewConnectionRequested
    ) -> None:
        self.action_new_connection()

    async def on_sidebar_new_query_requested(
        self, event: Sidebar.NewQueryRequested
    ) -> None:
        await self.open_query_tab(event.connection_id, database=event.database)

    async def on_sidebar_refresh_tree_requested(
        self, _: Sidebar.RefreshTreeRequested
    ) -> None:
        await self.refresh_sidebar()

    async def on_sidebar_connection_connect_requested(
        self, event: Sidebar.ConnectionConnectRequested
    ) -> None:
        await self.connect_saved_profile(event.connection_id)

    async def disconnect_database(self, connection_id: str, database: str) -> None:
        open_keys = [k for k in self.db_drivers if k[0] == connection_id]
        if len(open_keys) <= 1:
            await self.disconnect_connection(connection_id)
            return
        key = (connection_id, database)
        drv = self.db_drivers.pop(key, None)
        if drv is None:
            return
        if self.drivers.get(connection_id) is drv:
            remaining = [v for k, v in self.db_drivers.items() if k[0] == connection_id]
            if remaining:
                remaining[0].adopt_tunnel(drv)
                self.drivers[connection_id] = remaining[0]
        await asyncio.to_thread(_close_unique_drivers, [drv])
        self.catalogs.pop(key, None)
        self.schema_objects.pop(key, None)
        await self._close_tabs_matching(connection_id, database=database)
        await self.refresh_sidebar(focus_key=("database", connection_id, database, "", database))
        self.save_workspace()
        profile = self.profiles.get(connection_id)
        if profile is not None:
            self.notify(f"Disconnected: {profile.name}/{database}")

    async def disconnect_connection(self, connection_id: str) -> None:
        old_drivers = self._pop_connection_state(connection_id)
        if old_drivers:
            await asyncio.to_thread(_close_unique_drivers, old_drivers)
        await self._close_tabs_matching(connection_id)
        await self.refresh_sidebar()
        self.save_workspace()
        profile = self.profiles.get(connection_id)
        if profile is not None:
            self.notify(f"Disconnected: {profile.name}")

    def request_delete_connection(self, connection_id: str) -> None:
        profile = self.profiles.get(connection_id)
        if profile is None:
            return
        preview = (
            f"Remove saved connection '{profile.name}' ({profile.dialect})\n"
            "and delete its saved keyring password (if any)?"
        )

        def _on_confirm(confirmed: bool | None) -> None:
            if confirmed:
                self.run_worker(self.delete_connection(connection_id), exclusive=False)

        self.push_screen(
            ConfirmSqlModal("Delete Connection", preview, confirm_label="Delete"),
            _on_confirm,
        )

    async def delete_connection(self, connection_id: str) -> None:
        profile = self.profiles.get(connection_id)
        await self.disconnect_connection(connection_id)
        self.profiles.pop(connection_id, None)
        try:
            await asyncio.to_thread(self.store.remove, connection_id)
        except OSError as exc:
            self.notify(f"Could not delete profile: {exc}", severity="warning")
        await self.refresh_sidebar()
        self.save_workspace()
        if profile is not None:
            self.notify(f"Deleted connection: {profile.name}")

    def action_quick_jump(self) -> None:
        multi_server = len(self.drivers) > 1
        items: list[tuple[str, str, str, str, str, Literal["table", "view"]]] = []
        for (conn_id, db), schema_map in self.schema_objects.items():
            profile = self.profiles.get(conn_id)
            conn_name = profile.name if profile is not None else conn_id
            for schema_name, objects in schema_map.items():
                if multi_server and db:
                    scope_label = f"{conn_name}/{db}.{schema_name}"
                elif db:
                    scope_label = f"{db}.{schema_name}"
                elif multi_server:
                    scope_label = f"{conn_name}.{schema_name}"
                else:
                    scope_label = schema_name
                for obj in objects:
                    items.append((conn_id, db, scope_label, schema_name, obj.name, obj.object_type))
        if not items:
            self.notify("No tables loaded. Connect to a database first.", severity="warning")
            return

        def _on_pick(
            picked: tuple[str, str, str, str, Literal["table", "view"]] | None,
        ) -> None:
            if picked is None:
                return
            conn_id, db, schema, name, obj_type = picked
            self.run_worker(
                self.open_table_tab(conn_id, schema, name, obj_type, database=db),
                exclusive=False,
            )

        self.push_screen(QuickJumpModal(items), _on_pick)

    async def on_sidebar_connection_edit_requested(
        self, event: Sidebar.ConnectionEditRequested
    ) -> None:
        self.action_edit_connection(event.connection_id)

    async def on_sidebar_database_open_requested(
        self, event: Sidebar.DatabaseOpenRequested
    ) -> None:
        await self.ensure_database_driver(event.connection_id, event.database)

    async def on_sidebar_database_disconnect_requested(
        self, event: Sidebar.DatabaseDisconnectRequested
    ) -> None:
        await self.disconnect_database(event.connection_id, event.database)

    async def on_sidebar_connection_disconnect_requested(
        self, event: Sidebar.ConnectionDisconnectRequested
    ) -> None:
        await self.disconnect_connection(event.connection_id)

    async def on_sidebar_connection_delete_requested(
        self, event: Sidebar.ConnectionDeleteRequested
    ) -> None:
        self.request_delete_connection(event.connection_id)

    async def on_sidebar_quick_jump_requested(
        self, _: Sidebar.QuickJumpRequested
    ) -> None:
        self.action_quick_jump()

    async def on_sidebar_table_open_requested(
        self, event: Sidebar.TableOpenRequested
    ) -> None:
        await self.open_table_tab(
            connection_id=event.connection_id,
            schema=event.schema,
            table_name=event.table_name,
            object_type=event.object_type,
            database=event.database,
        )

    def on_sidebar_object_actions_requested(
        self, event: Sidebar.ObjectActionsRequested
    ) -> None:
        self.open_sidebar_actions(event.target)

    def _build_sidebar_actions(
        self,
        target: SidebarTarget,
        profile: ConnectionProfile,
    ) -> tuple[str, str, list[ActionOption]]:
        dialect = profile.dialect
        if target.kind == "object":
            title = f"Actions: {target.name}"
            scope = (
                f"{target.database}/{target.schema}.{target.name}"
                if target.database
                else f"{target.schema}.{target.name}"
            )
            subtitle = f"{profile.name} | {scope} ({target.object_type})"
            if target.object_type == "table":
                return (
                    title,
                    subtitle,
                    [
                        ActionOption("open_data", "Open Data"),
                        ActionOption("view_ddl", "View DDL"),
                        ActionOption("copy_name", "Copy Qualified Name"),
                        ActionOption("gen_select", "Generate SELECT"),
                        ActionOption("gen_insert", "Generate INSERT"),
                        ActionOption("rename_table", "Rename Table..."),
                        ActionOption("truncate_table", "Truncate Table..."),
                        ActionOption("drop_object", "Drop Table..."),
                    ],
                )
            return (
                title,
                subtitle,
                [
                    ActionOption("open_data", "Open Data"),
                    ActionOption("view_ddl", "View DDL"),
                    ActionOption("copy_name", "Copy Qualified Name"),
                    ActionOption("gen_select", "Generate SELECT"),
                    ActionOption("drop_object", "Drop View..."),
                ],
            )
        if target.kind == "database":
            title = f"Actions: {target.name}"
            subtitle = f"{profile.name} | database ({'open' if target.connected else 'closed'})"
            actions: list[ActionOption] = []
            if not target.connected:
                actions.append(ActionOption("open_database", "Open Database"))
            else:
                actions.append(ActionOption("new_query", "New SQL Tab"))
                actions.append(ActionOption("disconnect_database", "Disconnect Database"))
            actions.extend(
                [
                    ActionOption("copy_name", "Copy Qualified Name"),
                    ActionOption("create_database", "Create Database..."),
                    ActionOption("drop_database", "Drop Database..."),
                ]
            )
            return (title, subtitle, actions)
        if target.kind == "schema":
            title = f"Actions: {target.schema}"
            if dialect == "mysql":
                return (
                    title,
                    f"{profile.name} | database",
                    [
                        ActionOption("new_query", "New SQL Tab"),
                        ActionOption("copy_name", "Copy Qualified Name"),
                        ActionOption("create_database", "Create Database..."),
                        ActionOption("drop_database", "Drop Database..."),
                    ],
                )
            scope = f"{target.database}.{target.schema}" if target.database else target.schema
            return (
                title,
                f"{profile.name} | schema {scope}",
                [
                    ActionOption("new_query", "New SQL Tab"),
                    ActionOption("copy_name", "Copy Qualified Name"),
                ],
            )
        title = f"Actions: {profile.name}"
        subtitle = f"{dialect} ({'connected' if target.connected else 'offline'})"
        if target.connected:
            actions = [ActionOption("new_query", "New SQL Tab")]
            if dialect in ("postgresql", "mysql"):
                actions.append(ActionOption("create_database", "Create Database..."))
            actions.extend(
                [
                    ActionOption("refresh_tree", "Refresh"),
                    ActionOption("edit_connection", "Edit Connection..."),
                    ActionOption("disconnect_connection", "Disconnect"),
                    ActionOption("delete_connection", "Delete Connection..."),
                ]
            )
            return (title, subtitle, actions)
        return (
            title,
            subtitle,
            [
                ActionOption("connect_connection", "Connect"),
                ActionOption("edit_connection", "Edit Connection..."),
                ActionOption("delete_connection", "Delete Connection..."),
            ],
        )

    def open_sidebar_actions(self, target: SidebarTarget) -> None:
        profile = self.profiles.get(target.connection_id)
        if profile is None:
            return
        title, subtitle, actions = self._build_sidebar_actions(target, profile)
        if not actions:
            return

        def _on_action(action_id: str | None) -> None:
            if action_id:
                self._dispatch_sidebar_action(target, action_id)

        self.push_screen(ObjectActionsModal(title, actions, subtitle=subtitle), _on_action)

    def _dispatch_sidebar_action(self, target: SidebarTarget, action_id: str) -> None:
        if action_id == "open_data":
            self.run_worker(
                self.open_table_tab(
                    target.connection_id,
                    target.schema,
                    target.name,
                    target.object_type,
                    database=target.database,
                    subtab_index=0,
                ),
                exclusive=False,
            )
        elif action_id == "view_ddl":
            self.run_worker(
                self.open_table_tab(
                    target.connection_id,
                    target.schema,
                    target.name,
                    target.object_type,
                    database=target.database,
                    subtab_index=4,
                ),
                exclusive=False,
            )
        elif action_id == "copy_name":
            profile = self.profiles.get(target.connection_id)
            if profile is None:
                return
            if target.kind == "object":
                qualified = qualify_table(target.schema, target.name, profile.dialect)
            elif target.kind == "database":
                qualified = quote_ident(target.name, profile.dialect)
            elif target.kind == "schema":
                qualified = quote_ident(target.schema, profile.dialect)
            else:
                return
            self.copy_to_clipboard(qualified)
            self.notify(f"Copied: {qualified}")
        elif action_id == "gen_select":
            self.run_worker(
                self._generate_object_sql(target, mode="select"),
                exclusive=False,
            )
        elif action_id == "gen_insert":
            self.run_worker(
                self._generate_object_sql(target, mode="insert"),
                exclusive=False,
            )
        elif action_id == "rename_table":
            self._prompt_rename_table(target)
        elif action_id == "truncate_table":
            self._prompt_truncate_table(target)
        elif action_id == "drop_object":
            self._prompt_drop_object(target)
        elif action_id == "create_database":
            self._prompt_create_database(target)
        elif action_id == "drop_database":
            self._prompt_drop_database(target)
        elif action_id == "open_database":
            self.run_worker(
                self.ensure_database_driver(target.connection_id, target.name),
                exclusive=False,
            )
        elif action_id == "disconnect_database":
            self.run_worker(
                self.disconnect_database(target.connection_id, target.name),
                exclusive=False,
            )
        elif action_id == "new_query":
            self.run_worker(
                self.open_query_tab(target.connection_id, database=target.database),
                exclusive=False,
            )
        elif action_id == "refresh_tree":
            self.run_worker(self.refresh_sidebar(), exclusive=False)
        elif action_id == "connect_connection":
            self.run_worker(
                self.connect_saved_profile(target.connection_id),
                exclusive=False,
            )
        elif action_id == "edit_connection":
            self.action_edit_connection(target.connection_id)
        elif action_id == "disconnect_connection":
            self.run_worker(
                self.disconnect_connection(target.connection_id),
                exclusive=False,
            )
        elif action_id == "delete_connection":
            self.request_delete_connection(target.connection_id)

    async def _generate_object_sql(
        self,
        target: SidebarTarget,
        *,
        mode: Literal["select", "insert"],
    ) -> None:
        driver = self._get_driver(target.connection_id, target.database)
        if driver is None:
            self.notify("Database connection is not open.", severity="error")
            return
        try:
            cols = await asyncio.to_thread(driver.get_columns, target.schema, target.name)
        except DatabaseError as exc:
            self.notify(f"Could not inspect '{target.name}': {exc}", severity="error")
            return
        if mode == "select":
            sql = build_select_template(
                driver.dialect, target.schema, target.name, [c.name for c in cols]
            )
        else:
            sql = build_insert_template(
                driver.dialect,
                target.schema,
                target.name,
                [(c.name, c.data_type, c.nullable) for c in cols],
            )
        await self.open_query_tab(
            target.connection_id,
            initial_sql=sql,
            database=target.database,
        )

    def _prompt_rename_table(self, target: SidebarTarget) -> None:
        driver = self._get_driver(target.connection_id, target.database)
        if driver is None:
            self.notify("Database connection is not open.", severity="error")
            return

        def _on_name(new_name: str | None) -> None:
            if not new_name:
                return
            sql, preview = build_rename_table_statement(
                driver.dialect, target.schema, target.name, new_name
            )

            def _on_confirm(confirmed: bool | None) -> None:
                if confirmed:
                    self.run_worker(
                        self._execute_rename_table(target, new_name, sql),
                        exclusive=False,
                    )

            self.push_screen(
                ConfirmSqlModal(
                    "Rename Table",
                    preview,
                    confirm_label="Rename",
                    confirm_classes="btn-danger",
                ),
                _on_confirm,
            )

        self.push_screen(
            SqlNameModal(
                f"Rename Table: {target.name}",
                label="New table name",
                initial_value=target.name,
                placeholder="new_table_name",
                confirm_label="Next",
                disallow_value=target.name,
                preview_builder=lambda n: build_rename_table_statement(
                    driver.dialect, target.schema, target.name, n
                )[1],
            ),
            _on_name,
        )

    async def _execute_rename_table(
        self,
        target: SidebarTarget,
        new_name: str,
        sql: str,
    ) -> None:
        driver = self._get_driver(target.connection_id, target.database)
        if driver is None:
            self.notify("Database connection is not open.", severity="error")
            return
        try:
            await asyncio.to_thread(driver.execute_ddl, sql)
        except DatabaseError as exc:
            self.notify(f"Rename table failed: {exc}", severity="error")
            return
        await self._close_tabs_matching(
            target.connection_id,
            database=target.database,
            schema=target.schema,
            table_name=target.name,
        )
        await self.refresh_sidebar(
            focus_key=("object", target.connection_id, target.database, target.schema, new_name)
        )
        self.save_workspace()
        self.notify(f"Renamed table {target.name} -> {new_name}.")

    def _prompt_truncate_table(self, target: SidebarTarget) -> None:
        driver = self._get_driver(target.connection_id, target.database)
        if driver is None:
            self.notify("Database connection is not open.", severity="error")
            return
        sql, preview = build_truncate_table_statement(
            driver.dialect, target.schema, target.name
        )

        def _on_confirm(confirmed: bool | None) -> None:
            if confirmed:
                self.run_worker(
                    self._execute_truncate_table(target, sql),
                    exclusive=False,
                )

        self.push_screen(
            ConfirmSqlModal(
                f"Truncate Table: {target.name}",
                preview,
                confirm_label="Truncate",
                confirm_classes="btn-danger",
            ),
            _on_confirm,
        )

    async def _execute_truncate_table(self, target: SidebarTarget, sql: str) -> None:
        driver = self._get_driver(target.connection_id, target.database)
        if driver is None:
            self.notify("Database connection is not open.", severity="error")
            return
        try:
            await asyncio.to_thread(driver.execute_ddl, sql)
        except DatabaseError as exc:
            self.notify(f"Truncate table failed: {exc}", severity="error")
            return
        open_pane = self._find_open_table_pane(
            target.connection_id, target.database, target.schema, target.name
        )
        if open_pane is not None:
            await open_pane.reload_all()
        await self.refresh_sidebar(
            focus_key=("object", target.connection_id, target.database, target.schema, target.name)
        )
        self.notify(
            f"Truncated table {qualify_table(target.schema, target.name, driver.dialect)}."
        )

    def _prompt_drop_object(self, target: SidebarTarget) -> None:
        driver = self._get_driver(target.connection_id, target.database)
        if driver is None:
            self.notify("Database connection is not open.", severity="error")
            return
        sql, preview = build_drop_object_statement(
            driver.dialect, target.schema, target.name, target.object_type
        )
        kind_title = "View" if target.object_type == "view" else "Table"

        def _on_confirm(confirmed: bool | None) -> None:
            if confirmed:
                self.run_worker(
                    self._execute_drop_object(target, sql),
                    exclusive=False,
                )

        self.push_screen(
            ConfirmSqlModal(
                f"Drop {kind_title}: {target.name}",
                preview,
                confirm_label="Drop",
                confirm_classes="btn-danger",
            ),
            _on_confirm,
        )

    async def _execute_drop_object(self, target: SidebarTarget, sql: str) -> None:
        driver = self._get_driver(target.connection_id, target.database)
        if driver is None:
            self.notify("Database connection is not open.", severity="error")
            return
        try:
            await asyncio.to_thread(driver.execute_ddl, sql)
        except DatabaseError as exc:
            self.notify(f"Drop {target.object_type} failed: {exc}", severity="error")
            return
        await self._close_tabs_matching(
            target.connection_id,
            database=target.database,
            schema=target.schema,
            table_name=target.name,
        )
        await self.refresh_sidebar(
            focus_key=("schema", target.connection_id, target.database, target.schema, "")
        )
        self.save_workspace()
        self.notify(
            f"Dropped {target.object_type} "
            f"{qualify_table(target.schema, target.name, driver.dialect)}."
        )

    def _prompt_create_database(self, target: SidebarTarget) -> None:
        primary = self.drivers.get(target.connection_id)
        if primary is None or primary.dialect not in ("postgresql", "mysql"):
            return

        def _on_name(db_name: str | None) -> None:
            if db_name:
                self.run_worker(
                    self._execute_create_database(target.connection_id, db_name),
                    exclusive=False,
                )

        self.push_screen(
            SqlNameModal(
                "Create Database",
                label="Database name",
                placeholder="new_database",
                confirm_label="Create",
                preview_builder=lambda n: build_create_database_statement(primary.dialect, n)[1],
            ),
            _on_name,
        )

    async def _execute_create_database(self, connection_id: str, db_name: str) -> None:
        primary = self.drivers.get(connection_id)
        if primary is None or primary.dialect not in ("postgresql", "mysql"):
            return
        sql, _ = build_create_database_statement(primary.dialect, db_name)
        try:
            await asyncio.to_thread(primary.execute_ddl, sql, autocommit=True)
        except DatabaseError as exc:
            self.notify(f"Create database failed: {exc}", severity="error")
            return
        focus_key: NodeKey = (
            ("database", connection_id, db_name, "", db_name)
            if primary.supports_multi_database
            else ("schema", connection_id, "", db_name, "")
        )
        await self.refresh_sidebar(focus_key=focus_key)
        self.notify(f"Created database {db_name}.")

    def _prompt_drop_database(self, target: SidebarTarget) -> None:
        db_name = target.name if target.kind == "database" else target.schema
        primary = self.drivers.get(target.connection_id)
        if primary is None or primary.dialect not in ("postgresql", "mysql") or not db_name:
            return
        sql, preview = build_drop_database_statement(primary.dialect, db_name)

        def _on_confirm(confirmed: bool | None) -> None:
            if confirmed:
                self.run_worker(
                    self._execute_drop_database(target.connection_id, db_name, sql),
                    exclusive=False,
                )

        self.push_screen(
            ConfirmSqlModal(
                f"Drop Database: {db_name}",
                preview,
                confirm_label="Drop",
                confirm_classes="btn-danger",
            ),
            _on_confirm,
        )

    async def _execute_drop_database(
        self,
        connection_id: str,
        db_name: str,
        sql: str,
    ) -> None:
        primary = self.drivers.get(connection_id)
        if primary is None or primary.dialect not in ("postgresql", "mysql"):
            return
        if primary.supports_multi_database:
            key: DbKey = (connection_id, db_name)
            if key in self.db_drivers:
                siblings = [
                    drv
                    for k, drv in self.db_drivers.items()
                    if k[0] == connection_id and k[1] != db_name
                ]
                if siblings:
                    exec_driver = siblings[0]
                else:
                    all_dbs = self.server_databases.get(connection_id, [])
                    candidates = [d for d in all_dbs if d != db_name]
                    if not candidates:
                        self.notify(
                            "Cannot drop the only database on this server.",
                            severity="error",
                        )
                        return
                    fallback_db = "postgres" if "postgres" in candidates else candidates[0]
                    try:
                        fallback_drv = await asyncio.to_thread(primary.open_database, fallback_db)
                    except DatabaseError as exc:
                        self.notify(
                            f"Could not switch to '{fallback_db}' before drop: {exc}",
                            severity="error",
                        )
                        return
                    self.db_drivers[(connection_id, fallback_db)] = fallback_drv
                    self.drivers[connection_id] = fallback_drv
                    exec_driver = fallback_drv
                old_drv = self.db_drivers.pop(key, None)
                if self.drivers.get(connection_id) is old_drv:
                    self.drivers[connection_id] = exec_driver
                await self._close_tabs_matching(connection_id, database=db_name)
                if old_drv is not None:
                    await asyncio.to_thread(_close_unique_drivers, [old_drv])
                self.catalogs.pop(key, None)
                self.schema_objects.pop(key, None)
            else:
                exec_driver = primary
            try:
                await asyncio.to_thread(exec_driver.execute_ddl, sql, autocommit=True)
            except DatabaseError as exc:
                self.notify(f"Drop database failed: {exc}", severity="error")
                await self.refresh_sidebar()
                self.save_workspace()
                return
            await self.refresh_sidebar(focus_key=("connection", connection_id, "", "", ""))
            self.save_workspace()
            self.notify(f"Dropped database {db_name}.")
            return

        try:
            await asyncio.to_thread(primary.execute_ddl, sql, autocommit=True)
        except DatabaseError as exc:
            self.notify(f"Drop database failed: {exc}", severity="error")
            return
        await self._close_tabs_matching(connection_id, schema=db_name)
        await self.refresh_sidebar(focus_key=("connection", connection_id, "", "", ""))
        self.save_workspace()
        self.notify(f"Dropped database {db_name}.")

    def on_button_pressed(self, event: Button.Pressed) -> None:
        if event.button.id == "btn-welcome-conn":
            self.action_new_connection()
