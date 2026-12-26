# Copyright (C) 2026 Minh Ha
# SPDX-License-Identifier: GPL-3.0-or-later
"""Active database session and processlist inspector dialog."""

from __future__ import annotations

import asyncio
from collections.abc import Callable

from rich.text import Text
from textual.app import ComposeResult
from textual.widgets import Button, DataTable, Label, Static

from carinasql.config import ConnectionProfile
from carinasql.db import DatabaseError, SessionInfo
from carinasql.sql_ddl import build_cancel_session_statement
from carinasql.ui.helpers import format_cell
from carinasql.ui.modals.base import BaseModal
from carinasql.ui.modals.common import ConfirmSqlModal
from carinasql.ui.modals.data import CellDetailModal


class SessionsModal(BaseModal[None]):
    """Active sessions / processlist viewer with cancel and terminate actions."""

    dialog_classes = "modal-dialog modal-xl modal-sessions"
    BINDINGS = [
        ("r", "refresh_sessions", "Refresh"),
        ("c", "cancel_selected", "Cancel"),
        ("k", "kill_selected", "Kill"),
        ("v", "view_query", "View"),
    ]

    def __init__(
        self,
        *,
        profile: ConnectionProfile,
        load_sessions: Callable[[], list[SessionInfo]],
        cancel_session: Callable[[int, bool], str],
    ) -> None:
        super().__init__(f"Active Sessions: {profile.name}")
        self._profile = profile
        self._load_sessions = load_sessions
        self._cancel_session = cancel_session
        self._sessions: list[SessionInfo] = []

    def compose_body(self) -> ComposeResult:
        yield Static("Loading sessions...", id="sessions-meta", classes="modal-meta")
        yield DataTable(id="sessions-table", cursor_type="row", zebra_stripes=True)
        yield Label("Selected Query", classes="modal-label")
        yield Static("", id="session-query-preview", classes="modal-preview")
        yield Static("", id="sessions-status", classes="modal-status")

    def compose_buttons(self) -> ComposeResult:
        yield Button("Refresh", id="btn-sessions-refresh")
        if not self._profile.read_only:
            yield Button("Cancel Query", id="btn-sessions-cancel", classes="btn-danger")
            yield Button("Kill Session", id="btn-sessions-kill", classes="btn-danger")
        yield Button("Close", id="btn-sessions-close", classes="btn-primary")

    def on_mount(self) -> None:
        table = self.query_one("#sessions-table", DataTable)
        table.add_columns("PID", "User", "DB", "State", "Time", "Query")
        table.focus()
        self.run_worker(self._load(), group="sessions-load", exclusive=True)

    def _set_status(self, message: str, kind: str = "") -> None:
        status = self.query_one("#sessions-status", Static)
        status.update(Text(message))
        status.remove_class("error")
        status.remove_class("ok")
        if kind:
            status.add_class(kind)

    def _selected_session(self) -> SessionInfo | None:
        if not self._sessions:
            return None
        table = self.query_one("#sessions-table", DataTable)
        row_idx = table.cursor_row
        if row_idx is None or not (0 <= row_idx < len(self._sessions)):
            return None
        return self._sessions[row_idx]

    def _update_preview(self) -> None:
        preview = self.query_one("#session-query-preview", Static)
        session = self._selected_session()
        if session is None:
            preview.update(Text(""))
            return
        header = f"PID {session.pid}"
        if session.is_current:
            header += " (this session)"
        if session.client_addr:
            header += f" | client: {session.client_addr}"
        body = session.query.strip() or "(no query)"
        preview.update(Text(f"{header}\n{body}"))

    async def _load(self) -> None:
        prev = self._selected_session()
        prev_pid = prev.pid if prev is not None else None
        try:
            sessions = await asyncio.to_thread(self._load_sessions)
        except DatabaseError as exc:
            if not self.is_mounted:
                return
            self._set_status(f"Failed to load sessions: {exc}", "error")
            self.query_one("#sessions-meta", Static).update(Text("Error loading sessions."))
            return
        if not self.is_mounted:
            return

        self._sessions = sessions
        table = self.query_one("#sessions-table", DataTable)
        table.clear(columns=False)
        selected_idx = 0
        for idx, session in enumerate(sessions):
            pid_label = f"{session.pid}*" if session.is_current else str(session.pid)
            table.add_row(
                Text(pid_label),
                Text(session.user),
                Text(session.database),
                Text(session.state),
                Text(session.duration),
                Text(format_cell(session.query, max_len=40)),
                key=str(session.pid),
            )
            if prev_pid is not None and session.pid == prev_pid:
                selected_idx = idx
        if sessions:
            table.move_cursor(row=selected_idx, animate=False)

        active_count = sum(
            1 for s in sessions if s.state.lower() not in ("", "idle", "sleep")
        )
        hints = "r: refresh  v: view SQL"
        if self._profile.read_only:
            meta = f"{len(sessions)} sessions ({active_count} active) | READ-ONLY | {hints}"
        else:
            meta = (
                f"{len(sessions)} sessions ({active_count} active) | "
                f"{hints}  c: cancel  k: kill"
            )
        self.query_one("#sessions-meta", Static).update(Text(meta))
        self._update_preview()

    def _prompt_cancel(self, *, terminate: bool) -> None:
        if self._profile.read_only:
            self._set_status("Connection is read-only; cancel/kill is disabled.", "error")
            return
        session = self._selected_session()
        if session is None:
            return
        if session.is_current:
            self._set_status(
                "Cannot cancel or kill the active CarinaSQL inspection session.",
                "error",
            )
            return
        _, sql_preview = build_cancel_session_statement(
            self._profile.dialect, session.pid, terminate=terminate
        )
        snippet = format_cell(session.query.strip() or "(no query)", max_len=80)
        preview = (
            f"{sql_preview}\n"
            f"User: {session.user} | DB: {session.database or '-'}\n"
            f"Query: {snippet}"
        )
        title = "Kill Session" if terminate else "Cancel Query"

        def _on_confirm(confirmed: bool | None) -> None:
            if confirmed:
                self.run_worker(
                    self._execute_cancel(session.pid, terminate=terminate),
                    group="sessions-action",
                    exclusive=False,
                )

        self.app.push_screen(
            ConfirmSqlModal(
                title,
                preview,
                confirm_label=title,
                confirm_classes="btn-danger",
            ),
            _on_confirm,
        )

    async def _execute_cancel(self, pid: int, *, terminate: bool) -> None:
        try:
            message = await asyncio.to_thread(self._cancel_session, pid, terminate)
        except DatabaseError as exc:
            if self.is_mounted:
                self._set_status(str(exc), "error")
            return
        if not self.is_mounted:
            return
        self._set_status(message, "ok")
        await self._load()

    def action_refresh_sessions(self) -> None:
        self._set_status("")
        self.run_worker(self._load(), group="sessions-load", exclusive=True)

    def action_cancel_selected(self) -> None:
        self._prompt_cancel(terminate=False)

    def action_kill_selected(self) -> None:
        self._prompt_cancel(terminate=True)

    def action_view_query(self) -> None:
        session = self._selected_session()
        if session is not None:
            self.app.push_screen(CellDetailModal(f"Session {session.pid}", session.query))

    def on_data_table_row_highlighted(self, event: DataTable.RowHighlighted) -> None:
        if event.data_table.id == "sessions-table":
            self._update_preview()

    def on_button_pressed(self, event: Button.Pressed) -> None:
        if event.button.id == "btn-sessions-refresh":
            self.action_refresh_sessions()
        elif event.button.id == "btn-sessions-cancel":
            self.action_cancel_selected()
        elif event.button.id == "btn-sessions-kill":
            self.action_kill_selected()
        elif event.button.id == "btn-sessions-close":
            self.dismiss(None)
