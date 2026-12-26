# Copyright (C) 2026 Minh Ha
# SPDX-License-Identifier: GPL-3.0-or-later
"""Connection configuration and credential prompt dialogs."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

from rich.text import Text
from textual.app import ComposeResult
from textual.containers import Horizontal, Vertical
from textual.widgets import Button, Checkbox, Input, Label, Select, Static

from carinasql.config import DEFAULT_PORTS, DEFAULT_SSH_PORT, VALID_ENVIRONMENTS, ConnectionProfile
from carinasql.db import DatabaseError, create_driver
from carinasql.ui.modals.base import BaseModal

_SSL_MODES = ("", "disable", "allow", "prefer", "require", "verify-ca", "verify-full")


class ConnectionModal(BaseModal[ConnectionProfile | None]):
    """Dialog to create or edit a database connection profile."""

    dialog_classes = "modal-dialog modal-wide"

    def __init__(
        self,
        profile: ConnectionProfile | None = None,
        *,
        fallback_password: str = "",
        fallback_ssh_passphrase: str = "",
    ) -> None:
        super().__init__("Edit Connection" if profile else "New Connection")
        self._existing = profile
        self._fallback_password = fallback_password
        self._fallback_ssh_passphrase = fallback_ssh_passphrase

    def compose_body(self) -> ComposeResult:
        existing = self._existing
        dialect = existing.dialect if existing else "sqlite"
        with Vertical(id="conn-form-scroll"):
            with Horizontal(classes="modal-field-row"):
                with Vertical(classes="modal-col"):
                    yield Label("Dialect", classes="modal-label")
                    yield Select[str](
                        [
                            ("SQLite", "sqlite"),
                            ("PostgreSQL", "postgresql"),
                            ("MySQL / MariaDB", "mysql"),
                        ],
                        value=dialect,
                        allow_blank=False,
                        id="conn-dialect",
                    )
                with Vertical(classes="modal-col-last"):
                    yield Label("Name", classes="modal-label")
                    yield Input(
                        value=existing.name if existing else "",
                        placeholder="e.g. local-app",
                        id="conn-name",
                    )

            with Horizontal(classes="modal-field-row"):
                with Vertical(classes="modal-col"):
                    yield Label("Environment", classes="modal-label")
                    env_val = (
                        existing.environment
                        if existing and existing.environment in VALID_ENVIRONMENTS
                        else ""
                    )
                    yield Select[str](
                        [
                            ("None", ""),
                            ("Development", "development"),
                            ("Staging", "staging"),
                            ("Production", "production"),
                        ],
                        value=env_val,
                        allow_blank=False,
                        id="conn-environment",
                    )
                with Vertical(classes="modal-col-last"):
                    yield Label("Access", classes="modal-label")
                    yield Checkbox(
                        "Read-only mode",
                        value=existing.read_only if existing else False,
                        id="conn-read-only",
                    )

            with Vertical(id="sqlite-fields"):
                yield Label("SQLite File Path (or :memory:)", classes="modal-label")
                yield Input(
                    value=existing.file_path if existing else "",
                    placeholder="/path/to/database.db",
                    id="conn-file",
                )

            with Vertical(id="server-fields"):
                with Horizontal(classes="modal-field-row"):
                    with Vertical(classes="modal-col"):
                        yield Label("Host", classes="modal-label")
                        yield Input(
                            value=existing.host if existing else "127.0.0.1",
                            placeholder="127.0.0.1",
                            id="conn-host",
                        )
                    with Vertical(classes="modal-col-last"):
                        yield Label("Port", classes="modal-label")
                        port_val = (
                            str(existing.port)
                            if existing and existing.port
                            else str(DEFAULT_PORTS.get(dialect, 5432))
                        )
                        yield Input(value=port_val, placeholder="5432", id="conn-port")
                with Horizontal(classes="modal-field-row"):
                    with Vertical(classes="modal-col"):
                        yield Label("Database", classes="modal-label")
                        yield Input(
                            value=existing.database if existing else "",
                            placeholder="database name",
                            id="conn-db",
                        )
                    with Vertical(classes="modal-col-last"):
                        yield Label("SSL Mode", classes="modal-label")
                        ssl_val = (
                            existing.ssl_mode
                            if existing and existing.ssl_mode in _SSL_MODES
                            else ""
                        )
                        yield Select[str](
                            [
                                ("Default", ""),
                                ("disable", "disable"),
                                ("allow", "allow"),
                                ("prefer", "prefer"),
                                ("require", "require"),
                                ("verify-ca", "verify-ca"),
                                ("verify-full", "verify-full"),
                            ],
                            value=ssl_val,
                            allow_blank=False,
                            id="conn-ssl-mode",
                        )
                with Horizontal(classes="modal-field-row"):
                    with Vertical(classes="modal-col"):
                        yield Label("Username", classes="modal-label")
                        yield Input(
                            value=existing.username if existing else "",
                            placeholder="user",
                            id="conn-user",
                        )
                    with Vertical(classes="modal-col-last"):
                        yield Label("Password", classes="modal-label")
                        pw_placeholder = (
                            "leave empty to keep saved"
                            if (existing and existing.save_password and self._fallback_password)
                            else "password"
                        )
                        yield Input(
                            value=existing.password if existing else "",
                            password=True,
                            placeholder=pw_placeholder,
                            id="conn-password",
                        )
                with Horizontal(classes="modal-field-row"):
                    with Vertical(classes="modal-col"):
                        yield Checkbox(
                            "Save password",
                            value=existing.save_password if existing else False,
                            id="conn-save-password",
                        )
                    with Vertical(classes="modal-col-last"):
                        yield Checkbox(
                            "Use SSH tunnel",
                            value=existing.ssh_enabled if existing else False,
                            id="conn-ssh-enabled",
                        )
                with Vertical(id="ssh-fields", classes="hidden"):
                    with Horizontal(classes="modal-field-row"):
                        with Vertical(classes="modal-col"):
                            yield Label("SSH Host", classes="modal-label")
                            yield Input(
                                value=existing.ssh_host if existing else "",
                                placeholder="bastion.example.com",
                                id="conn-ssh-host",
                            )
                        with Vertical(classes="modal-col-last"):
                            yield Label("SSH Port", classes="modal-label")
                            ssh_port_val = (
                                str(existing.ssh_port)
                                if existing and existing.ssh_port
                                else str(DEFAULT_SSH_PORT)
                            )
                            yield Input(
                                value=ssh_port_val,
                                placeholder=str(DEFAULT_SSH_PORT),
                                id="conn-ssh-port",
                            )
                    with Horizontal(classes="modal-field-row"):
                        with Vertical(classes="modal-col"):
                            yield Label("SSH User", classes="modal-label")
                            yield Input(
                                value=existing.ssh_user if existing else "",
                                placeholder="ubuntu",
                                id="conn-ssh-user",
                            )
                        with Vertical(classes="modal-col-last"):
                            yield Label("Identity File", classes="modal-label")
                            yield Input(
                                value=existing.ssh_key_path if existing else "",
                                placeholder="~/.ssh/id_ed25519",
                                id="conn-ssh-key",
                            )
                    yield Label("SSH Passphrase", classes="modal-label")
                    ssh_pw_placeholder = (
                        "leave empty to keep saved"
                        if (
                            existing
                            and existing.save_ssh_passphrase
                            and self._fallback_ssh_passphrase
                        )
                        else "optional key passphrase"
                    )
                    yield Input(
                        value=existing.ssh_passphrase if existing else "",
                        password=True,
                        placeholder=ssh_pw_placeholder,
                        id="conn-ssh-passphrase",
                    )
                    yield Checkbox(
                        "Save SSH passphrase in OS keyring",
                        value=existing.save_ssh_passphrase if existing else False,
                        id="conn-save-ssh-passphrase",
                    )

        yield Static("", id="conn-status", classes="modal-status")

    def compose_buttons(self) -> ComposeResult:
        yield Button("Test", id="btn-conn-test")
        yield Button("Cancel", id="btn-conn-cancel")
        yield Button("Save & Connect", id="btn-conn-save", classes="btn-primary")

    def on_mount(self) -> None:
        self._toggle_dialect_fields(str(self.query_one("#conn-dialect", Select).value))
        self._toggle_ssh_fields(self.query_one("#conn-ssh-enabled", Checkbox).value)

    def on_select_changed(self, event: Select.Changed) -> None:
        if event.select.id == "conn-dialect":
            dialect = str(event.value)
            self._toggle_dialect_fields(dialect)
            if dialect in DEFAULT_PORTS:
                port_input = self.query_one("#conn-port", Input)
                if not self._existing or self._existing.dialect != dialect:
                    port_input.value = str(DEFAULT_PORTS[dialect])

    def on_checkbox_changed(self, event: Checkbox.Changed) -> None:
        if event.checkbox.id == "conn-ssh-enabled":
            self._toggle_ssh_fields(event.value)
            if event.value:
                self.call_after_refresh(
                    lambda: (
                        self.query_one("#conn-form-scroll", Vertical).scroll_end(animate=False)
                        if self.is_mounted
                        else None
                    )
                )

    def _toggle_dialect_fields(self, dialect: str) -> None:
        sqlite_box = self.query_one("#sqlite-fields", Vertical)
        server_box = self.query_one("#server-fields", Vertical)
        if dialect == "sqlite":
            sqlite_box.remove_class("hidden")
            server_box.add_class("hidden")
        else:
            sqlite_box.add_class("hidden")
            server_box.remove_class("hidden")

    def _toggle_ssh_fields(self, enabled: bool) -> None:
        ssh_box = self.query_one("#ssh-fields", Vertical)
        if enabled:
            ssh_box.remove_class("hidden")
        else:
            ssh_box.add_class("hidden")

    def _build_profile(self) -> ConnectionProfile:
        dialect = str(self.query_one("#conn-dialect", Select).value)
        if dialect not in ("sqlite", "postgresql", "mysql"):
            raise ValueError(f"Unsupported dialect: {dialect}")
        name = self.query_one("#conn-name", Input).value.strip()
        raw_env = str(self.query_one("#conn-environment", Select).value)
        environment = raw_env if raw_env in VALID_ENVIRONMENTS else ""
        read_only = self.query_one("#conn-read-only", Checkbox).value
        if dialect == "sqlite":
            file_path = self.query_one("#conn-file", Input).value.strip()
            if not file_path:
                raise ValueError("SQLite file path is required (or enter :memory:).")
            if not name:
                name = ":memory:" if file_path == ":memory:" else Path(file_path).name
            kwargs: dict[str, Any] = {
                "name": name,
                "dialect": dialect,
                "file_path": file_path,
                "environment": environment,
                "read_only": read_only,
            }
        else:
            host = self.query_one("#conn-host", Input).value.strip() or "127.0.0.1"
            raw_port = self.query_one("#conn-port", Input).value.strip()
            try:
                port = int(raw_port) if raw_port else DEFAULT_PORTS[dialect]
            except ValueError as exc:
                raise ValueError("Port must be a number.") from exc
            if not (1 <= port <= 65535):
                raise ValueError("Port must be between 1 and 65535.")
            database = self.query_one("#conn-db", Input).value.strip()
            username = self.query_one("#conn-user", Input).value.strip()
            password = self.query_one("#conn-password", Input).value
            save_password = self.query_one("#conn-save-password", Checkbox).value
            if not password and save_password and self._fallback_password:
                password = self._fallback_password
            ssl_mode = str(self.query_one("#conn-ssl-mode", Select).value)
            ssh_enabled = self.query_one("#conn-ssh-enabled", Checkbox).value
            ssh_host = self.query_one("#conn-ssh-host", Input).value.strip()
            ssh_port = DEFAULT_SSH_PORT
            if ssh_enabled:
                raw_ssh_port = self.query_one("#conn-ssh-port", Input).value.strip()
                try:
                    ssh_port = int(raw_ssh_port) if raw_ssh_port else DEFAULT_SSH_PORT
                except ValueError as exc:
                    raise ValueError("SSH port must be a number.") from exc
                if not ssh_host:
                    raise ValueError("SSH host is required when SSH tunnel is enabled.")
                if not (1 <= ssh_port <= 65535):
                    raise ValueError("SSH port must be between 1 and 65535.")
            ssh_user = self.query_one("#conn-ssh-user", Input).value.strip()
            ssh_key_path = self.query_one("#conn-ssh-key", Input).value.strip()
            ssh_passphrase = self.query_one("#conn-ssh-passphrase", Input).value
            save_ssh_passphrase = self.query_one("#conn-save-ssh-passphrase", Checkbox).value
            if not ssh_passphrase and save_ssh_passphrase and self._fallback_ssh_passphrase:
                ssh_passphrase = self._fallback_ssh_passphrase
            if not name:
                name = database or host
            kwargs = {
                "name": name,
                "dialect": dialect,
                "host": host,
                "port": port,
                "database": database,
                "username": username,
                "password": password,
                "save_password": save_password,
                "ssl_mode": ssl_mode,
                "ssh_enabled": ssh_enabled,
                "ssh_host": ssh_host,
                "ssh_port": ssh_port,
                "ssh_user": ssh_user,
                "ssh_key_path": ssh_key_path,
                "ssh_passphrase": ssh_passphrase,
                "save_ssh_passphrase": save_ssh_passphrase,
                "environment": environment,
                "read_only": read_only,
            }
        if self._existing:
            kwargs["id"] = self._existing.id
        return ConnectionProfile(**kwargs)

    def _set_status(self, message: str, kind: str = "") -> None:
        self.set_status("#conn-status", message, kind)

    async def _run_test(self, profile: ConnectionProfile) -> None:
        test_btn = self.query_one("#btn-conn-test", Button)
        test_btn.disabled = True
        self._set_status("Testing connection...")
        try:
            summary = await asyncio.to_thread(_test_connection, profile)
        except DatabaseError as exc:
            if self.is_mounted:
                self._set_status(str(exc), "error")
            return
        finally:
            if self.is_mounted:
                test_btn.disabled = False
        if self.is_mounted:
            self._set_status(summary, "ok")

    def on_button_pressed(self, event: Button.Pressed) -> None:
        if event.button.id == "btn-conn-cancel":
            self.dismiss(None)
            return

        try:
            profile = self._build_profile()
        except ValueError as exc:
            self._set_status(str(exc), "error")
            return

        if event.button.id == "btn-conn-test":
            self.run_worker(self._run_test(profile), group="conn-test", exclusive=True)
            return

        if event.button.id == "btn-conn-save":
            self.dismiss(profile)


def _test_connection(profile: ConnectionProfile) -> str:
    driver = create_driver(profile)
    driver.connect()
    try:
        return driver.connection_summary()
    finally:
        driver.close()


class PasswordPromptModal(BaseModal[tuple[str, bool, str, bool] | None]):
    """Dialog asking for a connection password (and optional SSH passphrase) at connect time."""

    def __init__(
        self,
        profile: ConnectionProfile,
        *,
        prompt_ssh_passphrase: bool = False,
    ) -> None:
        super().__init__(f"Password: {profile.name}")
        self._profile = profile
        self._prompt_ssh_passphrase = prompt_ssh_passphrase

    def compose_body(self) -> ComposeResult:
        p = self._profile
        target = f"{p.dialect}://{p.username}@{p.host}:{p.port}/{p.database}"
        if p.uses_ssh_tunnel:
            target += f" (via SSH {p.ssh_host}:{p.ssh_port})"
        yield Static(Text(target), classes="modal-meta")
        yield Label("Password", classes="modal-label")
        yield Input(password=True, placeholder="Enter password", id="prompt-password")
        yield Checkbox(
            "Save password in OS keyring",
            value=False,
            id="prompt-save-password",
        )
        if self._prompt_ssh_passphrase:
            yield Label("SSH Passphrase (optional)", classes="modal-label")
            yield Input(
                password=True,
                placeholder="Key passphrase if encrypted",
                id="prompt-ssh-passphrase",
            )
            yield Checkbox(
                "Save SSH passphrase in OS keyring",
                value=False,
                id="prompt-save-ssh-passphrase",
            )

    def compose_buttons(self) -> ComposeResult:
        yield Button("Cancel", id="btn-pw-cancel")
        yield Button("Connect", id="btn-pw-ok", classes="btn-primary")

    def on_mount(self) -> None:
        self.query_one("#prompt-password", Input).focus()

    def _submit(self) -> None:
        password = self.query_one("#prompt-password", Input).value
        save = self.query_one("#prompt-save-password", Checkbox).value
        ssh_pw = ""
        save_ssh = False
        if self._prompt_ssh_passphrase:
            ssh_pw = self.query_one("#prompt-ssh-passphrase", Input).value
            save_ssh = self.query_one("#prompt-save-ssh-passphrase", Checkbox).value
        self.dismiss((password, save, ssh_pw, save_ssh))

    def on_input_submitted(self, event: Input.Submitted) -> None:
        if event.input.id in ("prompt-password", "prompt-ssh-passphrase"):
            self._submit()

    def on_button_pressed(self, event: Button.Pressed) -> None:
        if event.button.id == "btn-pw-cancel":
            self.dismiss(None)
        elif event.button.id == "btn-pw-ok":
            self._submit()
