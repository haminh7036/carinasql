# Copyright (C) 2026 Minh Ha
# SPDX-License-Identifier: GPL-3.0-or-later
"""Shared OptionList autocomplete popup controller for SQL and filter inputs."""

from __future__ import annotations

from collections.abc import Callable

from rich.text import Text
from textual.geometry import Region
from textual.widgets import OptionList
from textual.widgets.option_list import Option

from carinasql.sql_complete import CompletionItem


class AutocompletePopup:
    """Manage completion items, highlight navigation, display, and positioning."""

    def __init__(
        self,
        owner,
        selector: str,
        *,
        include_detail: bool = False,
        popup_width: int = 42,
    ) -> None:
        self._owner = owner
        self._selector = selector
        self._include_detail = include_detail
        self._popup_width = popup_width
        self.items: list[CompletionItem] = []
        self.replace_start: int = 0

    def _widget(self) -> OptionList | None:
        try:
            return self._owner.query_one(self._selector, OptionList)
        except Exception:
            return None

    def is_active(self) -> bool:
        popup = self._widget()
        return popup is not None and bool(self.items) and popup.display

    def hide(self) -> None:
        self.items = []
        popup = self._widget()
        if popup is not None:
            popup.display = False

    def move(self, delta: int) -> None:
        if not self.items:
            return
        popup = self._widget()
        if popup is not None:
            current = popup.highlighted if popup.highlighted is not None else 0
            popup.highlighted = (current + delta) % len(self.items)

    def show(
        self,
        replace_start: int,
        items: list[CompletionItem],
        *,
        container: Region,
        anchor_x: int,
        anchor_y: int,
        flip_above_y: int | None = None,
    ) -> None:
        if not items:
            self.hide()
            return
        popup = self._widget()
        if popup is None:
            return
        self.replace_start = replace_start
        self.items = items
        popup.clear_options()
        for idx, item in enumerate(items):
            detail = f" {item.detail}" if self._include_detail and item.detail else ""
            popup.add_option(Option(Text(f"{item.label} [{item.kind}]{detail}"), id=str(idx)))
        popup.highlighted = 0

        screen_w = self._owner.app.size.width
        screen_h = self._owner.app.size.height
        popup_height = min(10, len(items) + 2)
        abs_x = max(0, min(anchor_x, max(0, screen_w - self._popup_width)))
        abs_y = anchor_y
        if flip_above_y is not None and abs_y + popup_height > screen_h and flip_above_y - popup_height >= 0:
            abs_y = flip_above_y - popup_height
        popup.styles.offset = (abs_x - container.x, max(0, abs_y - container.y))
        popup.display = True

    def take_selected(self, apply: Callable[[CompletionItem, int], None]) -> bool:
        if not self.items:
            return False
        popup = self._widget()
        if popup is None:
            return False
        idx = popup.highlighted if popup.highlighted is not None else 0
        if not (0 <= idx < len(self.items)):
            self.hide()
            return False
        item = self.items[idx]
        start = self.replace_start
        self.hide()
        apply(item, start)
        return True
