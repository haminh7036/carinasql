"""Unit tests for WorkspaceStore and HistoryStore."""

from __future__ import annotations

import stat
from pathlib import Path

from carinasql.state import HistoryStore, SavedTab, WorkspaceState, WorkspaceStore


def test_workspace_store_roundtrip_and_invalid_json(tmp_path: Path) -> None:
    ws_path = tmp_path / "workspace.json"
    store = WorkspaceStore(ws_path)
    assert store.load() == WorkspaceState()

    state = WorkspaceState(
        active_index=1,
        sidebar_width=38,
        query_editor_percent=55,
        tabs=[
            SavedTab(
                kind="table",
                connection_id="c1",
                database="comic_dev",
                schema="main",
                table_name="orders",
                object_type="table",
                where_clause="status = 'paid'",
                sort_col="total",
                sort_dir="DESC",
                page=2,
            ),
            SavedTab(
                kind="query",
                connection_id="c1",
                database="verina",
                title="Sales",
                sql="SELECT * FROM orders",
            ),
        ],
    )
    store.save(state)
    assert stat.S_IMODE(ws_path.stat().st_mode) == 0o600
    assert store.load() == state

    # Backward compatibility: legacy JSON without database or pane sizes loads defaults
    ws_path.write_text(
        '{"active_index": 0, "tabs": [{"kind": "table", "connection_id": "c1", '
        '"schema": "main", "table_name": "orders"}]}',
        encoding="utf-8",
    )
    legacy = store.load()
    assert len(legacy.tabs) == 1
    assert legacy.tabs[0].database == ""
    assert legacy.sidebar_width == 30
    assert legacy.query_editor_percent == 40

    # Out-of-range and invalid pane sizes clamp/fallback cleanly
    ws_path.write_text(
        '{"active_index": 0, "sidebar_width": 999, "query_editor_percent": "bad", "tabs": []}',
        encoding="utf-8",
    )
    clamped = store.load()
    assert clamped.sidebar_width == 60
    assert clamped.query_editor_percent == 40

    ws_path.write_text("{invalid json", encoding="utf-8")
    assert store.load() == WorkspaceState()


def test_history_store_dedupe_cap_and_isolation(tmp_path: Path) -> None:
    hist_path = tmp_path / "history.json"
    store = HistoryStore(hist_path, max_per_connection=3)

    store.record("c1", "SELECT 1")
    store.record("c1", "SELECT 2")
    store.record("c2", "SELECT 'other'")
    store.record("c1", "SELECT 1")  # moves to end without duplicating
    assert stat.S_IMODE(hist_path.stat().st_mode) == 0o600
    assert store.list_for("c1") == ["SELECT 2", "SELECT 1"]
    assert store.list_for("c2") == ["SELECT 'other'"]

    store.record("c1", "SELECT 3")
    store.record("c1", "SELECT 4")
    assert store.list_for("c1") == ["SELECT 1", "SELECT 3", "SELECT 4"]


def test_history_store_caps_oversized_entry(tmp_path: Path) -> None:
    from carinasql.state import MAX_HISTORY_ENTRY_CHARS

    store = HistoryStore(tmp_path / "history.json")
    huge = "SELECT '" + ("x" * (MAX_HISTORY_ENTRY_CHARS + 500)) + "'"
    store.record("c1", huge)
    entries = store.list_for("c1")
    assert entries == []
