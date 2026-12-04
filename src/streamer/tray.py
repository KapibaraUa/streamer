"""Значок в трее (`pystray`): «Открыть», «Приостановить захват / Возобновить», «Выход»."""

from __future__ import annotations

import logging
from collections.abc import Callable
from typing import Any

from PIL import Image, ImageDraw

log = logging.getLogger(__name__)

TITLE = "Streamer"


def make_icon(recording: bool) -> Image.Image:
    """Простой значок: серый круг в покое, красный — если хоть на одном канале идёт запись."""
    img = Image.new("RGBA", (64, 64), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    color = (220, 40, 40, 255) if recording else (140, 140, 140, 255)
    draw.ellipse((6, 6, 58, 58), fill=color, outline=(255, 255, 255, 255), width=4)
    return img


class Tray:
    def __init__(self, *, on_open: Callable[[], None], on_toggle_pause: Callable[[], None],
                 is_paused: Callable[[], bool], on_exit: Callable[[], None]) -> None:
        self._on_open = on_open
        self._on_toggle_pause = on_toggle_pause
        self._is_paused = is_paused
        self._on_exit = on_exit
        self._icon: Any = None

    def run(self) -> None:
        """Блокирует главный поток до выхода."""
        import pystray

        menu = pystray.Menu(
            pystray.MenuItem("Открыть", lambda: self._on_open(), default=True),
            pystray.MenuItem(
                lambda _item: "Возобновить захват" if self._is_paused()
                else "Приостановить захват",
                lambda: self._on_toggle_pause()),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem("Выход", self._exit),
        )
        self._icon = pystray.Icon("streamer", make_icon(False), TITLE, menu)
        self._icon.run()

    def set_recording(self, recording: bool) -> None:
        if self._icon is not None:
            self._icon.icon = make_icon(recording)
            self._icon.title = f"{TITLE}: идёт запись" if recording else TITLE

    def _exit(self) -> None:
        try:
            self._on_exit()
        finally:
            if self._icon is not None:
                self._icon.stop()
