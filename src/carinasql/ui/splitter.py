# Copyright (C) 2026 Minh Ha
# SPDX-License-Identifier: GPL-3.0-or-later
"""Draggable 1-cell splitter bar for resizing adjacent workspace panes."""

from __future__ import annotations

from collections.abc import Callable
from typing import Literal

from textual import events
from textual.widget import Widget


class PaneSplitter(Widget):
    """Vertical or horizontal divider that emits incremental drag deltas."""

    can_focus = False

    def __init__(
        self,
        orientation: Literal["vertical", "horizontal"],
        *,
        on_drag: Callable[[int], None],
        on_drag_end: Callable[[], None] | None = None,
        id: str | None = None,
        classes: str | None = None,
    ) -> None:
        super().__init__(id=id, classes=classes)
        self._orientation = orientation
        self._on_drag = on_drag
        self._on_drag_end = on_drag_end
        self._dragging = False
        self._last_pos = 0

    def render(self) -> str:
        return ""

    def _event_pos(self, event: events.MouseEvent) -> int:
        return int(event.screen_x if self._orientation == "vertical" else event.screen_y)

    def on_mouse_down(self, event: events.MouseDown) -> None:
        if event.button != 1:
            return
        self._dragging = True
        self._last_pos = self._event_pos(event)
        self.add_class("-dragging")
        self.capture_mouse(True)
        event.stop()

    def on_mouse_move(self, event: events.MouseMove) -> None:
        if not self._dragging:
            return
        pos = self._event_pos(event)
        delta = pos - self._last_pos
        if delta != 0:
            self._last_pos = pos
            self._on_drag(delta)
        event.stop()

    def on_mouse_up(self, event: events.MouseUp) -> None:
        if not self._dragging:
            return
        self._dragging = False
        self.remove_class("-dragging")
        self.capture_mouse(False)
        if self._on_drag_end is not None:
            self._on_drag_end()
        event.stop()
