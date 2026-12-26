# Copyright (C) 2026 Minh Ha
# SPDX-License-Identifier: GPL-3.0-or-later
"""General confirmation, prompt, file-picker, name, and filter-list dialogs."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

from rich.text import Text
from textual.app import ComposeResult
from textual.widgets import Button, Input, Label, Static

from carinasql import (
    APP_COPYRIGHT,
    APP_LICENSE_SPDX,
    APP_LICENSE_URL,
    APP_NAME,
    APP_REPO_URL,
    __version__,
)
from carinasql.ui.modals.base import BaseModal, _FilterListModal, validate_file_path


class AboutModal(BaseModal[None]):
    """Dialog displaying version, copyright, license, and warranty notices."""

    dialog_classes = "modal-dialog modal-wide"

    def __init__(self) -> None:
        super().__init__(f"About {APP_NAME}")

    def compose_body(self) -> ComposeResult:
        text = (
            f"{APP_NAME} v{__version__}\n"
            f"{APP_COPYRIGHT}\n\n"
            f"License: GNU General Public License v3.0 or later ({APP_LICENSE_SPDX})\n"
            "This program comes with ABSOLUTELY NO WARRANTY, to the extent permitted by law.\n"
            "This is free software; you are welcome to redistribute and modify it under the "
            "terms of the GNU GPLv3 or later.\n\n"
            f"Full license text: LICENSE file or {APP_LICENSE_URL}\n"
            f"Source code: {APP_REPO_URL}"
        )
        yield Static(Text(text), classes="modal-preview")

    def compose_buttons(self) -> ComposeResult:
        yield Button("Close", id="btn-about-close", classes="btn-primary")

    def on_button_pressed(self, event: Button.Pressed) -> None:
        if event.button.id == "btn-about-close":
            self.dismiss(None)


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
        path, error = validate_file_path(raw, must_exist=self._must_exist)
        if error is not None or path is None:
            self.set_status("#file-path-status", error or "Invalid path.", "error")
            return
        if not self._must_exist and path.exists():
            def _on_overwrite(confirmed: bool | None) -> None:
                if confirmed:
                    self.dismiss(path)

            self.app.push_screen(
                ConfirmSqlModal(
                    "Overwrite File",
                    f"Overwrite existing file?\n{path}",
                    confirm_label="Overwrite",
                    confirm_classes="btn-danger",
                ),
                _on_overwrite,
            )
            return
        self.dismiss(path)

    def on_input_changed(self, event: Input.Changed) -> None:
        if event.input.id == "file-path-input":
            self.set_status("#file-path-status", "")

    def on_input_submitted(self, event: Input.Submitted) -> None:
        if event.input.id == "file-path-input":
            self._submit()

    def on_button_pressed(self, event: Button.Pressed) -> None:
        if event.button.id == "btn-file-cancel":
            self.dismiss(None)
        elif event.button.id == "btn-file-ok":
            self._submit()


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
        try:
            preview = self._preview_builder(candidate)
        except ValueError as exc:
            self.query_one("#sql-name-preview", Static).update(Text(""))
            self.set_status("#sql-name-status", str(exc), "error")
            return
        self.query_one("#sql-name-preview", Static).update(Text(preview))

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
