"""Schema browser sidebar widget."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

from rich.text import Text
from textual.app import ComposeResult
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


@dataclass(slots=True)
class _NodeData:
    kind: Literal["connection", "schema", "group", "object"]
    connection_id: str
    schema: str = ""
    name: str = ""
    object_type: Literal["table", "view"] = "table"


class Sidebar(Widget):
    """Left sidebar with connection actions and schema/table tree."""

    class NewConnectionRequested(Message):
        """Posted when user requests a new connection."""

    class NewQueryRequested(Message):
        """Posted when user requests a new SQL query tab."""

        def __init__(self, connection_id: str | None) -> None:
            self.connection_id = connection_id
            super().__init__()

    class RefreshTreeRequested(Message):
        """Posted when user clicks Refresh."""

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
            conn_label = Text(f"{snap.profile.name} [{snap.profile.dialect}]")
            conn_node = tree.root.add(
                conn_label,
                data=_NodeData(kind="connection", connection_id=snap.profile.id),
                expand=True,
            )
            for schema_name, objects in snap.schemas.items():
                schema_node = conn_node.add(
                    schema_name,
                    data=_NodeData(
                        kind="schema",
                        connection_id=snap.profile.id,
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
                            connection_id=snap.profile.id,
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
                                connection_id=snap.profile.id,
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
                            connection_id=snap.profile.id,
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
                                connection_id=snap.profile.id,
                                schema=view.schema,
                                name=view.name,
                                object_type="view",
                            ),
                        )

        if snapshots and self._active_connection_id is None:
            self._active_connection_id = snapshots[0].profile.id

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
        if data.kind == "object":
            self.post_message(
                self.TableOpenRequested(
                    connection_id=data.connection_id,
                    schema=data.schema,
                    table_name=data.name,
                    object_type=data.object_type,
                )
            )
