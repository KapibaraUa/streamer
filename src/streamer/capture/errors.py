"""Исключения захвата и распознавание блокировки Cloudflare."""

from __future__ import annotations

from collections.abc import Mapping


class CaptureError(Exception):
    pass


class Blocked(CaptureError):
    """Площадка отвечает страницей Cloudflare (403 + `cf-mitigated` или «Just a moment»)."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


class PlaylistExpired(CaptureError):
    """Ссылка на плейлист перестала работать: нужно получить новую через `streamlink`."""


class StreamEnded(CaptureError):
    """В плейлисте появился `EXT-X-ENDLIST`."""


def cloudflare_block(status: int, headers: Mapping[str, str], text: str) -> str | None:
    """Причина блокировки или `None`. `headers` — без учёта регистра (как у `httpx`)."""
    if status != 403:
        return None
    if headers.get("cf-mitigated"):
        return f"Cloudflare: cf-mitigated={headers['cf-mitigated']}"
    if "Just a moment" in text[:20_000]:
        return "Cloudflare: проверка браузера («Just a moment»)"
    return None
