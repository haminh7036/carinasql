# Copyright (C) 2026 Minh Ha
# SPDX-License-Identifier: GPL-3.0-or-later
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
from carinasql.db import SchemaObject, TableObject
from carinasql.ui.helpers import format_env_tags

NodeKey = tuple[str, str, str, str, str]

_EXTENDED_GROUPS: tuple[tuple[str, str, str], ...] = (
    ("materialized_view", "Mat Views", "matviews"),
    ("function", "Functions", "functions"),
    ("procedure", "Procedures", "procedures"),
    ("trigger", "Triggers", "triggers"),
    ("sequence", "Sequences", "sequences"),
)


@dataclass(slots=True)
class SchemaSnapshot:
    profile: ConnectionProfile
    schemas: dict[str, list[TableObject]] = field(default_factory=dict)
    extended_schemas: dict[str, list[SchemaObject]] = field(default_factory=dict)
    connected: bool = True
    databases: list[str] = field(default_factory=list)
    database_schemas: dict[str, dict[str, list[TableObject]]] = field(default_factory=dict)
    database_extended_schemas: dict[str, dict[str, list[SchemaObject]]] = field(
        default_factory=dict
    )


@dataclass(slots=True)
class SidebarTarget:
    kind: Literal["connection", "database", "schema", "object", "ext_object"]
    connection_id: str
    database: str = ""
    schema: str = ""
    name: str = ""
    object_type: Literal["table", "view"] = "table"
    ext_object: SchemaObject | None = None
    connected: bool = True


@dataclass(slots=True)
class _NodeData:
    kind: Literal["connection", "database", "schema", "group", "object", "ext_object"]
    connection_id: str
    database: str = ""
    schema: str = ""
    name: str = ""
    object_type: Literal["table", "view"] = "table"
    ext_object: SchemaObject | None = None
    connected: bool = True


def _node_key(data: _NodeData) -> NodeKey:
    if data.kind == "ext_object" and data.ext_object is not None:
        ext = data.ext_object
        qualifier = ext.specific_name or ext.table_name
        return (
            data.kind,
            data.connection_id,
            data.database,
            data.schema,
            f"{ext.object_type}:{ext.name}:{qualifier}",
        )
    return (data.kind, data.connection_id, data.database, data.schema, data.name)


class Sidebar(Widget):
    """Left sidebar with connection actions and schema/table tree."""

    COMPONENT_CLASSES = {
        "sidebar--env-dev",
        "sidebar--env-stg",
        "sidebar--env-prod",
        "sidebar--readonly",
    }

    BINDINGS = [
        Binding("a", "open_actions", "Actions"),
        Binding("m", "open_actions", "Actions", show=False),
        Binding("e", "edit_highlighted_connection", "Edit"),
        Binding("d", "disconnect_highlighted_connection", "Disconnect"),
        Binding("delete", "delete_highlighted_connection", "Delete", show=False),
        Binding("slash", "quick_jump", "Jump", show=False),
        Binding("right", "expand_or_enter", "Expand", show=False),
        Binding("left", "collapse_or_parent", "Collapse", show=False),
    ]

    class NewConnectionRequested(Message):
        """Posted when user requests a new connection."""

    class NewQueryRequested(Message):
        """Posted when user requests a new SQL query tab."""

        def __init__(self, connection_id: str | None, database: str = "") -> None:
            self.connection_id = connection_id
            self.database = database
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

    class ObjectActionsRequested(Message):
        """Posted when user opens the action menu on a sidebar tree node."""

        def __init__(self, target: SidebarTarget) -> None:
            self.target = target
            super().__init__()

    class DatabaseOpenRequested(Message):
        """Posted when user expands an unopened database node."""

        def __init__(self, connection_id: str, database: str) -> None:
            self.connection_id = connection_id
            self.database = database
            super().__init__()

    class DatabaseDisconnectRequested(Message):
        """Posted when user disconnects an open database node."""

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
            database: str = "",
        ) -> None:
            self.connection_id = connection_id
            self.schema = schema
            self.table_name = table_name
            self.object_type = object_type
            self.database = database
            super().__init__()

    class ExtendedObjectSelected(Message):
        """Posted when user selects a routine, trigger, materialized view, or sequence."""

        def __init__(
            self,
            connection_id: str,
            obj: SchemaObject,
            database: str = "",
        ) -> None:
            self.connection_id = connection_id
            self.obj = obj
            self.database = database
            super().__init__()

    def __init__(self, *, id: str = "sidebar") -> None:
        super().__init__(id=id)
        self._active_connection_id: str | None = None
        self._active_database: str = ""

    @property
    def active_target(self) -> tuple[str | None, str]:
        return (self._active_connection_id, self._active_database)

    def compose(self) -> ComposeResult:
        with Horizontal(id="sidebar-actions"):
            yield Button("+Conn", id="btn-sidebar-conn")
            yield Button("+SQL", id="btn-sidebar-sql")
            yield Button("Reload", id="btn-sidebar-refresh")
        tree: Tree[_NodeData | None] = Tree("Connections", id="schema-tree")
        tree.show_root = False
        tree.guide_depth = 2
        yield tree

    def _capture_tree_state(
        self,
        tree: Tree[_NodeData | None],
    ) -> tuple[set[NodeKey], set[NodeKey], set[NodeKey], set[NodeKey], NodeKey | None]:
        seen_keys: set[NodeKey] = set()
        expanded_keys: set[NodeKey] = set()
        prev_connected_conn_keys: set[NodeKey] = set()
        prev_connected_db_keys: set[NodeKey] = set()

        def _walk(node: Any) -> None:
            for child in node.children:
                data = child.data
                if data is not None:
                    key = _node_key(data)
                    seen_keys.add(key)
                    if child.is_expanded:
                        expanded_keys.add(key)
                    if data.kind == "connection" and data.connected:
                        prev_connected_conn_keys.add(key)
                    elif data.kind == "database" and data.connected:
                        prev_connected_db_keys.add(key)
                _walk(child)

        _walk(tree.root)
        cursor_node = tree.cursor_node
        prev_cursor_key = (
            _node_key(cursor_node.data)
            if cursor_node is not None and cursor_node.data is not None
            else None
        )
        return (
            seen_keys,
            expanded_keys,
            prev_connected_conn_keys,
            prev_connected_db_keys,
            prev_cursor_key,
        )

    def populate(
        self,
        snapshots: list[SchemaSnapshot],
        *,
        focus_key: NodeKey | None = None,
    ) -> None:
        """Rebuild the schema tree while preserving expansion state and cursor position."""
        tree = self.query_one("#schema-tree", Tree)
        (
            seen_keys,
            expanded_keys,
            prev_connected_conn_keys,
            prev_connected_db_keys,
            prev_cursor_key,
        ) = self._capture_tree_state(tree)
        node_by_key: dict[NodeKey, Any] = {}

        tree.clear()
        for snap in snapshots:
            tags = format_env_tags(snap.profile)
            short_dialect = "pg" if snap.profile.dialect == "postgresql" else snap.profile.dialect
            if tags:
                base_label = snap.profile.name
            else:
                base_label = f"{snap.profile.name} [{short_dialect}]"
            conn_label = Text(base_label if snap.connected else f"{base_label} (offline)")
            style_map = {
                "env-dev": "sidebar--env-dev",
                "env-stg": "sidebar--env-stg",
                "env-prod": "sidebar--env-prod",
                "env-ro": "sidebar--readonly",
            }
            for tag_text, css_cls in tags:
                comp = style_map.get(css_cls)
                tag_style = self.get_component_rich_style(comp, partial=True) if comp else ""
                conn_label.append(" ")
                conn_label.append(tag_text, style=tag_style)
            conn_data = _NodeData(
                kind="connection",
                connection_id=snap.profile.id,
                connected=snap.connected,
            )
            conn_key = _node_key(conn_data)
            expand_conn = snap.connected and (
                conn_key not in prev_connected_conn_keys or conn_key in expanded_keys
            )
            conn_node = tree.root.add(
                conn_label,
                data=conn_data,
                expand=expand_conn,
            )
            node_by_key[conn_key] = conn_node
            if not snap.connected:
                continue
            if snap.databases:
                for db_name in snap.databases:
                    if db_name in snap.database_schemas:
                        db_data = _NodeData(
                            kind="database",
                            connection_id=snap.profile.id,
                            database=db_name,
                            name=db_name,
                            connected=True,
                        )
                        db_key = _node_key(db_data)
                        should_expand = (
                            db_key not in prev_connected_db_keys
                            or db_key in expanded_keys
                            or db_key == focus_key
                        )
                        db_node = conn_node.add(
                            Text(f"{db_name} *", style="bold"),
                            data=db_data,
                            expand=should_expand,
                            allow_expand=True,
                        )
                        node_by_key[db_key] = db_node
                        self._add_schema_nodes(
                            db_node,
                            snap.profile.id,
                            snap.database_schemas[db_name],
                            database=db_name,
                            extended_schemas=snap.database_extended_schemas.get(db_name),
                            seen_keys=seen_keys,
                            expanded_keys=expanded_keys,
                            node_by_key=node_by_key,
                        )
                    else:
                        db_data = _NodeData(
                            kind="database",
                            connection_id=snap.profile.id,
                            database=db_name,
                            name=db_name,
                            connected=False,
                        )
                        db_node = conn_node.add(
                            Text(db_name),
                            data=db_data,
                            expand=False,
                            allow_expand=True,
                        )
                        node_by_key[_node_key(db_data)] = db_node
            else:
                self._add_schema_nodes(
                    conn_node,
                    snap.profile.id,
                    snap.schemas,
                    database="",
                    extended_schemas=snap.extended_schemas,
                    seen_keys=seen_keys,
                    expanded_keys=expanded_keys,
                    node_by_key=node_by_key,
                )

        target_key = focus_key or prev_cursor_key
        if target_key is not None and target_key in node_by_key:
            target_node = node_by_key[target_key]

            def _restore_cursor() -> None:
                tree.move_cursor(target_node, animate=False)
                tree.scroll_to_node(target_node, animate=False)

            # Defer cursor restore until Textual recomputes line offsets after tree.clear().
            tree.call_after_refresh(_restore_cursor)

        connected_ids = [snap.profile.id for snap in snapshots if snap.connected]
        if self._active_connection_id not in connected_ids:
            self._active_connection_id = connected_ids[0] if connected_ids else None
            self._active_database = ""
        elif self._active_database:
            active_snap = next(
                (s for s in snapshots if s.profile.id == self._active_connection_id), None
            )
            if active_snap is None or (
                active_snap.databases and self._active_database not in active_snap.databases
            ):
                self._active_database = ""

    def _add_schema_nodes(
        self,
        parent: Any,
        connection_id: str,
        schemas: dict[str, list[TableObject]],
        *,
        database: str,
        extended_schemas: dict[str, list[SchemaObject]] | None = None,
        seen_keys: set[NodeKey],
        expanded_keys: set[NodeKey],
        node_by_key: dict[NodeKey, Any],
    ) -> None:
        ext_map = extended_schemas or {}
        for schema_name, objects in schemas.items():
            tables = [o for o in objects if o.object_type == "table"]
            views = [o for o in objects if o.object_type == "view"]
            ext_objects = ext_map.get(schema_name, [])
            schema_data = _NodeData(
                kind="schema",
                connection_id=connection_id,
                database=database,
                schema=schema_name,
            )
            schema_key = _node_key(schema_data)
            if not tables and not views and not ext_objects:
                node_by_key[schema_key] = parent.add_leaf(
                    Text(f"{schema_name} (0)"),
                    data=schema_data,
                )
                continue

            expand_schema = schema_key not in seen_keys or schema_key in expanded_keys
            schema_node = parent.add(
                Text(schema_name),
                data=schema_data,
                expand=expand_schema,
            )
            node_by_key[schema_key] = schema_node
            if tables:
                tbl_group_data = _NodeData(
                    kind="group",
                    connection_id=connection_id,
                    database=database,
                    schema=schema_name,
                    name="tables",
                )
                tbl_group_key = _node_key(tbl_group_data)
                tbl_group = schema_node.add(
                    Text(f"Tables ({len(tables)})"),
                    data=tbl_group_data,
                    expand=tbl_group_key not in seen_keys or tbl_group_key in expanded_keys,
                )
                node_by_key[tbl_group_key] = tbl_group
                for tbl in tables:
                    obj_data = _NodeData(
                        kind="object",
                        connection_id=connection_id,
                        database=database,
                        schema=tbl.schema,
                        name=tbl.name,
                        object_type="table",
                    )
                    node_by_key[_node_key(obj_data)] = tbl_group.add_leaf(
                        Text(tbl.name),
                        data=obj_data,
                    )
            if views:
                view_group_data = _NodeData(
                    kind="group",
                    connection_id=connection_id,
                    database=database,
                    schema=schema_name,
                    name="views",
                )
                view_group_key = _node_key(view_group_data)
                view_group = schema_node.add(
                    Text(f"Views ({len(views)})"),
                    data=view_group_data,
                    expand=view_group_key not in seen_keys or view_group_key in expanded_keys,
                )
                node_by_key[view_group_key] = view_group
                for view in views:
                    obj_data = _NodeData(
                        kind="object",
                        connection_id=connection_id,
                        database=database,
                        schema=view.schema,
                        name=view.name,
                        object_type="view",
                    )
                    node_by_key[_node_key(obj_data)] = view_group.add_leaf(
                        Text(view.name),
                        data=obj_data,
                    )
            for ext_type, group_label, group_key_name in _EXTENDED_GROUPS:
                items = [o for o in ext_objects if o.object_type == ext_type]
                if not items:
                    continue
                name_counts: dict[str, int] = {}
                for item in items:
                    name_counts[item.name] = name_counts.get(item.name, 0) + 1
                grp_data = _NodeData(
                    kind="group",
                    connection_id=connection_id,
                    database=database,
                    schema=schema_name,
                    name=group_key_name,
                )
                grp_key = _node_key(grp_data)
                grp_node = schema_node.add(
                    Text(f"{group_label} ({len(items)})"),
                    data=grp_data,
                    # Keep extended groups collapsed on initial load so Tables/Views stay visible.
                    expand=grp_key in expanded_keys,
                )
                node_by_key[grp_key] = grp_node
                for item in items:
                    if ext_type in ("function", "procedure") and (
                        item.signature or name_counts[item.name] > 1
                    ):
                        leaf_text = f"{item.name}({item.signature})"
                    elif ext_type == "trigger" and name_counts[item.name] > 1 and item.table_name:
                        leaf_text = f"{item.name} [{item.table_name}]"
                    else:
                        leaf_text = item.name
                    ext_data = _NodeData(
                        kind="ext_object",
                        connection_id=connection_id,
                        database=database,
                        schema=item.schema,
                        name=item.name,
                        ext_object=item,
                    )
                    node_by_key[_node_key(ext_data)] = grp_node.add_leaf(
                        Text(leaf_text),
                        data=ext_data,
                    )

    def action_expand_or_enter(self) -> None:
        tree = self.query_one("#schema-tree", Tree)
        if self.app.focused is not tree or tree.cursor_node is None:
            return
        node = tree.cursor_node
        if node.allow_expand and not node.is_expanded:
            node.expand()
        elif node.is_expanded and node.children:
            tree.move_cursor(node.children[0], animate=False)

    def action_collapse_or_parent(self) -> None:
        tree = self.query_one("#schema-tree", Tree)
        if self.app.focused is not tree or tree.cursor_node is None:
            return
        node = tree.cursor_node
        if node.is_expanded and node.children:
            node.collapse()
        elif node.parent is not None and node.parent is not tree.root:
            tree.move_cursor(node.parent, animate=False)

    def action_edit_highlighted_connection(self) -> None:
        tree = self.query_one("#schema-tree", Tree)
        node = tree.cursor_node
        if node is not None and node.data is not None and node.data.kind == "connection":
            self.post_message(self.ConnectionEditRequested(node.data.connection_id))

    def action_disconnect_highlighted_connection(self) -> None:
        tree = self.query_one("#schema-tree", Tree)
        node = tree.cursor_node
        if node is None or node.data is None:
            return
        if node.data.kind == "connection" and node.data.connected:
            self.post_message(self.ConnectionDisconnectRequested(node.data.connection_id))
        elif node.data.kind == "database" and node.data.connected:
            self.post_message(
                self.DatabaseDisconnectRequested(node.data.connection_id, node.data.name)
            )

    def action_delete_highlighted_connection(self) -> None:
        tree = self.query_one("#schema-tree", Tree)
        node = tree.cursor_node
        if node is not None and node.data is not None and node.data.kind == "connection":
            self.post_message(self.ConnectionDeleteRequested(node.data.connection_id))

    def action_quick_jump(self) -> None:
        self.post_message(self.QuickJumpRequested())

    def action_open_actions(self) -> None:
        tree = self.query_one("#schema-tree", Tree)
        node = tree.cursor_node
        if node is None or node.data is None or node.data.kind == "group":
            return
        data = node.data
        target = SidebarTarget(
            kind=data.kind,
            connection_id=data.connection_id,
            database=data.database,
            schema=data.schema,
            name=data.name,
            object_type=data.object_type,
            ext_object=data.ext_object,
            connected=data.connected,
        )
        self.post_message(self.ObjectActionsRequested(target))

    def on_button_pressed(self, event: Button.Pressed) -> None:
        if event.button.id == "btn-sidebar-conn":
            self.post_message(self.NewConnectionRequested())
        elif event.button.id == "btn-sidebar-sql":
            self.post_message(
                self.NewQueryRequested(self._active_connection_id, self._active_database)
            )
        elif event.button.id == "btn-sidebar-refresh":
            self.post_message(self.RefreshTreeRequested())

    def on_tree_node_expanded(self, event: Tree.NodeExpanded[_NodeData | None]) -> None:
        data = event.node.data
        if data is not None and data.kind == "database" and not data.connected:
            self._active_connection_id = data.connection_id
            self._active_database = data.name
            self.post_message(self.DatabaseOpenRequested(data.connection_id, data.name))

    def on_tree_node_highlighted(self, event: Tree.NodeHighlighted[_NodeData | None]) -> None:
        data = event.node.data
        if data is None:
            return
        if data.kind == "connection" and not data.connected:
            return
        self._active_connection_id = data.connection_id
        self._active_database = data.database

    def on_tree_node_selected(self, event: Tree.NodeSelected[_NodeData | None]) -> None:
        data = event.node.data
        if data is None:
            return
        if data.kind == "connection" and not data.connected:
            self.post_message(self.ConnectionConnectRequested(data.connection_id))
            return
        self._active_connection_id = data.connection_id
        self._active_database = data.database
        if data.kind == "object":
            self.post_message(
                self.TableOpenRequested(
                    connection_id=data.connection_id,
                    schema=data.schema,
                    table_name=data.name,
                    object_type=data.object_type,
                    database=data.database,
                )
            )
        elif data.kind == "ext_object" and data.ext_object is not None:
            self.post_message(
                self.ExtendedObjectSelected(
                    connection_id=data.connection_id,
                    obj=data.ext_object,
                    database=data.database,
                )
            )
