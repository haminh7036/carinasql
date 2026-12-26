# Copyright (C) 2026 Minh Ha
# SPDX-License-Identifier: GPL-3.0-or-later
"""Workspace session and per-connection query history persistence."""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Literal

from carinasql.config import write_json_atomic

DEFAULT_SIDEBAR_WIDTH = 30
MIN_SIDEBAR_WIDTH = 26
MAX_SIDEBAR_WIDTH = 60
MAX_HISTORY_ENTRY_CHARS = 65536
DEFAULT_QUERY_EDITOR_PERCENT = 40
MIN_QUERY_EDITOR_PERCENT = 20
MAX_QUERY_EDITOR_PERCENT = 80


def _clamp_int(raw: object, default: int, lo: int, hi: int) -> int:
    try:
        value = int(raw)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return default
    return max(lo, min(hi, value))


@dataclass(slots=True)
class SavedTab:
    """Serializable state for an open table or query tab (never stores credentials)."""

    kind: Literal["table", "query"]
    connection_id: str
    database: str = ""
    schema: str = ""
    table_name: str = ""
    object_type: Literal["table", "view"] = "table"
    where_clause: str = ""
    sort_col: str | None = None
    sort_dir: str = "ASC"
    page: int = 1
    page_size: int = 100
    title: str = ""
    sql: str = ""

    def to_dict(self) -> dict[str, object]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, object]) -> SavedTab | None:
        kind = data.get("kind")
        connection_id = str(data.get("connection_id") or "")
        if kind not in ("table", "query") or not connection_id:
            return None
        obj_type = data.get("object_type", "table")
        if obj_type not in ("table", "view"):
            obj_type = "table"
        raw_page = data.get("page", 1)
        try:
            page = max(1, int(raw_page))  # type: ignore[arg-type]
        except (TypeError, ValueError):
            page = 1
        raw_page_size = data.get("page_size", 100)
        try:
            page_size = max(1, int(raw_page_size))  # type: ignore[arg-type]
        except (TypeError, ValueError):
            page_size = 100
        sort_col = data.get("sort_col")
        sort_dir = str(data.get("sort_dir") or "ASC").upper()
        if sort_dir not in ("ASC", "DESC"):
            sort_dir = "ASC"
        return cls(
            kind=kind,  # type: ignore[arg-type]
            connection_id=connection_id,
            database=str(data.get("database") or ""),
            schema=str(data.get("schema") or ""),
            table_name=str(data.get("table_name") or ""),
            object_type=obj_type,  # type: ignore[arg-type]
            where_clause=str(data.get("where_clause") or ""),
            sort_col=str(sort_col) if sort_col else None,
            sort_dir=sort_dir,
            page=page,
            page_size=page_size,
            title=str(data.get("title") or ""),
            sql=str(data.get("sql") or ""),
        )


@dataclass(slots=True)
class WorkspaceState:
    """Open tabs, active tab index, and pane dimensions persisted across runs."""

    active_index: int = 0
    tabs: list[SavedTab] = field(default_factory=list)
    sidebar_width: int = DEFAULT_SIDEBAR_WIDTH
    query_editor_percent: int = DEFAULT_QUERY_EDITOR_PERCENT


class WorkspaceStore:
    """JSON-backed workspace state store."""

    def __init__(self, path: Path) -> None:
        self.path = Path(path)

    def load(self) -> WorkspaceState:
        if not self.path.exists():
            return WorkspaceState()
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return WorkspaceState()
        if not isinstance(raw, dict):
            return WorkspaceState()
        raw_tabs = raw.get("tabs", [])
        tabs: list[SavedTab] = []
        if isinstance(raw_tabs, list):
            for item in raw_tabs:
                if isinstance(item, dict):
                    parsed = SavedTab.from_dict(item)
                    if parsed is not None:
                        tabs.append(parsed)
        raw_active = raw.get("active_index", 0)
        try:
            active_index = int(raw_active)
        except (TypeError, ValueError):
            active_index = 0
        if active_index < 0:
            active_index = 0
        sidebar_width = _clamp_int(
            raw.get("sidebar_width", DEFAULT_SIDEBAR_WIDTH),
            DEFAULT_SIDEBAR_WIDTH,
            MIN_SIDEBAR_WIDTH,
            MAX_SIDEBAR_WIDTH,
        )
        query_editor_percent = _clamp_int(
            raw.get("query_editor_percent", DEFAULT_QUERY_EDITOR_PERCENT),
            DEFAULT_QUERY_EDITOR_PERCENT,
            MIN_QUERY_EDITOR_PERCENT,
            MAX_QUERY_EDITOR_PERCENT,
        )
        return WorkspaceState(
            active_index=active_index,
            tabs=tabs,
            sidebar_width=sidebar_width,
            query_editor_percent=query_editor_percent,
        )

    def save(self, state: WorkspaceState) -> None:
        payload = {
            "active_index": state.active_index,
            "tabs": [t.to_dict() for t in state.tabs],
            "sidebar_width": max(MIN_SIDEBAR_WIDTH, min(MAX_SIDEBAR_WIDTH, state.sidebar_width)),
            "query_editor_percent": max(
                MIN_QUERY_EDITOR_PERCENT,
                min(MAX_QUERY_EDITOR_PERCENT, state.query_editor_percent),
            ),
        }
        write_json_atomic(self.path, payload)


class HistoryStore:
    """JSON-backed per-connection SQL query history (oldest to newest)."""

    def __init__(self, path: Path, max_per_connection: int = 200) -> None:
        self.path = Path(path)
        self.max_per_connection = max(1, max_per_connection)

    def _load_all(self) -> dict[str, list[str]]:
        if not self.path.exists():
            return {}
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return {}
        if not isinstance(raw, dict):
            return {}
        result: dict[str, list[str]] = {}
        for key, items in raw.items():
            if isinstance(key, str) and isinstance(items, list):
                result[key] = [str(x) for x in items if isinstance(x, str) and x.strip()]
        return result

    def list_for(self, connection_id: str) -> list[str]:
        return list(self._load_all().get(connection_id, []))

    def record(self, connection_id: str, sql: str) -> list[str]:
        cleaned = sql.strip()
        if not cleaned or len(cleaned) > MAX_HISTORY_ENTRY_CHARS:
            return self.list_for(connection_id)
        data = self._load_all()
        entries = [item for item in data.get(connection_id, []) if item != cleaned]
        entries.append(cleaned)
        if len(entries) > self.max_per_connection:
            entries = entries[-self.max_per_connection :]
        data[connection_id] = entries
        write_json_atomic(self.path, data)
        return list(entries)
