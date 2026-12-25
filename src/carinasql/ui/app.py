"""Main Textual application for CarinaSQL."""

from __future__ import annotations

import asyncio
from typing import Literal

from rich.text import Text
from textual.app import App, ComposeResult
from textual.containers import Horizontal, Vertical
from textual.widgets import Button, Footer, Header, Static, TabbedContent, TabPane

from carinasql import APP_NAME, __version__
from carinasql.config import ConnectionProfile, ConnectionStore
from carinasql.db import DatabaseDriver, DatabaseError, create_driver
from carinasql.sql_utils import sanitize_dom_id
from carinasql.ui.modals import ConnectionModal
from carinasql.ui.sidebar import SchemaSnapshot, Sidebar
from carinasql.ui.tabs.query_tab import QueryTabPane
from carinasql.ui.tabs.table_tab import TableTabPane


class CarinaApp(App[None]):
    """Multi-tab SQL database management TUI."""

    TITLE = APP_NAME
    SUB_TITLE = f"v{__version__}"
    CSS_PATH = "app.tcss"

    BINDINGS = [
        ("ctrl+t", "new_query_tab", "New SQL Tab"),
        ("ctrl+w", "close_active_tab", "Close Tab"),
        ("ctrl+n", "new_connection", "New Connection"),
        ("ctrl+b", "toggle_sidebar", "Sidebar"),
        ("ctrl+left", "prev_tab", "Prev Tab"),
        ("ctrl+right", "next_tab", "Next Tab"),
        ("ctrl+pageup", "prev_tab", "Prev Tab"),
        ("ctrl+pagedown", "next_tab", "Next Tab"),
        ("alt+1", "switch_tab_index(0)", "Tab 1"),
        ("alt+2", "switch_tab_index(1)", "Tab 2"),
        ("alt+3", "switch_tab_index(2)", "Tab 3"),
        ("alt+4", "switch_tab_index(3)", "Tab 4"),
        ("alt+5", "switch_tab_index(4)", "Tab 5"),
        ("alt+6", "switch_tab_index(5)", "Tab 6"),
        ("alt+7", "switch_tab_index(6)", "Tab 7"),
        ("alt+8", "switch_tab_index(7)", "Tab 8"),
        ("alt+9", "switch_tab_index(8)", "Tab 9"),
        ("ctrl+q", "quit", "Quit"),
    ]

    def __init__(
        self,
        *,
        initial_profile: ConnectionProfile | None = None,
        store: ConnectionStore | None = None,
        persist_initial: bool = False,
    ) -> None:
        super().__init__()
        self._initial_profile = initial_profile
        self._persist_initial = persist_initial
        self.store = store if store is not None else ConnectionStore()
        self.drivers: dict[str, DatabaseDriver] = {}
        self.profiles: dict[str, ConnectionProfile] = {}
        self._tab_order: list[str] = []
        self._query_counter = 0

    def compose(self) -> ComposeResult:
        yield Header()
        with Horizontal(id="main-layout"):
            yield Sidebar(id="sidebar")
            with TabbedContent(id="workspace-tabs"):
                with TabPane("Welcome", id="welcome-tab"):
                    with Vertical(id="welcome-pane"):
                        yield Static(
                            Text(
                                "  ✦\n"
                                "   ╲\n"
                                "    ●─────●──╮\n"
                                "     ╲       ●\n"
                                "      ●     ╱\n"
                                "       ╲   ●\n"
                                "     ★──●─╯",
                            ),
                            classes="welcome-banner",
                        )
                        yield Static(f"{APP_NAME} v{__version__}", classes="welcome-title")
                        yield Static(
                            "Open multiple table tabs and SQL query tabs side by side.\n"
                            "Press Ctrl+N to add a connection, Ctrl+T for a new SQL tab, "
                            "Ctrl+W to close the active tab.",
                            classes="welcome-body",
                        )
                        yield Static(
                            "Keys:\n"
                            "  Ctrl+N         New connection\n"
                            "  Ctrl+T         New SQL query tab\n"
                            "  Ctrl+W         Close active tab\n"
                            "  Ctrl+B         Toggle sidebar\n"
                            "  Ctrl+Left/Right  Switch tabs (or Alt+1..9)\n"
                            "  F5 / Ctrl+R    Run SQL in active query tab\n"
                            "  Enter on cell  Edit cell (requires primary key)",
                            classes="welcome-body",
                        )
                        with Horizontal(classes="welcome-actions"):
                            yield Button("New Connection", id="btn-welcome-conn", variant="primary")
        yield Footer()

    @property
    def _workspace_tabs(self) -> TabbedContent:
        return self.query_one("#workspace-tabs", TabbedContent)

    async def on_mount(self) -> None:
        self._tab_order.append("welcome-tab")
        if self._initial_profile is not None:
            connected = await self.connect_profile(
                self._initial_profile, persist=self._persist_initial
            )
            if connected:
                await self.open_query_tab(self._initial_profile.id)

    def on_unmount(self) -> None:
        for driver in list(self.drivers.values()):
            try:
                driver.close()
            except Exception:
                pass
        self.drivers.clear()

    async def connect_profile(self, profile: ConnectionProfile, *, persist: bool = True) -> bool:
        driver = create_driver(profile)
        try:
            await asyncio.to_thread(driver.connect)
        except DatabaseError as exc:
            self.notify(f"Connection failed: {exc}", severity="error")
            return False

        old_driver = self.drivers.get(profile.id)
        if old_driver is not None:
            try:
                old_driver.close()
            except Exception:
                pass

        self.drivers[profile.id] = driver
        self.profiles[profile.id] = profile
        if persist:
            try:
                self.store.upsert(profile)
            except OSError as exc:
                self.notify(f"Could not save profile: {exc}", severity="warning")

        await self.refresh_sidebar()
        self.notify(f"Connected: {profile.name} ({profile.dialect})")
        return True

    async def refresh_sidebar(self) -> None:
        snapshots: list[SchemaSnapshot] = []
        for conn_id, driver in list(self.drivers.items()):
            profile = self.profiles[conn_id]
            try:
                schema_names = await asyncio.to_thread(driver.list_schemas)
                schema_map = {}
                for schema_name in schema_names:
                    objs = await asyncio.to_thread(driver.list_objects, schema_name)
                    schema_map[schema_name] = objs
                snapshots.append(SchemaSnapshot(profile=profile, schemas=schema_map))
            except DatabaseError as exc:
                self.notify(f"Introspection failed for {profile.name}: {exc}", severity="error")
        self.query_one("#sidebar", Sidebar).populate(snapshots)

    def _active_connection_id(self) -> str | None:
        tabs = self._workspace_tabs
        active_id = tabs.active
        if active_id:
            try:
                pane = tabs.get_pane(active_id)
                if isinstance(pane, (TableTabPane, QueryTabPane)):
                    return pane.connection_id
            except Exception:
                pass
        if self.drivers:
            return next(iter(self.drivers.keys()))
        return None

    async def open_table_tab(
        self,
        connection_id: str,
        schema: str,
        table_name: str,
        object_type: Literal["table", "view"] = "table",
    ) -> None:
        driver = self.drivers.get(connection_id)
        if driver is None:
            self.notify("Connection is not active.", severity="error")
            return

        pane_id = sanitize_dom_id("tbl", connection_id, schema, table_name)
        tabs = self._workspace_tabs
        if pane_id in self._tab_order:
            tabs.active = pane_id
            return

        title = f"{table_name}" if len(self.drivers) == 1 else f"{driver.profile.name}.{table_name}"
        pane = TableTabPane(
            pane_id=pane_id,
            title=title,
            connection_id=connection_id,
            driver=driver,
            schema=schema,
            table_name=table_name,
            object_type=object_type,
        )
        await tabs.add_pane(pane)
        self._tab_order.append(pane_id)
        tabs.active = pane_id

    async def open_query_tab(
        self,
        connection_id: str | None = None,
        initial_sql: str = "",
    ) -> None:
        conn_id = connection_id or self._active_connection_id()
        if not conn_id or conn_id not in self.drivers:
            self.notify("Connect to a database first (Ctrl+N).", severity="warning")
            return

        driver = self.drivers[conn_id]
        self._query_counter += 1
        pane_id = f"query-tab-{self._query_counter}"
        title = f"Query {self._query_counter}"
        pane = QueryTabPane(
            pane_id=pane_id,
            title=title,
            connection_id=conn_id,
            driver=driver,
            initial_sql=initial_sql,
        )
        tabs = self._workspace_tabs
        await tabs.add_pane(pane)
        self._tab_order.append(pane_id)
        tabs.active = pane_id

    async def action_new_query_tab(self) -> None:
        await self.open_query_tab()

    async def action_close_active_tab(self) -> None:
        tabs = self._workspace_tabs
        active_id = tabs.active
        if not active_id or active_id not in self._tab_order:
            return
        idx = self._tab_order.index(active_id)
        self._tab_order.pop(idx)
        await tabs.remove_pane(active_id)
        if self._tab_order:
            next_idx = min(idx, len(self._tab_order) - 1)
            tabs.active = self._tab_order[next_idx]

    def action_new_connection(self) -> None:
        def _on_saved(profile: ConnectionProfile | None) -> None:
            if profile is not None:
                self.run_worker(self.connect_profile(profile, persist=True), exclusive=False)

        self.push_screen(ConnectionModal(), _on_saved)

    def action_toggle_sidebar(self) -> None:
        sidebar = self.query_one("#sidebar", Sidebar)
        sidebar.toggle_class("hidden")

    def action_prev_tab(self) -> None:
        if len(self._tab_order) <= 1:
            return
        tabs = self._workspace_tabs
        try:
            idx = self._tab_order.index(tabs.active)
        except ValueError:
            idx = 0
        tabs.active = self._tab_order[(idx - 1) % len(self._tab_order)]

    def action_next_tab(self) -> None:
        if len(self._tab_order) <= 1:
            return
        tabs = self._workspace_tabs
        try:
            idx = self._tab_order.index(tabs.active)
        except ValueError:
            idx = 0
        tabs.active = self._tab_order[(idx + 1) % len(self._tab_order)]

    def action_switch_tab_index(self, index: int) -> None:
        if 0 <= index < len(self._tab_order):
            self._workspace_tabs.active = self._tab_order[index]

    async def on_sidebar_new_connection_requested(
        self, _: Sidebar.NewConnectionRequested
    ) -> None:
        self.action_new_connection()

    async def on_sidebar_new_query_requested(
        self, event: Sidebar.NewQueryRequested
    ) -> None:
        await self.open_query_tab(event.connection_id)

    async def on_sidebar_refresh_tree_requested(
        self, _: Sidebar.RefreshTreeRequested
    ) -> None:
        await self.refresh_sidebar()

    async def on_sidebar_table_open_requested(
        self, event: Sidebar.TableOpenRequested
    ) -> None:
        await self.open_table_tab(
            connection_id=event.connection_id,
            schema=event.schema,
            table_name=event.table_name,
            object_type=event.object_type,
        )

    def on_button_pressed(self, event: Button.Pressed) -> None:
        if event.button.id == "btn-welcome-conn":
            self.action_new_connection()
