# Copyright (C) 2026 Minh Ha
# SPDX-License-Identifier: GPL-3.0-or-later
"""Shared BaseModal frame, filterable OptionList modal, and path validation helpers."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any, TypeVar

from rich.text import Text
from textual.app import ComposeResult
from textual.containers import Horizontal, Vertical
from textual.events import Key
from textual.screen import ModalScreen
from textual.widgets import Button, Input, Label, OptionList, Static
from textual.widgets.option_list import Option

T = TypeVar("T")
_UNSAFE_STEM_RE = re.compile(r"[^A-Za-z0-9._-]+")


def sanitize_filename_stem(stem: str, fallback: str = "export") -> str:
    cleaned = _UNSAFE_STEM_RE.sub("_", stem).strip("._")
    return cleaned or fallback


def validate_file_path(raw: str, *, must_exist: bool = False) -> tuple[Path | None, str | None]:
    if not raw:
        return None, "File path cannot be empty."
    path = Path(raw).expanduser()
    if must_exist:
        if not path.is_file():
            return None, f"File not found: {path}"
    elif path.is_dir():
        return None, f"Path is a directory: {path}"
    return path, None


class BaseModal(ModalScreen[T]):
    """Unified rounded modal frame used by all CarinaSQL dialogs."""

    BINDINGS = [("escape", "cancel", "Cancel")]
    dialog_classes: str = "modal-dialog"

    def __init__(self, title: str) -> None:
        super().__init__()
        self._modal_title = title

    def compose(self) -> ComposeResult:
        with Vertical(classes=self.dialog_classes):
            yield Label(Text(self._modal_title), classes="modal-title")
            yield from self.compose_body()
            with Horizontal(classes="modal-buttons"):
                yield from self.compose_buttons()

    def compose_body(self) -> ComposeResult:
        return ()

    def compose_buttons(self) -> ComposeResult:
        return ()

    def set_status(self, selector: str, message: str, kind: str = "") -> None:
        if not self.is_mounted:
            return
        status = self.query_one(selector, Static)
        status.update(Text(message))
        status.remove_class("error")
        status.remove_class("ok")
        if kind:
            status.add_class(kind)

    def action_cancel(self) -> None:
        self.dismiss(None)  # type: ignore[arg-type]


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
        yield OptionList(id=self.list_id, classes="filter-list")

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
