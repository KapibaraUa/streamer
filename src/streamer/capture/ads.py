"""Фильтр рекламы Twitch (чистая логика).

Признаки те же, что у плагина Twitch в `streamlink` 8.6.3: интервал `EXT-X-DATERANGE`
с `CLASS="twitch-stitched-ad"`, `ID`, начинающимся на `stitched-ad-`, или атрибутом
`X-TV-TWITCH-AD-*`; либо заголовок `EXTINF` не `live` (у рекламы Amazon он `Amazon|…`).
Пустой заголовок рекламой не считается: потерять кусок эфира хуже, чем записать рекламу.
У Kick рекламы в потоке нет.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field

AD_CLASS = "twitch-stitched-ad"
AD_ID_PREFIX = "stitched-ad-"
AD_ATTR_PREFIX = "X-TV-TWITCH-AD-"


@dataclass(frozen=True)
class DateRange:
    id: str
    klass: str | None
    start_ms: int | None
    end_ms: int | None = None
    duration_ms: int | None = None
    attrs: Mapping[str, str] = field(default_factory=dict)

    def is_ad(self) -> bool:
        return (self.klass == AD_CLASS or self.id.startswith(AD_ID_PREFIX)
                or any(k.upper().startswith(AD_ATTR_PREFIX) for k in self.attrs))

    def contains(self, t_ms: int) -> bool:
        if self.start_ms is None:
            return False
        if self.end_ms is not None:
            return self.start_ms <= t_ms < self.end_ms
        if self.duration_ms is not None:
            return self.start_ms <= t_ms < self.start_ms + self.duration_ms
        return self.start_ms <= t_ms


def is_ad_segment(platform: str, title: str | None, stream_ms: int | None,
                  dateranges: Iterable[DateRange]) -> bool:
    if platform != "twitch":
        return False
    if title and title != "live":
        return True
    if stream_ms is None:
        return False
    return any(d.is_ad() and d.contains(stream_ms) for d in dateranges)
