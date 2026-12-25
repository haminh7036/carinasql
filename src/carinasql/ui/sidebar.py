"""Schema browser sidebar widget."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Literal

from rich.text import Text
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal
from textual.message import Message
from textual.widget import Widget
from textual.widgets import Button, Tree

from carinasql.config import ConnectionProfile
from carinasql.db import TableObject


@dataclass(slots=True)
class SchemaSnapshot:
    profile: ConnectionProfile
    schemas: dict[str, list[TableObject]]
    connected: bool = True
    databases: list[str] = field(default_factory=list)
    active_database: str = ""


@dataclass(slots=True)
class _NodeData:
    kind: Literal["connection", "database", "schema", "group", "object"]
    connection_id: str
    schema: str = ""
    name: str = ""
    object_type: Literal["table", "view"] = "table"
    connected: bool = True


class Sidebar(Widget):
    """Left sidebar with connection actions and schema/table tree."""

    BINDINGS = [
        Binding("e", "edit_highlighted_connection", "Edit"),
        Binding("d", "disconnect_highlighted_connection", "Disconnect"),
        Binding("delete", "delete_highlighted_connection", "Delete"),
        Binding("slash", "quick_jump", "Jump"),
    ]

    class NewConnectionRequested(Message):
        """Posted when user requests a new connection."""

    class NewQueryRequested(Message):
        """Posted when user requests a new SQL query tab."""

        def __init__(self, connection_id: str | None) -> None:
            self.connection_id = connection_id
            super().__init__()

    class RefreshTreeRequested(Message):
        """Posted when user clicks Refresh."""

    class ConnectionConnectRequested(Message):
        """Posted when user selects an offline saved connection."""

        def __init__(self, connection_id: str) -> None:
            self.connection_id = connection_id
            super().__init__()

    class ConnectionEditRequested(Message):
        """Posted when user presses edit on a connection node."""

        def __init__(self, connection_id: str) -> None:
            self.connection_id = connection_id
            super().__init__()

    class ConnectionDisconnectRequested(Message):
        """Posted when user disconnects an active connection node."""

        def __init__(self, connection_id: str) -> None:
            self.connection_id = connection_id
            super().__init__()

    class ConnectionDeleteRequested(Message):
        """Posted when user deletes a saved connection node."""

        def __init__(self, connection_id: str) -> None:
            self.connection_id = connection_id
            super().__init__()

    class QuickJumpRequested(Message):
        """Posted when user presses '/' in the schema sidebar."""

    class DatabaseSwitchRequested(Message):
        """Posted when user selects an inactive database node."""

        def __init__(self, connection_id: str, database: str) -> None:
            self.connection_id = connection_id
            self.database = database
            super().__init__()

    class TableOpenRequested(Message):
        """Posted when user selects a table or view node."""

        def __init__(
            self,
            connection_id: str,
            schema: str,
            table_name: str,
            object_type: Literal["table", "view"],
        ) -> None:
            self.connection_id = connection_id
            self.schema = schema
            self.table_name = table_name
            self.object_type = object_type
            super().__init__()

    def __init__(self, *, id: str = "sidebar") -> None:
        super().__init__(id=id)
        self._active_connection_id: str | None = None

    def compose(self) -> ComposeResult:
        with Horizontal(id="sidebar-actions"):
            yield Button("+Conn", id="btn-sidebar-conn")
            yield Button("+SQL", id="btn-sidebar-sql")
            yield Button("Reload", id="btn-sidebar-refresh")
        tree: Tree[_NodeData | None] = Tree("Connections", id="schema-tree")
        tree.show_root = False
        tree.guide_depth = 2
        yield tree

    def populate(self, snapshots: list[SchemaSnapshot]) -> None:
        """Rebuild the schema tree from loaded connection snapshots."""
        tree = self.query_one("#schema-tree", Tree)
        tree.clear()
        for snap in snapshots:
            short_dialect = "pg" if snap.profile.dialect == "postgresql" else snap.profile.dialect
            if snap.connected:
                conn_label = Text(f"{snap.profile.name} [{short_dialect}]")
            else:
                conn_label = Text(f"{snap.profile.name} [{short_dialect}] (offline)")
            conn_node = tree.root.add(
                conn_label,
                data=_NodeData(
                    kind="connection",
                    connection_id=snap.profile.id,
                    connected=snap.connected,
                ),
                expand=snap.connected,
            )
            if not snap.connected:
                continue
            if snap.databases:
                for db_name in snap.databases:
                    if db_name == snap.active_database:
                        db_node = conn_node.add(
                            Text(f"{db_name} (active)"),
                            data=_NodeData(
                                kind="database",
                                connection_id=snap.profile.id,
                                name=db_name,
                                connected=True,
                            ),
                            expand=True,
                        )
                        self._add_schema_nodes(db_node, snap.profile.id, snap.schemas)
                    else:
                        conn_node.add_leaf(
                            Text(db_name),
                            data=_NodeData(
                                kind="database",
                                connection_id=snap.profile.id,
                                name=db_name,
                                connected=False,
                            ),
                        )
            else:
                self._add_schema_nodes(conn_node, snap.profile.id, snap.schemas)

        connected_ids = [snap.profile.id for snap in snapshots if snap.connected]
        if self._active_connection_id not in connected_ids:
            self._active_connection_id = connected_ids[0] if connected_ids else None

    def _add_schema_nodes(
        self,
        parent: Any,
        connection_id: str,
        schemas: dict[str, list[TableObject]],
    ) -> None:
        for schema_name, objects in schemas.items():
            schema_node = parent.add(
                schema_name,
                data=_NodeData(
                    kind="schema",
                    connection_id=connection_id,
                    schema=schema_name,
                ),
                expand=True,
            )
            tables = [o for o in objects if o.object_type == "table"]
            views = [o for o in objects if o.object_type == "view"]
            if tables:
                tbl_group = schema_node.add(
                    f"Tables ({len(tables)})",
                    data=_NodeData(
                        kind="group",
                        connection_id=connection_id,
                        schema=schema_name,
                        name="tables",
                    ),
                    expand=True,
                )
                for tbl in tables:
                    tbl_group.add_leaf(
                        tbl.name,
                        data=_NodeData(
                            kind="object",
                            connection_id=connection_id,
                            schema=tbl.schema,
                            name=tbl.name,
                            object_type="table",
                        ),
                    )
            if views:
                view_group = schema_node.add(
                    f"Views ({len(views)})",
                    data=_NodeData(
                        kind="group",
                        connection_id=connection_id,
                        schema=schema_name,
                        name="views",
                    ),
                    expand=True,
                )
                for view in views:
                    view_group.add_leaf(
                        view.name,
                        data=_NodeData(
                            kind="object",
                            connection_id=connection_id,
                            schema=view.schema,
                            name=view.name,
                            object_type="view",
                        ),
                    )

    def action_edit_highlighted_connection(self) -> None:
        tree = self.query_one("#schema-tree", Tree)
        node = tree.cursor_node
        if node is not None and node.data is not None and node.data.kind == "connection":
            self.post_message(self.ConnectionEditRequested(node.data.connection_id))

    def action_disconnect_highlighted_connection(self) -> None:
        tree = self.query_one("#schema-tree", Tree)
        node = tree.cursor_node
        if (
            node is not None
            and node.data is not None
            and node.data.kind == "connection"
            and node.data.connected
        ):
            self.post_message(self.ConnectionDisconnectRequested(node.data.connection_id))

    def action_delete_highlighted_connection(self) -> None:
        tree = self.query_one("#schema-tree", Tree)
        node = tree.cursor_node
        if node is not None and node.data is not None and node.data.kind == "connection":
            self.post_message(self.ConnectionDeleteRequested(node.data.connection_id))

    def action_quick_jump(self) -> None:
        self.post_message(self.QuickJumpRequested())

    def on_button_pressed(self, event: Button.Pressed) -> None:
        if event.button.id == "btn-sidebar-conn":
            self.post_message(self.NewConnectionRequested())
        elif event.button.id == "btn-sidebar-sql":
            self.post_message(self.NewQueryRequested(self._active_connection_id))
        elif event.button.id == "btn-sidebar-refresh":
            self.post_message(self.RefreshTreeRequested())

    def on_tree_node_highlighted(self, event: Tree.NodeHighlighted[_NodeData | None]) -> None:
        data = event.node.data
        if data is not None:
            self._active_connection_id = data.connection_id

    def on_tree_node_selected(self, event: Tree.NodeSelected[_NodeData | None]) -> None:
        data = event.node.data
        if data is None:
            return
        self._active_connection_id = data.connection_id
        if data.kind == "connection" and not data.connected:
            self.post_message(self.ConnectionConnectRequested(data.connection_id))
        elif data.kind == "database" and not data.connected:
            self.post_message(self.DatabaseSwitchRequested(data.connection_id, data.name))
        elif data.kind == "object":
            self.post_message(
                self.TableOpenRequested(
                    connection_id=data.connection_id,
                    schema=data.schema,
                    table_name=data.name,
                    object_type=data.object_type,
                )
            )
