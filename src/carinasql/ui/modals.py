"""Modal dialogs sharing a single BaseModal template."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any, TypeVar

from textual.app import ComposeResult
from textual.containers import Horizontal, Vertical
from textual.screen import ModalScreen
from textual.widgets import Button, Checkbox, Input, Label, Select, Static

from carinasql.config import DEFAULT_PORTS, ConnectionProfile
from carinasql.db import DatabaseError, create_driver
from carinasql.sql_utils import build_update_statement

T = TypeVar("T")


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

    def __init__(self, profile: ConnectionProfile | None = None) -> None:
        super().__init__("Edit Connection" if profile else "New Connection")
        self._existing = profile

    def compose_body(self) -> ComposeResult:
        existing = self._existing
        dialect = existing.dialect if existing else "sqlite"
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
        yield Label("Name", classes="modal-label")
        yield Input(
            value=existing.name if existing else "",
            placeholder="e.g. local-app",
            id="conn-name",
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
            yield Label("Database", classes="modal-label")
            yield Input(
                value=existing.database if existing else "",
                placeholder="database name",
                id="conn-db",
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
                    yield Input(
                        value=existing.password if existing else "",
                        password=True,
                        placeholder="password",
                        id="conn-password",
                    )

        yield Static("", id="conn-status", classes="modal-status")

    def compose_buttons(self) -> ComposeResult:
        yield Button("Test", id="btn-conn-test")
        yield Button("Cancel", id="btn-conn-cancel")
        yield Button("Save & Connect", id="btn-conn-save", classes="btn-primary")

    def on_mount(self) -> None:
        self._toggle_dialect_fields(str(self.query_one("#conn-dialect", Select).value))

    def on_select_changed(self, event: Select.Changed) -> None:
        if event.select.id == "conn-dialect":
            dialect = str(event.value)
            self._toggle_dialect_fields(dialect)
            if dialect in DEFAULT_PORTS:
                port_input = self.query_one("#conn-port", Input)
                if not self._existing or self._existing.dialect != dialect:
                    port_input.value = str(DEFAULT_PORTS[dialect])

    def _toggle_dialect_fields(self, dialect: str) -> None:
        sqlite_box = self.query_one("#sqlite-fields", Vertical)
        server_box = self.query_one("#server-fields", Vertical)
        if dialect == "sqlite":
            sqlite_box.remove_class("hidden")
            server_box.add_class("hidden")
        else:
            sqlite_box.add_class("hidden")
            server_box.remove_class("hidden")

    def _build_profile(self) -> ConnectionProfile:
        dialect = str(self.query_one("#conn-dialect", Select).value)
        if dialect not in ("sqlite", "postgresql", "mysql"):
            raise ValueError(f"Unsupported dialect: {dialect}")
        name = self.query_one("#conn-name", Input).value.strip()
        if dialect == "sqlite":
            file_path = self.query_one("#conn-file", Input).value.strip() or ":memory:"
            if not name:
                name = ":memory:" if file_path == ":memory:" else Path(file_path).name
            kwargs: dict[str, Any] = {
                "name": name,
                "dialect": dialect,
                "file_path": file_path,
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
            }
        if self._existing:
            kwargs["id"] = self._existing.id
            kwargs["ssl_mode"] = self._existing.ssl_mode
        return ConnectionProfile(**kwargs)

    def _set_status(self, message: str, kind: str = "") -> None:
        status = self.query_one("#conn-status", Static)
        status.update(message)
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
                await asyncio.to_thread(_test_connection, profile)
            except DatabaseError as exc:
                self._set_status(str(exc), "error")
                return
            self._set_status("Connection succeeded.", "ok")
            return

        if event.button.id == "btn-conn-save":
            self.dismiss(profile)


def _test_connection(profile: ConnectionProfile) -> None:
    driver = create_driver(profile)
    driver.connect()
    try:
        driver.list_schemas()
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
            f"Type: {self._data_type} | Nullable: {'YES' if self._nullable else 'NO'}",
            classes="modal-meta",
        )
        yield Input(value=initial_text, id="edit-cell-input", disabled=is_null)
        if self._nullable:
            yield Checkbox("Set NULL", value=is_null, id="edit-cell-null")
        yield Label("SQL Preview", classes="modal-label")
        yield Static("", id="edit-cell-preview", classes="modal-preview")

    def compose_buttons(self) -> ComposeResult:
        yield Button("Cancel", id="btn-edit-cancel")
        yield Button("Apply", id="btn-edit-apply", classes="btn-primary")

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
        _, _, preview = build_update_statement(
            self._dialect,
            self._schema,
            self._table,
            self._column,
            val,
            self._pk_values,
        )
        self.query_one("#edit-cell-preview", Static).update(preview)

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

    def __init__(self, title: str, sql_preview: str, confirm_label: str = "Execute") -> None:
        super().__init__(title)
        self._sql_preview = sql_preview
        self._confirm_label = confirm_label

    def compose_body(self) -> ComposeResult:
        yield Static(self._sql_preview, classes="modal-preview")

    def compose_buttons(self) -> ComposeResult:
        yield Button("Cancel", id="btn-confirm-cancel")
        yield Button(self._confirm_label, id="btn-confirm-ok", classes="btn-danger")

    def on_button_pressed(self, event: Button.Pressed) -> None:
        self.dismiss(event.button.id == "btn-confirm-ok")

    def action_cancel(self) -> None:
        self.dismiss(False)


class ExportCsvModal(BaseModal[Path | None]):
    """Dialog asking for a destination CSV file path."""

    def __init__(self, default_path: Path) -> None:
        super().__init__("Export CSV")
        self._default_path = default_path

    def compose_body(self) -> ComposeResult:
        yield Label("Destination path", classes="modal-label")
        yield Input(value=str(self._default_path), id="export-csv-path")
        yield Static("", id="export-csv-status", classes="modal-status")

    def compose_buttons(self) -> ComposeResult:
        yield Button("Cancel", id="btn-export-cancel")
        yield Button("Export", id="btn-export-ok", classes="btn-primary")

    def on_mount(self) -> None:
        self.query_one("#export-csv-path", Input).focus()

    def _submit(self) -> None:
        raw = self.query_one("#export-csv-path", Input).value.strip()
        if not raw:
            status = self.query_one("#export-csv-status", Static)
            status.update("Path cannot be empty.")
            status.add_class("error")
            return
        self.dismiss(Path(raw).expanduser())

    def on_input_submitted(self, event: Input.Submitted) -> None:
        if event.input.id == "export-csv-path":
            self._submit()

    def on_button_pressed(self, event: Button.Pressed) -> None:
        if event.button.id == "btn-export-cancel":
            self.dismiss(None)
        elif event.button.id == "btn-export-ok":
            self._submit()
