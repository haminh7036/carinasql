# Copyright (C) 2026 Minh Ha
# SPDX-License-Identifier: GPL-3.0-or-later
"""Cell inspection, DDL viewer, inline cell editor, and row insertion dialogs."""

from __future__ import annotations

from typing import Any, Literal

from rich.text import Text
from textual.app import ComposeResult
from textual.containers import Vertical
from textual.widgets import Button, Checkbox, Input, Label, Static, TextArea

from carinasql.db import ColumnInfo
from carinasql.sql_utils import build_insert_statement, build_row_update_statement
from carinasql.ui.helpers import detect_sql_language, format_full_cell, raw_cell_text
from carinasql.ui.modals.base import BaseModal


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
        yield Input(value=initial_text, id="edit-cell-input", disabled=(is_null and self._nullable))
        if self._nullable:
            yield Checkbox("Set NULL", value=is_null, id="edit-cell-null")
        yield Label("SQL Preview", classes="modal-label")
        yield Static("", id="edit-cell-preview", classes="modal-preview")

    def compose_buttons(self) -> ComposeResult:
        yield Button("Cancel", id="btn-edit-cancel")
        yield Button("Stage", id="btn-edit-apply", classes="btn-primary")

    def on_mount(self) -> None:
        self._refresh_preview()
        if self._current_value is None and self._nullable:
            self.query_one("#edit-cell-null", Checkbox).focus()
        else:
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
        yield Static("", id="insert-status", classes="modal-status")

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
                lambda: (
                    self.query_one("#insert-fields", Vertical).scroll_home(animate=False)
                    if self.is_mounted
                    else None
                )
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

    def _missing_required(self) -> list[str]:
        missing: list[str] = []
        for idx, col in enumerate(self._columns):
            if col.is_primary_key or col.nullable or col.default is not None:
                continue
            if self.query_one(f"#ins-col-{idx}", Input).value == "":
                missing.append(col.name)
        return missing

    def _refresh_preview(self) -> None:
        _, _, preview = build_insert_statement(
            self._dialect, self._schema, self._table, self._collect_values()
        )
        self.query_one("#insert-preview", Static).update(Text(preview))

    def on_input_changed(self, event: Input.Changed) -> None:
        if event.input.id and event.input.id.startswith("ins-col-"):
            self.set_status("#insert-status", "")
            self._refresh_preview()

    def on_button_pressed(self, event: Button.Pressed) -> None:
        if event.button.id == "btn-ins-cancel":
            self.dismiss(None)
        elif event.button.id == "btn-ins-ok":
            missing = self._missing_required()
            if missing:
                self.set_status(
                    "#insert-status",
                    f"Required field(s) cannot be empty: {', '.join(missing)}",
                    "error",
                )
                return
            self.dismiss(self._collect_values())
