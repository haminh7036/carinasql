"""Shared helpers for CarinaSQL Textual Pilot and config tests."""

from __future__ import annotations

import asyncio
import time
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path
from typing import TYPE_CHECKING, Any

from carinasql.config import ConnectionProfile, ConnectionStore, SecretStore

if TYPE_CHECKING:
    from textual.pilot import Pilot
    from textual.widgets import Tree

    from carinasql.ui.app import CarinaApp
    from carinasql.ui.tabs.table_tab import TableTabPane


class FakeSecretStore(SecretStore):
    """In-memory keyring replacement for tests."""

    def __init__(self, *, available: bool = True) -> None:
        self.available = available
        self.data: dict[str, str] = {}

    def get_password(self, profile_id: str) -> str | None:
        if not self.available:
            return None
        return self.data.get(profile_id)

    def set_password(self, profile_id: str, password: str) -> bool:
        if not self.available:
            return False
        self.data[profile_id] = password
        return True

    def delete_password(self, profile_id: str) -> None:
        self.data.pop(profile_id, None)


def make_demo_app(tmp_path: Path) -> tuple[CarinaApp, Path]:
    """Create a CarinaApp backed by a fresh demo SQLite database."""
    from carinasql.db.demo import ensure_demo_db
    from carinasql.ui.app import CarinaApp

    db_path = ensure_demo_db(tmp_path / "demo.db")
    profile = ConnectionProfile(name="demo", dialect="sqlite", file_path=str(db_path))
    store = ConnectionStore(tmp_path / "connections.json", secrets=FakeSecretStore())
    return CarinaApp(initial_profile=profile, store=store, persist_initial=False), db_path


async def wait_until(
    pilot: Pilot[Any],
    predicate: Callable[[], bool],
    timeout: float = 3.0,
) -> None:
    """Poll pilot event loop until predicate() becomes truthy or timeout expires."""
    deadline = time.monotonic() + timeout
    while True:
        if predicate():
            return
        if time.monotonic() >= deadline:
            raise AssertionError(f"Condition not met within {timeout:.1f}s")
        await pilot.pause(0.02)
        await asyncio.sleep(0)


async def wait_modal(
    app: CarinaApp,
    pilot: Pilot[Any],
    modal_cls: type[Any],
    timeout: float = 3.0,
) -> Any:
    """Wait until modal_cls is active and its buttons are mounted."""
    await wait_until(
        pilot,
        lambda: isinstance(app.screen, modal_cls)
        and app.screen.is_mounted
        and bool(app.screen.query("Button")),
        timeout=timeout,
    )
    return app.screen


async def open_table_and_wait(
    app: CarinaApp,
    pilot: Pilot[Any],
    conn_id: str,
    schema: str,
    table: str,
    object_type: str = "table",
    **kwargs: Any,
) -> TableTabPane:
    """Open a table/view tab and wait until its columns are loaded and focused if requested."""
    from textual.widgets import DataTable, TabbedContent

    from carinasql.ui.tabs.table_tab import TableTabPane

    pane_id = await app.open_table_tab(conn_id, schema, table, object_type, **kwargs)
    assert pane_id is not None
    workspace = app.query_one("#workspace-tabs", TabbedContent)
    focus = bool(kwargs.get("focus", True))
    await wait_until(
        pilot,
        lambda: any(
            p.pane_id == pane_id and bool(p.columns)
            for p in workspace.query(TableTabPane)
        ),
    )
    pane = next(p for p in workspace.query(TableTabPane) if p.pane_id == pane_id)
    if focus and kwargs.get("initial_subtab", "data") == "data":
        grid = pane.query_one(".data-grid", DataTable)
        await wait_until(
            pilot,
            lambda: workspace.active == pane_id and app.focused is grid,
        )
    return pane


def find_tree_node(
    tree: Tree[Any],
    *,
    kind: str,
    name: str = "",
    schema: str = "",
    database: str = "",
) -> Any:
    """Recursively locate the first matching SidebarTarget node in a schema tree."""

    def _walk(node: Any) -> Any:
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


def make_fake_pg_driver_cls(
    db_data: dict[str, dict[str, list[tuple[int, str]]]],
    opened: list[str],
    closed: list[str],
) -> type[Any]:
    """Build an in-memory multi-database PostgreSQL driver double."""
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
