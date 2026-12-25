"""Modal dialogs sharing a single BaseModal template."""

from __future__ import annotations

import asyncio
import csv
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal, TypeVar

from rich.text import Text
from textual.app import ComposeResult
from textual.containers import Horizontal, Vertical
from textual.events import Key
from textual.screen import ModalScreen
from textual.widgets import (
    Button,
    Checkbox,
    DataTable,
    Input,
    Label,
    OptionList,
    Select,
    Static,
    TabbedContent,
    TabPane,
    TextArea,
)
from textual.widgets.option_list import Option

from carinasql.config import DEFAULT_PORTS, DEFAULT_SSH_PORT, VALID_ENVIRONMENTS, ConnectionProfile
from carinasql.db import (
    ColumnInfo,
    DatabaseDriver,
    DatabaseError,
    ForeignKeyInfo,
    ImportResult,
    IndexInfo,
    QueryCancelledError,
    SessionInfo,
    create_driver,
)
from carinasql.sql_utils import (
    ColumnDef,
    ForeignKeyDef,
    IndexDef,
    build_add_column_statement,
    build_add_foreign_key_statement,
    build_batch_insert_statement,
    build_cancel_session_statement,
    build_create_index_statement,
    build_create_table_statements,
    build_drop_column_statement,
    build_drop_foreign_key_statement,
    build_drop_index_statement,
    build_insert_statement,
    build_rename_column_statement,
    build_row_update_statement,
    format_cell,
    qualify_table,
)
from carinasql.ui.helpers import (
    CsvInspection,
    ExportFormat,
    auto_map_csv_columns,
    detect_sql_language,
    format_full_cell,
    inspect_csv_file,
    iter_csv_import_rows,
    raw_cell_text,
)

T = TypeVar("T")

_SSL_MODES = ("", "disable", "allow", "prefer", "require", "verify-ca", "verify-full")


class BaseModal(ModalScreen[T]):
    """Unified rounded modal frame used by all CarinaSQL dialogs."""

    BINDINGS = [("escape", "cancel", "Cancel")]
    dialog_classes: str = "modal-dialog"

    def __init__(self, title: str) -> None:
        super().__init__()
        self._modal_title = title

    def compose(self) -> ComposeResult:
        with Vertical(classes=self.dialog_classes):
            yield Label(self._modal_title, classes="modal-title")
            yield from self.compose_body()
            with Horizontal(classes="modal-buttons"):
                yield from self.compose_buttons()

    def compose_body(self) -> ComposeResult:
        return ()

    def compose_buttons(self) -> ComposeResult:
        return ()

    def action_cancel(self) -> None:
        self.dismiss(None)  # type: ignore[arg-type]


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
                    lambda: self.query_one("#conn-form-scroll", Vertical).scroll_end(
                        animate=False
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
            database = self.query_one("#conn-db", Input).value.strip()
            username = self.query_one("#conn-user", Input).value.strip()
            password = self.query_one("#conn-password", Input).value
            save_password = self.query_one("#conn-save-password", Checkbox).value
            if not password and save_password and self._fallback_password:
                password = self._fallback_password
            ssl_mode = str(self.query_one("#conn-ssl-mode", Select).value)
            ssh_enabled = self.query_one("#conn-ssh-enabled", Checkbox).value
            ssh_host = self.query_one("#conn-ssh-host", Input).value.strip()
            raw_ssh_port = self.query_one("#conn-ssh-port", Input).value.strip()
            try:
                ssh_port = int(raw_ssh_port) if raw_ssh_port else DEFAULT_SSH_PORT
            except ValueError as exc:
                raise ValueError("SSH port must be a number.") from exc
            if ssh_enabled:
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
            if dialect == "sqlite":
                kwargs["ssl_mode"] = ""
                kwargs["ssh_enabled"] = False
                kwargs["save_ssh_passphrase"] = False
        return ConnectionProfile(**kwargs)

    def _set_status(self, message: str, kind: str = "") -> None:
        status = self.query_one("#conn-status", Static)
        status.update(Text(message))
        status.remove_class("error")
        status.remove_class("ok")
        if kind:
            status.add_class(kind)

    async def on_button_pressed(self, event: Button.Pressed) -> None:
        if event.button.id == "btn-conn-cancel":
            self.dismiss(None)
            return

        try:
            profile = self._build_profile()
        except ValueError as exc:
            self._set_status(str(exc), "error")
            return

        if event.button.id == "btn-conn-test":
            self._set_status("Testing connection...")
            try:
                summary = await asyncio.to_thread(_test_connection, profile)
            except DatabaseError as exc:
                self._set_status(str(exc), "error")
                return
            self._set_status(summary, "ok")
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


class EditCellModal(BaseModal[tuple[bool, Any] | None]):
    """Dialog to edit a single cell value with live UPDATE SQL preview."""

    def __init__(
        self,
        *,
        dialect: str,
        schema: str,
        table: str,
        column: str,
        data_type: str,
        nullable: bool,
        current_value: Any,
        pk_values: dict[str, Any],
    ) -> None:
        super().__init__(f"Edit Cell: {table}.{column}")
        self._dialect = dialect
        self._schema = schema
        self._table = table
        self._column = column
        self._data_type = data_type
        self._nullable = nullable
        self._current_value = current_value
        self._pk_values = pk_values

    def compose_body(self) -> ComposeResult:
        is_null = self._current_value is None
        initial_text = "" if is_null else str(self._current_value)
        yield Static(
            Text(f"Type: {self._data_type} | Nullable: {'YES' if self._nullable else 'NO'}"),
            classes="modal-meta",
        )
        yield Input(value=initial_text, id="edit-cell-input", disabled=is_null)
        if self._nullable:
            yield Checkbox("Set NULL", value=is_null, id="edit-cell-null")
        yield Label("SQL Preview", classes="modal-label")
        yield Static("", id="edit-cell-preview", classes="modal-preview")

    def compose_buttons(self) -> ComposeResult:
        yield Button("Cancel", id="btn-edit-cancel")
        yield Button("Stage", id="btn-edit-apply", classes="btn-primary")

    def on_mount(self) -> None:
        self._refresh_preview()
        if self._current_value is not None:
            self.query_one("#edit-cell-input", Input).focus()

    def _current_new_value(self) -> Any:
        if self._nullable and self.query_one("#edit-cell-null", Checkbox).value:
            return None
        return self.query_one("#edit-cell-input", Input).value

    def _refresh_preview(self) -> None:
        val = self._current_new_value()
        _, _, preview = build_row_update_statement(
            self._dialect,
            self._schema,
            self._table,
            {self._column: val},
            self._pk_values,
        )
        self.query_one("#edit-cell-preview", Static).update(Text(preview))

    def on_input_changed(self, event: Input.Changed) -> None:
        if event.input.id == "edit-cell-input":
            self._refresh_preview()

    def on_input_submitted(self, event: Input.Submitted) -> None:
        if event.input.id == "edit-cell-input":
            self.dismiss((True, self._current_new_value()))

    def on_checkbox_changed(self, event: Checkbox.Changed) -> None:
        if event.checkbox.id == "edit-cell-null":
            inp = self.query_one("#edit-cell-input", Input)
            inp.disabled = event.value
            self._refresh_preview()

    def on_button_pressed(self, event: Button.Pressed) -> None:
        if event.button.id == "btn-edit-cancel":
            self.dismiss(None)
        elif event.button.id == "btn-edit-apply":
            self.dismiss((True, self._current_new_value()))


class ConfirmSqlModal(BaseModal[bool]):
    """Confirmation dialog displaying the exact SQL statement to execute."""

    def __init__(
        self,
        title: str,
        sql_preview: str,
        confirm_label: str = "Execute",
        *,
        confirm_classes: str = "btn-danger",
    ) -> None:
        super().__init__(title)
        self._sql_preview = sql_preview
        self._confirm_label = confirm_label
        self._confirm_classes = confirm_classes

    def compose_body(self) -> ComposeResult:
        yield Static(Text(self._sql_preview), classes="modal-preview")

    def compose_buttons(self) -> ComposeResult:
        yield Button("Cancel", id="btn-confirm-cancel")
        yield Button(self._confirm_label, id="btn-confirm-ok", classes=self._confirm_classes)

    def on_button_pressed(self, event: Button.Pressed) -> None:
        self.dismiss(event.button.id == "btn-confirm-ok")

    def action_cancel(self) -> None:
        self.dismiss(False)


class TransactionPromptModal(BaseModal[Literal["commit", "rollback", "cancel"]]):
    """Confirmation dialog asking whether to commit or roll back an open transaction."""

    dialog_classes = "modal-dialog modal-wide modal-txn"

    def __init__(
        self,
        title: str,
        message: str,
        *,
        commit_label: str = "Commit",
        rollback_label: str = "Rollback",
        allow_commit: bool = True,
    ) -> None:
        super().__init__(title)
        self._message = message
        self._commit_label = commit_label
        self._rollback_label = rollback_label
        self._allow_commit = allow_commit

    def compose_body(self) -> ComposeResult:
        yield Static(Text(self._message), classes="modal-preview")

    def compose_buttons(self) -> ComposeResult:
        yield Button("Cancel", id="btn-txn-cancel")
        yield Button(self._rollback_label, id="btn-txn-rollback", classes="btn-danger")
        if self._allow_commit:
            yield Button(self._commit_label, id="btn-txn-commit", classes="btn-primary")

    def on_button_pressed(self, event: Button.Pressed) -> None:
        if event.button.id == "btn-txn-commit":
            self.dismiss("commit")
        elif event.button.id == "btn-txn-rollback":
            self.dismiss("rollback")
        else:
            self.dismiss("cancel")

    def action_cancel(self) -> None:
        self.dismiss("cancel")


class FilePathModal(BaseModal[Path | None]):
    """Reusable dialog asking for a file path to open or write."""

    def __init__(
        self,
        title: str,
        default_path: Path,
        *,
        confirm_label: str = "Save",
        must_exist: bool = False,
    ) -> None:
        super().__init__(title)
        self._default_path = default_path
        self._confirm_label = confirm_label
        self._must_exist = must_exist

    def compose_body(self) -> ComposeResult:
        yield Label("File path", classes="modal-label")
        yield Input(value=str(self._default_path), id="file-path-input")
        yield Static("", id="file-path-status", classes="modal-status")

    def compose_buttons(self) -> ComposeResult:
        yield Button("Cancel", id="btn-file-cancel")
        yield Button(self._confirm_label, id="btn-file-ok", classes="btn-primary")

    def on_mount(self) -> None:
        self.query_one("#file-path-input", Input).focus()

    def _submit(self) -> None:
        raw = self.query_one("#file-path-input", Input).value.strip()
        status = self.query_one("#file-path-status", Static)
        if not raw:
            status.update("Path cannot be empty.")
            status.add_class("error")
            return
        path = Path(raw).expanduser()
        if self._must_exist and not path.is_file():
            status.update(Text(f"File not found: {path}"))
            status.add_class("error")
            return
        self.dismiss(path)

    def on_input_submitted(self, event: Input.Submitted) -> None:
        if event.input.id == "file-path-input":
            self._submit()

    def on_button_pressed(self, event: Button.Pressed) -> None:
        if event.button.id == "btn-file-cancel":
            self.dismiss(None)
        elif event.button.id == "btn-file-ok":
            self._submit()


class _FilterListModal(BaseModal[T | None]):
    """Shared live-filter Input + OptionList dialog base class."""

    dialog_classes = "modal-dialog modal-wide"
    filter_id: str
    filter_placeholder: str
    list_id: str
    cancel_id: str
    ok_id: str
    ok_label: str

    def __init__(self, title: str, items: list[Any], *, subtitle: str = "") -> None:
        super().__init__(title)
        self._subtitle = subtitle
        self._all_items = list(items)
        self._filtered: list[Any] = list(items)

    def compose_body(self) -> ComposeResult:
        if self._subtitle:
            yield Static(Text(self._subtitle), classes="modal-meta")
        yield Input(placeholder=self.filter_placeholder, id=self.filter_id)
        yield OptionList(id=self.list_id)

    def compose_buttons(self) -> ComposeResult:
        yield Button("Cancel", id=self.cancel_id)
        yield Button(self.ok_label, id=self.ok_id, classes="btn-primary")

    def on_mount(self) -> None:
        self._render_options("")
        self.query_one(f"#{self.filter_id}", Input).focus()

    def _matches(self, item: Any, needle: str) -> bool:
        raise NotImplementedError

    def _format_option(self, item: Any) -> str:
        raise NotImplementedError

    def _result_value(self, item: Any) -> T:
        raise NotImplementedError

    def _render_options(self, query: str) -> None:
        needle = query.strip().lower()
        self._filtered = (
            [item for item in self._all_items if self._matches(item, needle)]
            if needle
            else list(self._all_items)
        )
        option_list = self.query_one(f"#{self.list_id}", OptionList)
        option_list.clear_options()
        for idx, item in enumerate(self._filtered):
            option_list.add_option(Option(Text(self._format_option(item)), id=str(idx)))
        if self._filtered:
            option_list.highlighted = 0

    def _accept_current(self) -> None:
        if not self._filtered:
            self.dismiss(None)
            return
        option_list = self.query_one(f"#{self.list_id}", OptionList)
        idx = option_list.highlighted if option_list.highlighted is not None else 0
        if 0 <= idx < len(self._filtered):
            self.dismiss(self._result_value(self._filtered[idx]))
        else:
            self.dismiss(None)

    def on_input_changed(self, event: Input.Changed) -> None:
        if event.input.id == self.filter_id:
            self._render_options(event.value)

    def on_input_submitted(self, event: Input.Submitted) -> None:
        if event.input.id == self.filter_id:
            self._accept_current()

    def on_key(self, event: Key) -> None:
        if self.app.focused is self.query_one(f"#{self.filter_id}", Input) and self._filtered:
            option_list = self.query_one(f"#{self.list_id}", OptionList)
            if event.key == "down":
                event.stop()
                event.prevent_default()
                curr = option_list.highlighted if option_list.highlighted is not None else 0
                option_list.highlighted = (curr + 1) % len(self._filtered)
            elif event.key == "up":
                event.stop()
                event.prevent_default()
                curr = option_list.highlighted if option_list.highlighted is not None else 0
                option_list.highlighted = (curr - 1) % len(self._filtered)

    def on_option_list_option_selected(self, event: OptionList.OptionSelected) -> None:
        if event.option_list.id == self.list_id:
            self._accept_current()

    def on_button_pressed(self, event: Button.Pressed) -> None:
        if event.button.id == self.cancel_id:
            self.dismiss(None)
        elif event.button.id == self.ok_id:
            self._accept_current()


class CellDetailModal(BaseModal[None]):
    """Read-only modal displaying the full value of a cell with copy button."""

    dialog_classes = "modal-dialog modal-wide"

    def __init__(self, column: str, value: Any) -> None:
        super().__init__(f"Cell: {column}")
        self._column = column
        self._raw_text = raw_cell_text(value)
        self._display_text, self._language = format_full_cell(value)

    def compose_body(self) -> ComposeResult:
        meta = f"Column: {self._column} | Length: {len(self._raw_text)}"
        if self._language:
            meta += f" | Format: {self._language.upper()}"
        yield Static(Text(meta), classes="modal-meta")
        yield TextArea(
            self._display_text,
            language=None,
            read_only=True,
            show_line_numbers=False,
            id="cell-detail-text",
        )

    def compose_buttons(self) -> ComposeResult:
        yield Button("Copy", id="btn-cell-copy")
        yield Button("Close", id="btn-cell-close", classes="btn-primary")

    def on_mount(self) -> None:
        self.query_one("#cell-detail-text", TextArea).focus()

    def on_button_pressed(self, event: Button.Pressed) -> None:
        if event.button.id == "btn-cell-copy":
            self.app.copy_to_clipboard(self._raw_text)
            self.notify("Copied cell to clipboard.")
        elif event.button.id == "btn-cell-close":
            self.dismiss(None)


class InsertRowModal(BaseModal[dict[str, Any] | None]):
    """Dialog to insert a new row with live INSERT SQL preview."""

    dialog_classes = "modal-dialog modal-wide"

    def __init__(
        self,
        *,
        dialect: str,
        schema: str,
        table: str,
        columns: list[ColumnInfo],
        initial_values: dict[str, Any] | None = None,
        title: str | None = None,
    ) -> None:
        super().__init__(title or f"Insert Row: {table}")
        self._dialect = dialect
        self._schema = schema
        self._table = table
        self._columns = columns
        self._initial_values = dict(initial_values) if initial_values else {}

    def compose_body(self) -> ComposeResult:
        with Vertical(id="insert-fields"):
            for idx, col in enumerate(self._columns):
                hint_parts = [col.data_type]
                if col.is_primary_key:
                    hint_parts.append("PK")
                if not col.nullable:
                    hint_parts.append("NOT NULL")
                if col.default is not None:
                    hint_parts.append(f"default={col.default}")
                yield Label(Text(f"{col.name} ({', '.join(hint_parts)})"), classes="modal-label")
                placeholder = (
                    "auto / default"
                    if (col.is_primary_key or col.default is not None)
                    else ("NULL if empty" if col.nullable else "required")
                )
                raw = self._initial_values.get(col.name)
                yield Input(
                    value="" if raw is None else str(raw),
                    placeholder=placeholder,
                    id=f"ins-col-{idx}",
                )
        yield Label("SQL Preview", classes="modal-label")
        yield Static("", id="insert-preview", classes="modal-preview")

    def compose_buttons(self) -> ComposeResult:
        yield Button("Cancel", id="btn-ins-cancel")
        yield Button("Insert", id="btn-ins-ok", classes="btn-primary")

    def on_mount(self) -> None:
        self._refresh_preview()
        if self._columns:
            focus_idx = 0
            if self._initial_values:
                focus_idx = next(
                    (i for i, col in enumerate(self._columns) if not col.is_primary_key),
                    0,
                )
            self.query_one(f"#ins-col-{focus_idx}", Input).focus()
            self.call_after_refresh(
                lambda: self.query_one("#insert-fields", Vertical).scroll_home(animate=False)
            )

    def _collect_values(self) -> dict[str, Any]:
        values: dict[str, Any] = {}
        for idx, col in enumerate(self._columns):
            raw = self.query_one(f"#ins-col-{idx}", Input).value
            if raw == "":
                if col.is_primary_key or col.default is not None:
                    continue
                values[col.name] = None if col.nullable else ""
            else:
                values[col.name] = raw
        return values

    def _refresh_preview(self) -> None:
        _, _, preview = build_insert_statement(
            self._dialect, self._schema, self._table, self._collect_values()
        )
        self.query_one("#insert-preview", Static).update(Text(preview))

    def on_input_changed(self, event: Input.Changed) -> None:
        if event.input.id and event.input.id.startswith("ins-col-"):
            self._refresh_preview()

    def on_button_pressed(self, event: Button.Pressed) -> None:
        if event.button.id == "btn-ins-cancel":
            self.dismiss(None)
        elif event.button.id == "btn-ins-ok":
            self.dismiss(self._collect_values())


class QuickJumpModal(_FilterListModal[tuple[str, str, str, str, Literal["table", "view"]]]):
    """Filterable dialog to jump directly to any loaded table or view."""

    filter_id = "jump-filter"
    filter_placeholder = "Filter tables and views..."
    list_id = "jump-list"
    cancel_id = "btn-jump-cancel"
    ok_id = "btn-jump-ok"
    ok_label = "Open"

    def __init__(
        self,
        items: list[tuple[str, str, str, str, str, Literal["table", "view"]]],
    ) -> None:
        super().__init__("Jump to Table / View", items)

    def _matches(self, item: Any, needle: str) -> bool:
        return (
            needle in item[4].lower()
            or needle in item[3].lower()
            or needle in item[1].lower()
            or needle in item[2].lower()
        )

    def _format_option(self, item: Any) -> str:
        _, _, scope_label, _, obj_name, obj_type = item
        return f"{obj_name} [{obj_type}] {scope_label}"

    def _result_value(self, item: Any) -> tuple[str, str, str, str, Literal["table", "view"]]:
        conn_id, database, _, schema, obj_name, obj_type = item
        return (conn_id, database, schema, obj_name, obj_type)


class DatabasePickerModal(_FilterListModal[str]):
    """Filterable dialog to select a database on a multi-database server."""

    filter_id = "db-picker-filter"
    filter_placeholder = "Filter databases..."
    list_id = "db-picker-list"
    cancel_id = "btn-db-cancel"
    ok_id = "btn-db-ok"
    ok_label = "Select"

    def __init__(self, databases: list[str], current_database: str = "") -> None:
        self._current = current_database
        super().__init__("Select Database", databases)

    def _matches(self, item: Any, needle: str) -> bool:
        return needle in item.lower()

    def _format_option(self, item: Any) -> str:
        return f"{item} (current)" if item == self._current else item

    def _result_value(self, item: Any) -> str:
        return item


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


def _history_preview(sql: str, max_len: int = 90) -> str:
    collapsed = " ".join(sql.split())
    if len(collapsed) <= max_len:
        return collapsed
    return collapsed[: max_len - 3] + "..."


class QueryHistoryModal(_FilterListModal[str]):
    """Filterable dialog listing persisted SQL query history (newest first)."""

    filter_id = "history-filter"
    filter_placeholder = "Filter query history..."
    list_id = "history-list"
    cancel_id = "btn-history-cancel"
    ok_id = "btn-history-load"
    ok_label = "Load"

    def __init__(self, entries: list[str]) -> None:
        super().__init__("Query History", list(reversed(entries)))

    def _matches(self, item: Any, needle: str) -> bool:
        return needle in item.lower()

    def _format_option(self, item: Any) -> str:
        return _history_preview(item)

    def _result_value(self, item: Any) -> str:
        return item


@dataclass(slots=True)
class ActionOption:
    action_id: str
    label: str


class ObjectActionsModal(_FilterListModal[str]):
    """Filterable action menu for sidebar tree nodes."""

    filter_id = "actions-filter"
    filter_placeholder = "Filter actions..."
    list_id = "actions-list"
    cancel_id = "btn-actions-cancel"
    ok_id = "btn-actions-ok"
    ok_label = "Select"

    def __init__(
        self,
        title: str,
        actions: list[ActionOption],
        *,
        subtitle: str = "",
    ) -> None:
        super().__init__(title, actions, subtitle=subtitle)

    def _matches(self, item: Any, needle: str) -> bool:
        return needle in item.label.lower()

    def _format_option(self, item: Any) -> str:
        return item.label

    def _result_value(self, item: Any) -> str:
        return item.action_id


class SqlNameModal(BaseModal[str | None]):
    """Identifier input dialog with live SQL preview for Rename Table / Create Database."""

    def __init__(
        self,
        title: str,
        *,
        label: str,
        preview_builder: Callable[[str], str],
        initial_value: str = "",
        placeholder: str = "",
        confirm_label: str = "Continue",
        disallow_value: str | None = None,
    ) -> None:
        super().__init__(title)
        self._label = label
        self._preview_builder = preview_builder
        self._initial_value = initial_value
        self._placeholder = placeholder
        self._confirm_label = confirm_label
        self._disallow_value = disallow_value

    def compose_body(self) -> ComposeResult:
        yield Label(self._label, classes="modal-label")
        yield Input(
            value=self._initial_value,
            placeholder=self._placeholder,
            id="sql-name-input",
        )
        yield Label("SQL Preview", classes="modal-label")
        yield Static("", id="sql-name-preview", classes="modal-preview")
        yield Static("", id="sql-name-status", classes="modal-status")

    def compose_buttons(self) -> ComposeResult:
        yield Button("Cancel", id="btn-name-cancel")
        yield Button(self._confirm_label, id="btn-name-ok", classes="btn-primary")

    def on_mount(self) -> None:
        self._refresh_preview()
        self.query_one("#sql-name-input", Input).focus()

    def _refresh_preview(self) -> None:
        candidate = self.query_one("#sql-name-input", Input).value.strip() or "<name>"
        self.query_one("#sql-name-preview", Static).update(
            Text(self._preview_builder(candidate))
        )

    def _submit(self) -> None:
        val = self.query_one("#sql-name-input", Input).value.strip()
        status = self.query_one("#sql-name-status", Static)
        if not val:
            status.update(Text("Name cannot be empty."))
            status.add_class("error")
            return
        if self._disallow_value is not None and val == self._disallow_value:
            status.update(Text("New name must be different."))
            status.add_class("error")
            return
        self.dismiss(val)

    def on_input_changed(self, event: Input.Changed) -> None:
        if event.input.id == "sql-name-input":
            status = self.query_one("#sql-name-status", Static)
            status.update("")
            status.remove_class("error")
            self._refresh_preview()

    def on_input_submitted(self, event: Input.Submitted) -> None:
        if event.input.id == "sql-name-input":
            self._submit()

    def on_button_pressed(self, event: Button.Pressed) -> None:
        if event.button.id == "btn-name-cancel":
            self.dismiss(None)
        elif event.button.id == "btn-name-ok":
            self._submit()


@dataclass(slots=True)
class ExportConfig:
    path: Path
    fmt: ExportFormat
    scope: Literal["all", "page"]
    table_name: str


class ExportModal(BaseModal[ExportConfig | None]):
    """Dialog to choose export format, scope, target table, and output path."""

    def __init__(
        self,
        *,
        default_stem: str,
        default_table: str,
        allow_full_table: bool = False,
        page_row_count: int = 0,
        total_row_count: int = 0,
        subtitle: str = "",
        all_scope_label: str = "",
        page_scope_label: str = "",
    ) -> None:
        super().__init__("Export Data")
        self._default_stem = default_stem
        self._default_table = default_table
        self._allow_full_table = allow_full_table
        self._page_row_count = page_row_count
        self._total_row_count = total_row_count
        self._subtitle = subtitle
        self._all_scope_label = all_scope_label
        self._page_scope_label = page_scope_label

    def compose_body(self) -> ComposeResult:
        if self._subtitle:
            yield Static(Text(self._subtitle), classes="modal-meta")
        yield Label("Format", classes="modal-label")
        yield Select[str](
            [
                ("CSV (.csv)", "csv"),
                ("JSON (.json)", "json"),
                ("SQL INSERT (.sql)", "sql"),
            ],
            value="csv",
            allow_blank=False,
            id="export-format",
        )
        if self._allow_full_table:
            all_label = (
                self._all_scope_label
                or f"All matching rows ({self._total_row_count} rows)"
            )
            page_label = (
                self._page_scope_label
                or f"Current page only ({self._page_row_count} rows)"
            )
            yield Label("Scope", classes="modal-label")
            yield Select[str](
                [
                    (all_label, "all"),
                    (page_label, "page"),
                ],
                value="all",
                allow_blank=False,
                id="export-scope",
            )
        with Vertical(id="export-table-field", classes="hidden"):
            yield Label("Target table", classes="modal-label")
            yield Input(value=self._default_table, id="export-table-input")
        yield Label("File path", classes="modal-label")
        yield Input(
            value=str(Path.cwd() / f"{self._default_stem}.csv"),
            id="export-path-input",
        )
        yield Static("", id="export-status", classes="modal-status")

    def compose_buttons(self) -> ComposeResult:
        yield Button("Cancel", id="btn-export-cancel")
        yield Button("Export", id="btn-export-ok", classes="btn-primary")

    def on_mount(self) -> None:
        self.query_one("#export-path-input", Input).focus()

    def on_select_changed(self, event: Select.Changed) -> None:
        if event.select.id != "export-format":
            return
        fmt = str(event.value)
        table_field = self.query_one("#export-table-field", Vertical)
        if fmt == "sql":
            table_field.remove_class("hidden")
        else:
            table_field.add_class("hidden")
        path_input = self.query_one("#export-path-input", Input)
        raw = path_input.value.strip()
        if raw:
            ext = f".{fmt}"
            path_obj = Path(raw)
            if path_obj.suffix.lower() in (".csv", ".json", ".sql"):
                path_input.value = str(path_obj.with_suffix(ext))
            else:
                path_input.value = raw + ext

    def _submit(self) -> None:
        status = self.query_one("#export-status", Static)
        fmt_val = str(self.query_one("#export-format", Select).value)
        fmt: ExportFormat = fmt_val if fmt_val in ("csv", "json", "sql") else "csv"  # type: ignore[assignment]
        raw_path = self.query_one("#export-path-input", Input).value.strip()
        if not raw_path:
            status.update(Text("File path cannot be empty."))
            status.add_class("error")
            return
        table_name = self.query_one("#export-table-input", Input).value.strip()
        if fmt == "sql" and not table_name:
            status.update(Text("Target table cannot be empty for SQL export."))
            status.add_class("error")
            return
        scope: Literal["all", "page"] = "page"
        if self._allow_full_table:
            scope_val = str(self.query_one("#export-scope", Select).value)
            scope = "all" if scope_val == "all" else "page"
        self.dismiss(
            ExportConfig(
                path=Path(raw_path).expanduser(),
                fmt=fmt,
                scope=scope,
                table_name=table_name or self._default_table,
            )
        )

    def on_input_submitted(self, event: Input.Submitted) -> None:
        if event.input.id in ("export-path-input", "export-table-input"):
            self._submit()

    def on_button_pressed(self, event: Button.Pressed) -> None:
        if event.button.id == "btn-export-cancel":
            self.dismiss(None)
        elif event.button.id == "btn-export-ok":
            self._submit()


class ObjectDdlModal(BaseModal[Literal["query"] | None]):
    """Read-only dialog displaying DDL/definition text for an extended schema object."""

    dialog_classes = "modal-dialog modal-xl"

    def __init__(self, title: str, ddl: str, *, subtitle: str = "") -> None:
        super().__init__(title)
        self._ddl = ddl
        self._subtitle = subtitle

    def compose_body(self) -> ComposeResult:
        if self._subtitle:
            yield Static(Text(self._subtitle), classes="modal-meta")
        yield TextArea(
            self._ddl,
            language=detect_sql_language(),
            read_only=True,
            show_line_numbers=True,
            id="object-ddl-text",
        )

    def compose_buttons(self) -> ComposeResult:
        yield Button("Copy", id="btn-ddl-copy")
        yield Button("Open in SQL", id="btn-ddl-query")
        yield Button("Close", id="btn-ddl-close", classes="btn-primary")

    def on_mount(self) -> None:
        self.query_one("#object-ddl-text", TextArea).focus()

    def on_button_pressed(self, event: Button.Pressed) -> None:
        if event.button.id == "btn-ddl-copy":
            self.app.copy_to_clipboard(self._ddl)
            self.notify("Copied DDL to clipboard.")
        elif event.button.id == "btn-ddl-query":
            self.dismiss("query")
        elif event.button.id == "btn-ddl-close":
            self.dismiss(None)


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
        self.run_worker(self._load(), exclusive=True)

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
            self._set_status(f"Failed to load sessions: {exc}", "error")
            self.query_one("#sessions-meta", Static).update(Text("Error loading sessions."))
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
            self._set_status(str(exc), "error")
            return
        self._set_status(message, "ok")
        await self._load()

    def action_refresh_sessions(self) -> None:
        self._set_status("")
        self.run_worker(self._load(), exclusive=True)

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


@dataclass(slots=True)
class RunScriptConfig:
    path: Path
    transactional: bool


class RunScriptModal(BaseModal[RunScriptConfig | None]):
    """Dialog to choose a .sql script file and transaction mode for streaming execution."""

    dialog_classes = "modal-dialog modal-wide"

    def __init__(self, default_path: Path, *, subtitle: str = "") -> None:
        super().__init__("Run SQL Script")
        self._default_path = default_path
        self._subtitle = subtitle

    def compose_body(self) -> ComposeResult:
        if self._subtitle:
            yield Static(Text(self._subtitle), classes="modal-meta")
        yield Label("SQL script file", classes="modal-label")
        yield Input(value=str(self._default_path), id="script-path-input")
        yield Label("Transaction mode", classes="modal-label")
        yield Select[str](
            [
                ("Single transaction (rollback all on error)", "single"),
                ("Commit each statement (stop on error)", "per_statement"),
            ],
            value="single",
            allow_blank=False,
            id="script-txn-mode",
        )
        yield Static("", id="script-status", classes="modal-status")

    def compose_buttons(self) -> ComposeResult:
        yield Button("Cancel", id="btn-script-cancel")
        yield Button("Run Script", id="btn-script-ok", classes="btn-primary")

    def on_mount(self) -> None:
        self.query_one("#script-path-input", Input).focus()

    def _submit(self) -> None:
        raw = self.query_one("#script-path-input", Input).value.strip()
        status = self.query_one("#script-status", Static)
        if not raw:
            status.update(Text("File path cannot be empty."))
            status.add_class("error")
            return
        path = Path(raw).expanduser()
        if not path.is_file():
            status.update(Text(f"File not found: {path}"))
            status.add_class("error")
            return
        mode = str(self.query_one("#script-txn-mode", Select).value)
        self.dismiss(RunScriptConfig(path=path, transactional=(mode == "single")))

    def on_input_submitted(self, event: Input.Submitted) -> None:
        if event.input.id == "script-path-input":
            self._submit()

    def on_button_pressed(self, event: Button.Pressed) -> None:
        if event.button.id == "btn-script-cancel":
            self.dismiss(None)
        elif event.button.id == "btn-script-ok":
            self._submit()


class CsvImportModal(BaseModal[ImportResult | None]):
    """Dialog to inspect, map, preview, and batch-import a CSV file into a table."""

    dialog_classes = "modal-dialog modal-xl modal-csv-import"
    BINDINGS = [
        ("escape", "cancel", "Cancel"),
        ("alt+c", "cancel_import", "Cancel Import"),
    ]

    def __init__(
        self,
        *,
        driver: DatabaseDriver,
        schema: str,
        table: str,
        columns: list[ColumnInfo],
        default_path: Path | None = None,
    ) -> None:
        super().__init__(f"Import CSV: {table}")
        self._driver = driver
        self._schema = schema
        self._table = table
        self._columns = list(columns)
        self._default_path = default_path or (Path.cwd() / f"{table}.csv")
        self._col_by_name = {col.name: col for col in self._columns}
        self._loaded_path: Path | None = None
        self._inspection: CsvInspection | None = None
        self._importing = False
        self._reloading_options = False

    def compose_body(self) -> ComposeResult:
        target = qualify_table(self._schema, self._table, self._driver.dialect)
        yield Static(Text(f"Target: {target} ({self._driver.dialect})"), classes="modal-meta")
        with Horizontal(classes="csv-path-row"):
            yield Input(
                value=str(self._default_path),
                placeholder="/path/to/data.csv",
                id="csv-path-input",
            )
            yield Button("Load", id="btn-csv-load")
        with Horizontal(classes="csv-options-row"):
            yield Select[str](
                [
                    ("Auto", "auto"),
                    ("Comma (,)", ","),
                    ("Semicolon (;)", ";"),
                    ("Tab (\\t)", "\t"),
                    ("Pipe (|)", "|"),
                ],
                value="auto",
                allow_blank=False,
                id="csv-delimiter",
            )
            yield Input(value="500", placeholder="500", id="csv-batch-size")
            yield Checkbox("Header", value=True, id="csv-has-header")
            yield Checkbox("Empty->NULL", value=True, id="csv-empty-null")
        yield Label("Column Mapping (CSV -> Table)", classes="modal-label")
        yield Vertical(id="csv-mapping-list")
        yield Label("Preview", classes="modal-label")
        yield DataTable(id="csv-preview-table", cursor_type="row", zebra_stripes=True)
        yield Static("", id="csv-sql-preview", classes="modal-meta")
        yield Static(
            "Enter a CSV path and click Load (or press Enter).",
            id="csv-import-status",
            classes="modal-status",
        )

    def compose_buttons(self) -> ComposeResult:
        yield Button("Cancel", id="btn-csv-cancel")
        yield Button("Import", id="btn-csv-ok", classes="btn-primary", disabled=True)

    def on_mount(self) -> None:
        self.query_one("#csv-path-input", Input).focus()

    def _set_status(self, message: str, kind: str = "") -> None:
        status = self.query_one("#csv-import-status", Static)
        status.update(Text(message))
        status.remove_class("error")
        status.remove_class("ok")
        if kind:
            status.add_class(kind)

    def _set_controls_disabled(self, disabled: bool) -> None:
        for selector in (
            "#csv-path-input",
            "#btn-csv-load",
            "#csv-delimiter",
            "#csv-batch-size",
            "#csv-has-header",
            "#csv-empty-null",
            "#btn-csv-ok",
        ):
            self.query_one(selector).disabled = disabled
        for sel in self.query(".csv-map-target"):
            sel.disabled = disabled

    def _collect_mapping(self) -> tuple[list[tuple[int, ColumnInfo]], str | None]:
        mapping: list[tuple[int, ColumnInfo]] = []
        seen: set[str] = set()
        for idx, sel in enumerate(self.query(".csv-map-target")):
            target_name = str(sel.value)
            if not target_name:
                continue
            if target_name in seen:
                return [], f"Duplicate target column mapping: {target_name}"
            col = self._col_by_name.get(target_name)
            if col is None:
                continue
            seen.add(target_name)
            mapping.append((idx, col))
        if not mapping:
            return [], "Map at least one CSV column to a table column."
        return mapping, None

    def _refresh_sql_preview(self) -> bool:
        mapping, error = self._collect_mapping()
        sql_box = self.query_one("#csv-sql-preview", Static)
        import_btn = self.query_one("#btn-csv-ok", Button)
        if error is not None or self._inspection is None:
            sql_box.update(Text(""))
            if error is not None and self._inspection is not None:
                self._set_status(error, "error")
            import_btn.disabled = True
            return False
        _, preview = build_batch_insert_statement(
            self._driver.dialect,
            self._schema,
            self._table,
            [col.name for _, col in mapping],
        )
        sql_box.update(Text(preview))
        import_btn.disabled = self._importing
        return True

    def _format_delimiter_label(self, delimiter: str) -> str:
        if delimiter == "\t":
            return "TAB"
        return repr(delimiter)

    async def _load_csv_file(self) -> None:
        if self._importing:
            return
        raw_path = self.query_one("#csv-path-input", Input).value.strip()
        if not raw_path:
            self._set_status("CSV file path cannot be empty.", "error")
            return
        path = Path(raw_path).expanduser()
        if not path.is_file():
            self._set_status(f"File not found: {path}", "error")
            return
        delim_val = str(self.query_one("#csv-delimiter", Select).value)
        has_header = self.query_one("#csv-has-header", Checkbox).value
        try:
            inspection = await asyncio.to_thread(
                inspect_csv_file,
                path,
                delimiter=delim_val,
                has_header=has_header,
            )
        except (OSError, UnicodeDecodeError, csv.Error) as exc:
            self._set_status(f"Failed to read CSV: {exc}", "error")
            return

        self._loaded_path = path
        self._inspection = inspection
        self._reloading_options = True
        try:
            mapping_box = self.query_one("#csv-mapping-list", Vertical)
            await mapping_box.remove_children()
            target_options: list[tuple[str, str]] = [("-- Skip --", "")]
            target_options.extend((f"{c.name} ({c.data_type})", c.name) for c in self._columns)
            auto_targets = auto_map_csv_columns(
                inspection.headers,
                self._columns,
                has_header=has_header,
            )
            rows_to_mount: list[Horizontal] = []
            for idx, (header, target_col) in enumerate(
                zip(inspection.headers, auto_targets, strict=True)
            ):
                rows_to_mount.append(
                    Horizontal(
                        Static(Text(f"{idx + 1}. {header}"), classes="csv-map-src"),
                        Select[str](
                            target_options,
                            value=target_col,
                            allow_blank=False,
                            classes="csv-map-target",
                            id=f"csv-map-{idx}",
                        ),
                        classes="csv-map-row",
                    )
                )
            if rows_to_mount:
                await mapping_box.mount(*rows_to_mount)

            preview_grid = self.query_one("#csv-preview-table", DataTable)
            preview_grid.clear(columns=True)
            if inspection.headers:
                preview_grid.add_columns(*inspection.headers)
                for row in inspection.preview_rows:
                    padded = [
                        Text(format_cell(row[i] if i < len(row) else "", max_len=24))
                        for i in range(len(inspection.headers))
                    ]
                    preview_grid.add_row(*padded)
        finally:
            self._reloading_options = False

        if not inspection.headers:
            self._set_status("CSV file is empty.", "error")
            self.query_one("#btn-csv-ok", Button).disabled = True
            self.query_one("#csv-sql-preview", Static).update(Text(""))
            return

        row_info = (
            f"{inspection.estimated_rows} rows"
            if inspection.estimated_rows is not None
            else f"{inspection.file_size / (1024 * 1024):.1f} MB"
        )
        ok = self._refresh_sql_preview()
        if ok:
            self._set_status(
                f"Loaded {path.name}: {len(inspection.headers)} cols, {row_info}, "
                f"delim={self._format_delimiter_label(inspection.delimiter)}",
                "ok",
            )

    def _on_import_progress(self, inserted: int) -> None:
        if self.is_mounted and self._importing:
            self._set_status(f"Importing: {inserted} row(s) staged... (Alt+C to cancel)")

    async def _run_import(self) -> None:
        if self._importing or self._loaded_path is None or self._inspection is None:
            return
        mapping, error = self._collect_mapping()
        if error is not None:
            self._set_status(error, "error")
            return
        raw_batch = self.query_one("#csv-batch-size", Input).value.strip() or "500"
        try:
            batch_size = int(raw_batch)
        except ValueError:
            self._set_status("Batch size must be a positive integer.", "error")
            return
        if batch_size <= 0:
            self._set_status("Batch size must be a positive integer.", "error")
            return

        has_header = self.query_one("#csv-has-header", Checkbox).value
        empty_as_null = self.query_one("#csv-empty-null", Checkbox).value
        delimiter = self._inspection.delimiter
        csv_path = self._loaded_path
        target_cols = [col.name for _, col in mapping]

        self._importing = True
        self._set_controls_disabled(True)
        self._set_status("Importing... (Alt+C to cancel)")
        try:
            def _do_import() -> ImportResult:
                row_iter = iter_csv_import_rows(
                    csv_path,
                    delimiter=delimiter,
                    has_header=has_header,
                    column_mapping=mapping,
                    empty_as_null=empty_as_null,
                    dialect=self._driver.dialect,
                )
                return self._driver.import_rows(
                    self._schema,
                    self._table,
                    target_cols,
                    row_iter,
                    batch_size=batch_size,
                    on_progress=lambda n: self.app.call_from_thread(self._on_import_progress, n),
                )

            result = await asyncio.to_thread(_do_import)
        except QueryCancelledError:
            self._importing = False
            if self.is_mounted:
                self._set_controls_disabled(False)
                self._set_status("Import cancelled (rolled back).", "error")
            return
        except (DatabaseError, OSError, UnicodeDecodeError, csv.Error, ValueError) as exc:
            self._importing = False
            if self.is_mounted:
                self._set_controls_disabled(False)
                self._set_status(str(exc), "error")
            return

        self._importing = False
        self.dismiss(result)

    def _request_cancel(self) -> None:
        self._set_status("Cancelling...")
        self.run_worker(asyncio.to_thread(self._driver.cancel_query), exclusive=False)

    def action_cancel_import(self) -> None:
        if self._importing:
            self._request_cancel()

    def action_cancel(self) -> None:
        if self._importing:
            self._request_cancel()
            return
        self.dismiss(None)

    def on_select_changed(self, event: Select.Changed) -> None:
        if self._reloading_options or self._importing:
            return
        if event.select.id == "csv-delimiter" and self._loaded_path is not None:
            self.run_worker(self._load_csv_file(), exclusive=True)
        elif event.select.has_class("csv-map-target"):
            self._refresh_sql_preview()

    def on_checkbox_changed(self, event: Checkbox.Changed) -> None:
        if self._reloading_options or self._importing:
            return
        if event.checkbox.id == "csv-has-header" and self._loaded_path is not None:
            self.run_worker(self._load_csv_file(), exclusive=True)

    def on_input_submitted(self, event: Input.Submitted) -> None:
        if event.input.id == "csv-path-input":
            self.run_worker(self._load_csv_file(), exclusive=True)
        elif event.input.id == "csv-batch-size" and not self.query_one("#btn-csv-ok", Button).disabled:
            self.run_worker(self._run_import(), exclusive=True)

    def on_button_pressed(self, event: Button.Pressed) -> None:
        if event.button.id == "btn-csv-cancel":
            self.action_cancel()
        elif event.button.id == "btn-csv-load":
            self.run_worker(self._load_csv_file(), exclusive=True)
        elif event.button.id == "btn-csv-ok":
            self.run_worker(self._run_import(), exclusive=True)


@dataclass(slots=True)
class TableDesignResult:
    table_name: str
    statements: list[str]
    preview_sql: str
    dropped_columns: set[str]
    renamed_columns: dict[str, str]


_FK_ACTION_OPTIONS_DEL: list[tuple[str, str]] = [
    ("DEL: default", ""),
    ("CASCADE", "CASCADE"),
    ("RESTRICT", "RESTRICT"),
    ("SET NULL", "SET NULL"),
    ("NO ACTION", "NO ACTION"),
    ("SET DEFAULT", "SET DEFAULT"),
]
_FK_ACTION_OPTIONS_UPD: list[tuple[str, str]] = [
    ("UPD: default", ""),
    ("CASCADE", "CASCADE"),
    ("RESTRICT", "RESTRICT"),
    ("SET NULL", "SET NULL"),
    ("NO ACTION", "NO ACTION"),
    ("SET DEFAULT", "SET DEFAULT"),
]


class TableDesignerModal(BaseModal[TableDesignResult | None]):
    """Dialog to design CREATE TABLE or ALTER TABLE DDL with live SQL preview."""

    dialog_classes = "modal-dialog modal-xl modal-table-designer"

    def __init__(
        self,
        *,
        mode: Literal["create", "alter"],
        dialect: str,
        schema: str,
        table: str = "",
        columns: list[ColumnInfo] | None = None,
        indexes: list[IndexInfo] | None = None,
        foreign_keys: list[ForeignKeyInfo] | None = None,
    ) -> None:
        title = "Create Table" if mode == "create" else f"Alter Table: {table}"
        super().__init__(title)
        self._mode = mode
        self._dialect = dialect
        self._schema = schema
        self._table = table
        self._orig_cols = list(columns or [])
        self._orig_idxs = list(indexes or [])
        self._orig_fks = list(foreign_keys or [])

        self._create_cols: list[ColumnDef] = []
        self._create_idxs: list[IndexDef] = []
        self._create_fks: list[ForeignKeyDef] = []
        self._alter_ops: list[tuple[str, Any]] = []

        self._col_row_meta: list[tuple[str, str, int | None]] = []
        self._idx_row_meta: list[tuple[str, str, int | None]] = []
        self._fk_row_meta: list[tuple[str, str, int | None]] = []
        self._pending_result: TableDesignResult | None = None

    def compose_body(self) -> ComposeResult:
        if self._mode == "create":
            with Horizontal(classes="td-table-row"):
                yield Static("Table:", classes="td-inline-label")
                yield Input(
                    value=self._table,
                    placeholder="new_table_name",
                    id="td-table-name",
                    classes="td-compact-input",
                )
                yield Static(
                    Text(f"{self._schema} ({self._dialect})"),
                    classes="td-scope-meta",
                )
        else:
            target = qualify_table(self._schema, self._table, self._dialect)
            yield Static(Text(f"Target: {target} ({self._dialect})"), classes="modal-meta")

        with TabbedContent(id="td-tabs", classes="td-tabs"):
            with TabPane("Columns", id="td-tab-columns"):
                yield DataTable(id="td-cols-table", cursor_type="row", zebra_stripes=True)
                with Horizontal(classes="td-form-row"):
                    yield Input(
                        placeholder="column_name",
                        id="td-col-name",
                        classes="td-compact-input td-w-name",
                    )
                    yield Input(
                        placeholder="INTEGER / TEXT",
                        id="td-col-type",
                        classes="td-compact-input td-w-type",
                    )
                    yield Input(
                        placeholder="default expr",
                        id="td-col-default",
                        classes="td-compact-input td-w-default",
                    )
                    yield Checkbox("Null", value=True, id="td-col-nullable")
                    if self._mode == "create":
                        yield Checkbox("PK", value=False, id="td-col-pk")
                with Horizontal(classes="td-action-row"):
                    yield Button("+ Add Col", id="btn-td-add-col")
                    if self._mode == "alter":
                        yield Button("Rename Col", id="btn-td-rename-col")
                    yield Button(
                        "Drop Col" if self._mode == "alter" else "Remove Col",
                        id="btn-td-del-col",
                        classes="btn-danger",
                    )
            with TabPane("Indexes", id="td-tab-indexes"):
                yield DataTable(id="td-idx-table", cursor_type="row", zebra_stripes=True)
                with Horizontal(classes="td-form-row"):
                    yield Input(
                        placeholder="idx_name",
                        id="td-idx-name",
                        classes="td-compact-input td-w-name",
                    )
                    yield Input(
                        placeholder="col1, col2",
                        id="td-idx-cols",
                        classes="td-compact-input td-w-cols",
                    )
                    yield Checkbox("Unique", value=False, id="td-idx-unique")
                with Horizontal(classes="td-action-row"):
                    yield Button("+ Add Index", id="btn-td-add-idx")
                    yield Button(
                        "Drop Index" if self._mode == "alter" else "Remove Index",
                        id="btn-td-del-idx",
                        classes="btn-danger",
                    )
            with TabPane("Foreign Keys", id="td-tab-fks"):
                yield DataTable(id="td-fk-table", cursor_type="row", zebra_stripes=True)
                if self._mode == "alter" and self._dialect == "sqlite":
                    yield Static(
                        "SQLite does not support ALTER TABLE ADD/DROP FOREIGN KEY.",
                        id="td-fk-unsupported",
                        classes="modal-status error",
                    )
                else:
                    with Horizontal(classes="td-form-row"):
                        yield Input(
                            placeholder="column",
                            id="td-fk-col",
                            classes="td-compact-input td-w-fk",
                        )
                        yield Input(
                            placeholder="ref_table",
                            id="td-fk-ref-table",
                            classes="td-compact-input td-w-fk",
                        )
                        yield Input(
                            placeholder="ref_col",
                            id="td-fk-ref-col",
                            classes="td-compact-input td-w-fk",
                        )
                    with Horizontal(classes="td-form-row"):
                        yield Input(
                            placeholder="fk_name (opt)",
                            id="td-fk-name",
                            classes="td-compact-input td-w-fk",
                        )
                        yield Select[str](
                            _FK_ACTION_OPTIONS_DEL,
                            value="",
                            allow_blank=False,
                            id="td-fk-on-delete",
                            classes="td-compact-select",
                        )
                        yield Select[str](
                            _FK_ACTION_OPTIONS_UPD,
                            value="",
                            allow_blank=False,
                            id="td-fk-on-update",
                            classes="td-compact-select",
                        )
                    with Horizontal(classes="td-action-row"):
                        yield Button("+ Add FK", id="btn-td-add-fk")
                        yield Button(
                            "Drop FK" if self._mode == "alter" else "Remove FK",
                            id="btn-td-del-fk",
                            classes="btn-danger",
                        )

        yield Label("SQL Preview", classes="modal-label")
        yield Static("", id="td-sql-preview", classes="modal-preview")
        yield Static("", id="td-status", classes="modal-status")

    def compose_buttons(self) -> ComposeResult:
        yield Button("Cancel", id="btn-td-cancel")
        if self._mode == "alter":
            yield Button("Reset", id="btn-td-reset")
        yield Button(
            "Preview & Execute",
            id="btn-td-ok",
            classes="btn-primary",
            disabled=True,
        )

    def on_mount(self) -> None:
        self._init_tables()
        self._refresh_all()
        if self._mode == "create":
            self.query_one("#td-table-name", Input).focus()
        else:
            self.query_one("#td-col-name", Input).focus()

    def _init_tables(self) -> None:
        cols_tbl = self.query_one("#td-cols-table", DataTable)
        if self._mode == "alter":
            cols_tbl.add_columns("Status", "Name", "Type", "Null", "Default", "PK")
        else:
            cols_tbl.add_columns("Name", "Type", "Null", "Default", "PK")

        idx_tbl = self.query_one("#td-idx-table", DataTable)
        if self._mode == "alter":
            idx_tbl.add_columns("Status", "Index", "Unique", "Columns")
        else:
            idx_tbl.add_columns("Index", "Unique", "Columns")

        fk_tbl = self.query_one("#td-fk-table", DataTable)
        if self._mode == "alter":
            fk_tbl.add_columns("Status", "Name", "Column", "References", "On Update", "On Delete")
        else:
            fk_tbl.add_columns("Name", "Column", "References", "On Update", "On Delete")

    def _set_status(self, message: str, kind: str = "") -> None:
        status = self.query_one("#td-status", Static)
        status.update(Text(message))
        status.remove_class("error")
        status.remove_class("ok")
        if kind:
            status.add_class(kind)

    def _project_alter_state(
        self,
    ) -> tuple[
        list[tuple[str, ColumnDef, int | None]],
        list[tuple[str, IndexDef, int | None]],
        list[tuple[str, ForeignKeyDef, int | None]],
        list[str],
        set[str],
        dict[str, str],
    ]:
        col_rows: list[tuple[str, ColumnDef, int | None]] = [
            (
                "",
                ColumnDef(
                    name=c.name,
                    data_type=c.data_type,
                    nullable=c.nullable,
                    default="" if c.default is None else c.default,
                    is_primary_key=c.is_primary_key,
                ),
                None,
            )
            for c in self._orig_cols
        ]
        idx_rows: list[tuple[str, IndexDef, int | None]] = [
            ("", IndexDef(name=ix.name, columns=list(ix.columns), unique=ix.unique), None)
            for ix in self._orig_idxs
        ]
        fk_rows: list[tuple[str, ForeignKeyDef, int | None]] = [
            (
                "",
                ForeignKeyDef(
                    column=fk.column,
                    ref_table=fk.ref_table,
                    ref_column=fk.ref_column,
                    on_update=fk.on_update,
                    on_delete=fk.on_delete,
                    name=fk.constraint_name,
                    ref_schema=fk.ref_schema,
                ),
                None,
            )
            for fk in self._orig_fks
        ]
        statements: list[str] = []
        dropped_cols: set[str] = set()
        renamed_cols: dict[str, str] = {}

        for op_idx, (kind, payload) in enumerate(self._alter_ops):
            if kind == "add_col":
                col_rows.append(("ADD", payload, op_idx))
                sql, _ = build_add_column_statement(
                    self._dialect, self._schema, self._table, payload
                )
                statements.append(sql)
            elif kind == "drop_col":
                target = str(payload)
                for i, (st, cdef, oidx) in enumerate(col_rows):
                    if st != "DROP" and cdef.name == target:
                        col_rows[i] = ("DROP", cdef, oidx)
                        break
                dropped_cols.add(target)
                sql, _ = build_drop_column_statement(
                    self._dialect, self._schema, self._table, target
                )
                statements.append(sql)
            elif kind == "rename_col":
                old_name, new_name = payload
                for i, (st, cdef, oidx) in enumerate(col_rows):
                    if st != "DROP" and cdef.name == old_name:
                        col_rows[i] = (
                            "ADD" if st == "ADD" else "REN",
                            ColumnDef(
                                name=new_name,
                                data_type=cdef.data_type,
                                nullable=cdef.nullable,
                                default=cdef.default,
                                is_primary_key=cdef.is_primary_key,
                            ),
                            oidx,
                        )
                        break
                # Track chained renames from original column name
                remapped = False
                for orig_name, cur_name in list(renamed_cols.items()):
                    if cur_name == old_name:
                        renamed_cols[orig_name] = new_name
                        remapped = True
                if not remapped:
                    renamed_cols[old_name] = new_name
                sql, _ = build_rename_column_statement(
                    self._dialect, self._schema, self._table, old_name, new_name
                )
                statements.append(sql)
            elif kind == "add_idx":
                idx_rows.append(("ADD", payload, op_idx))
                sql, _ = build_create_index_statement(
                    self._dialect, self._schema, self._table, payload
                )
                statements.append(sql)
            elif kind == "drop_idx":
                idx_name = str(payload)
                for i, (st, idef, oidx) in enumerate(idx_rows):
                    if st != "DROP" and idef.name == idx_name:
                        idx_rows[i] = ("DROP", idef, oidx)
                        break
                sql, _ = build_drop_index_statement(
                    self._dialect, self._schema, self._table, idx_name
                )
                statements.append(sql)
            elif kind == "add_fk":
                fk_rows.append(("ADD", payload, op_idx))
                sql, _ = build_add_foreign_key_statement(
                    self._dialect, self._schema, self._table, payload
                )
                statements.append(sql)
            elif kind == "drop_fk":
                cname = str(payload)
                for i, (st, fdef, oidx) in enumerate(fk_rows):
                    if st != "DROP" and fdef.name == cname:
                        fk_rows[i] = ("DROP", fdef, oidx)
                        break
                sql, _ = build_drop_foreign_key_statement(
                    self._dialect, self._schema, self._table, cname
                )
                statements.append(sql)

        return col_rows, idx_rows, fk_rows, statements, dropped_cols, renamed_cols

    def _refresh_all(self) -> None:
        cols_tbl = self.query_one("#td-cols-table", DataTable)
        idx_tbl = self.query_one("#td-idx-table", DataTable)
        fk_tbl = self.query_one("#td-fk-table", DataTable)
        cols_tbl.clear(columns=False)
        idx_tbl.clear(columns=False)
        fk_tbl.clear(columns=False)
        self._col_row_meta = []
        self._idx_row_meta = []
        self._fk_row_meta = []

        preview_box = self.query_one("#td-sql-preview", Static)
        ok_btn = self.query_one("#btn-td-ok", Button)

        if self._mode == "create":
            for i, col in enumerate(self._create_cols):
                cols_tbl.add_row(
                    Text(col.name),
                    Text(col.data_type),
                    Text("YES" if col.nullable else "NO"),
                    Text(col.default),
                    Text("PK" if col.is_primary_key else ""),
                )
                self._col_row_meta.append(("", col.name, i))
            for i, idx in enumerate(self._create_idxs):
                idx_tbl.add_row(
                    Text(idx.name),
                    Text("YES" if idx.unique else "NO"),
                    Text(", ".join(idx.columns)),
                )
                self._idx_row_meta.append(("", idx.name, i))
            for i, fk in enumerate(self._create_fks):
                fk_tbl.add_row(
                    Text(fk.name),
                    Text(fk.column),
                    Text(f"{fk.ref_table}({fk.ref_column})"),
                    Text(fk.on_update),
                    Text(fk.on_delete),
                )
                self._fk_row_meta.append(("", fk.name, i))

            table_name = self.query_one("#td-table-name", Input).value.strip()
            if not table_name or not self._create_cols:
                self._pending_result = None
                preview_box.update(
                    Text("-- Enter a table name and add at least one column.")
                )
                ok_btn.disabled = True
                return
            try:
                stmts, preview = build_create_table_statements(
                    self._dialect,
                    self._schema,
                    table_name,
                    self._create_cols,
                    indexes=self._create_idxs,
                    foreign_keys=self._create_fks,
                )
            except ValueError as exc:
                self._pending_result = None
                preview_box.update(Text(f"-- {exc}"))
                ok_btn.disabled = True
                return
            self._pending_result = TableDesignResult(
                table_name=table_name,
                statements=stmts,
                preview_sql=preview,
                dropped_columns=set(),
                renamed_columns={},
            )
            preview_box.update(Text(preview))
            ok_btn.disabled = False
            return

        col_rows, idx_rows, fk_rows, stmts, dropped_cols, renamed_cols = (
            self._project_alter_state()
        )
        for st, cdef, oidx in col_rows:
            cols_tbl.add_row(
                Text(st),
                Text(cdef.name),
                Text(cdef.data_type),
                Text("YES" if cdef.nullable else "NO"),
                Text(cdef.default),
                Text("PK" if cdef.is_primary_key else ""),
            )
            self._col_row_meta.append((st, cdef.name, oidx))
        for st, idef, oidx in idx_rows:
            idx_tbl.add_row(
                Text(st),
                Text(idef.name),
                Text("YES" if idef.unique else "NO"),
                Text(", ".join(idef.columns)),
            )
            self._idx_row_meta.append((st, idef.name, oidx))
        for st, fdef, oidx in fk_rows:
            fk_tbl.add_row(
                Text(st),
                Text(fdef.name),
                Text(fdef.column),
                Text(f"{fdef.ref_table}({fdef.ref_column})"),
                Text(fdef.on_update),
                Text(fdef.on_delete),
            )
            self._fk_row_meta.append((st, fdef.name, oidx))

        if not stmts:
            self._pending_result = None
            preview_box.update(Text("-- No pending changes."))
            ok_btn.disabled = True
            return
        preview = "\n\n".join(f"{s};" for s in stmts)
        self._pending_result = TableDesignResult(
            table_name=self._table,
            statements=stmts,
            preview_sql=preview,
            dropped_columns=dropped_cols,
            renamed_columns=renamed_cols,
        )
        preview_box.update(Text(preview))
        ok_btn.disabled = False

    def _active_column_names(self) -> set[str]:
        if self._mode == "create":
            return {c.name.lower() for c in self._create_cols}
        col_rows, _, _, _, _, _ = self._project_alter_state()
        return {cdef.name.lower() for st, cdef, _ in col_rows if st != "DROP"}

    def _active_index_names(self) -> set[str]:
        if self._mode == "create":
            return {ix.name.lower() for ix in self._create_idxs}
        _, idx_rows, _, _, _, _ = self._project_alter_state()
        return {idef.name.lower() for st, idef, _ in idx_rows if st != "DROP"}

    def _add_column(self) -> None:
        name = self.query_one("#td-col-name", Input).value.strip()
        dtype = self.query_one("#td-col-type", Input).value.strip()
        default = self.query_one("#td-col-default", Input).value.strip()
        nullable = self.query_one("#td-col-nullable", Checkbox).value
        is_pk = (
            self.query_one("#td-col-pk", Checkbox).value if self._mode == "create" else False
        )
        if not name or not dtype:
            self._set_status("Column name and data type are required.", "error")
            return
        if name.lower() in self._active_column_names():
            self._set_status(f"Column {name!r} already exists.", "error")
            return
        cdef = ColumnDef(
            name=name,
            data_type=dtype,
            nullable=nullable,
            default=default,
            is_primary_key=is_pk,
        )
        if self._mode == "create":
            self._create_cols.append(cdef)
        else:
            self._alter_ops.append(("add_col", cdef))
        self.query_one("#td-col-name", Input).value = ""
        self.query_one("#td-col-type", Input).value = ""
        self.query_one("#td-col-default", Input).value = ""
        if self._mode == "create":
            self.query_one("#td-col-pk", Checkbox).value = False
        self._set_status(f"Added column {name}.", "ok")
        self._refresh_all()

    def _rename_column(self) -> None:
        if self._mode != "alter":
            return
        row_idx = self.query_one("#td-cols-table", DataTable).cursor_row
        if row_idx is None or not (0 <= row_idx < len(self._col_row_meta)):
            self._set_status("Select a column row to rename.", "error")
            return
        status, old_name, _ = self._col_row_meta[row_idx]
        if status == "DROP":
            self._set_status(f"Cannot rename dropped column {old_name!r}.", "error")
            return
        new_name = self.query_one("#td-col-name", Input).value.strip()
        if not new_name or new_name == old_name:
            self._set_status(
                "Enter new column name in the first field before clicking Rename Col.",
                "error",
            )
            return
        if new_name.lower() in self._active_column_names():
            self._set_status(f"Column {new_name!r} already exists.", "error")
            return
        self._alter_ops.append(("rename_col", (old_name, new_name)))
        self.query_one("#td-col-name", Input).value = ""
        self._set_status(f"Queued rename {old_name} -> {new_name}.", "ok")
        self._refresh_all()

    def _delete_column(self) -> None:
        row_idx = self.query_one("#td-cols-table", DataTable).cursor_row
        if row_idx is None or not (0 <= row_idx < len(self._col_row_meta)):
            self._set_status("Select a column row to remove/drop.", "error")
            return
        status, name, op_idx = self._col_row_meta[row_idx]
        if self._mode == "create":
            if op_idx is not None:
                self._create_cols.pop(op_idx)
            self._set_status(f"Removed column {name}.", "ok")
        elif status == "DROP":
            self._set_status(f"Column {name!r} is already marked DROP.", "error")
            return
        elif status == "ADD" and op_idx is not None:
            # Drop newly added column only if no later op references it
            later_refs = any(
                (k == "rename_col" and p[0] == name)
                or (k == "drop_col" and p == name)
                for k, p in self._alter_ops[op_idx + 1 :]
            )
            if later_refs:
                self._set_status(
                    f"Column {name!r} has later queued ops; use Reset to clear.",
                    "error",
                )
                return
            self._alter_ops.pop(op_idx)
            self._set_status(f"Removed pending column {name}.", "ok")
        else:
            self._alter_ops.append(("drop_col", name))
            self._set_status(f"Queued DROP COLUMN {name}.", "ok")
        self._refresh_all()

    def _add_index(self) -> None:
        idx_name = self.query_one("#td-idx-name", Input).value.strip()
        raw_cols = self.query_one("#td-idx-cols", Input).value
        unique = self.query_one("#td-idx-unique", Checkbox).value
        cols = [c.strip() for c in raw_cols.split(",") if c.strip()]
        if not idx_name or not cols:
            self._set_status("Index name and column(s) are required.", "error")
            return
        if idx_name.lower() in self._active_index_names():
            self._set_status(f"Index {idx_name!r} already exists.", "error")
            return
        idef = IndexDef(name=idx_name, columns=cols, unique=unique)
        if self._mode == "create":
            self._create_idxs.append(idef)
        else:
            self._alter_ops.append(("add_idx", idef))
        self.query_one("#td-idx-name", Input).value = ""
        self.query_one("#td-idx-cols", Input).value = ""
        self.query_one("#td-idx-unique", Checkbox).value = False
        self._set_status(f"Added index {idx_name}.", "ok")
        self._refresh_all()

    def _delete_index(self) -> None:
        row_idx = self.query_one("#td-idx-table", DataTable).cursor_row
        if row_idx is None or not (0 <= row_idx < len(self._idx_row_meta)):
            self._set_status("Select an index row to remove/drop.", "error")
            return
        status, idx_name, op_idx = self._idx_row_meta[row_idx]
        if self._mode == "create":
            if op_idx is not None:
                self._create_idxs.pop(op_idx)
            self._set_status(f"Removed index {idx_name}.", "ok")
        elif status == "DROP":
            self._set_status(f"Index {idx_name!r} is already marked DROP.", "error")
            return
        elif status == "ADD" and op_idx is not None:
            self._alter_ops.pop(op_idx)
            self._set_status(f"Removed pending index {idx_name}.", "ok")
        else:
            if (self._dialect == "mysql" and idx_name.upper() == "PRIMARY") or (
                self._dialect == "sqlite" and idx_name.startswith("sqlite_autoindex_")
            ):
                self._set_status(
                    f"Cannot drop internal/primary index {idx_name!r}.", "error"
                )
                return
            self._alter_ops.append(("drop_idx", idx_name))
            self._set_status(f"Queued DROP INDEX {idx_name}.", "ok")
        self._refresh_all()

    def _add_fk(self) -> None:
        if self._mode == "alter" and self._dialect == "sqlite":
            self._set_status("SQLite does not support ALTER TABLE ADD FOREIGN KEY.", "error")
            return
        col = self.query_one("#td-fk-col", Input).value.strip()
        ref_table = self.query_one("#td-fk-ref-table", Input).value.strip()
        ref_col = self.query_one("#td-fk-ref-col", Input).value.strip()
        fk_name = self.query_one("#td-fk-name", Input).value.strip()
        on_delete = str(self.query_one("#td-fk-on-delete", Select).value)
        on_update = str(self.query_one("#td-fk-on-update", Select).value)
        if not col or not ref_table or not ref_col:
            self._set_status(
                "FK column, referenced table, and referenced column are required.", "error"
            )
            return
        fdef = ForeignKeyDef(
            column=col,
            ref_table=ref_table,
            ref_column=ref_col,
            on_update=on_update,
            on_delete=on_delete,
            name=fk_name,
        )
        if self._mode == "create":
            self._create_fks.append(fdef)
        else:
            self._alter_ops.append(("add_fk", fdef))
        self.query_one("#td-fk-col", Input).value = ""
        self.query_one("#td-fk-ref-table", Input).value = ""
        self.query_one("#td-fk-ref-col", Input).value = ""
        self.query_one("#td-fk-name", Input).value = ""
        self._set_status(f"Added FK on {col}.", "ok")
        self._refresh_all()

    def _delete_fk(self) -> None:
        if self._mode == "alter" and self._dialect == "sqlite":
            self._set_status("SQLite does not support ALTER TABLE DROP FOREIGN KEY.", "error")
            return
        row_idx = self.query_one("#td-fk-table", DataTable).cursor_row
        if row_idx is None or not (0 <= row_idx < len(self._fk_row_meta)):
            self._set_status("Select a foreign key row to remove/drop.", "error")
            return
        status, cname, op_idx = self._fk_row_meta[row_idx]
        if self._mode == "create":
            if op_idx is not None:
                self._create_fks.pop(op_idx)
            self._set_status("Removed foreign key.", "ok")
        elif status == "DROP":
            self._set_status(f"Foreign key {cname!r} is already marked DROP.", "error")
            return
        elif status == "ADD" and op_idx is not None:
            self._alter_ops.pop(op_idx)
            self._set_status("Removed pending foreign key.", "ok")
        else:
            if not cname:
                self._set_status(
                    "Constraint name is unavailable; cannot generate DROP FOREIGN KEY.",
                    "error",
                )
                return
            self._alter_ops.append(("drop_fk", cname))
            self._set_status(f"Queued drop FK {cname}.", "ok")
        self._refresh_all()

    def on_input_changed(self, event: Input.Changed) -> None:
        if event.input.id == "td-table-name":
            self._refresh_all()

    def on_button_pressed(self, event: Button.Pressed) -> None:
        btn_id = event.button.id
        if btn_id == "btn-td-cancel":
            self.dismiss(None)
        elif btn_id == "btn-td-reset":
            self._alter_ops.clear()
            self._set_status("Cleared pending changes.")
            self._refresh_all()
        elif btn_id == "btn-td-add-col":
            self._add_column()
        elif btn_id == "btn-td-rename-col":
            self._rename_column()
        elif btn_id == "btn-td-del-col":
            self._delete_column()
        elif btn_id == "btn-td-add-idx":
            self._add_index()
        elif btn_id == "btn-td-del-idx":
            self._delete_index()
        elif btn_id == "btn-td-add-fk":
            self._add_fk()
        elif btn_id == "btn-td-del-fk":
            self._delete_fk()
        elif btn_id == "btn-td-ok":
            if self._pending_result is None:
                self._set_status("No valid DDL changes to execute.", "error")
                return
            self.dismiss(self._pending_result)
