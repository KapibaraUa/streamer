"""Модель времени: время потока (UTC мс) ↔ время клипа (мс от начала `source.mp4`).

Карта времени клипа — список непрерывных кусков. Пропуск (реклама, потерянные сегменты,
переподключение) имеет нулевую длину во времени клипа: следующий кусок начинается с той же
позиции клипа, но с другим временем потока. Время потока может прыгнуть как вперёд
(обычный пропуск), так и назад (новая ссылка отдала уже виденный участок).
"""

from __future__ import annotations

import bisect
from collections.abc import Iterable
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from typing import Any, Literal, Protocol

GapReason = Literal["ad", "lost", "reconnect"]
GAP_REASONS: tuple[GapReason, ...] = ("ad", "lost", "reconnect")

# Сегмент начинает новый кусок, если его время потока расходится с концом предыдущего
# больше чем на это значение (план, пункт 28).
CONTINUITY_TOLERANCE_MS = 50


@dataclass(frozen=True)
class TimeMapPiece:
    clip_ms: int
    stream_ms: int
    duration_ms: int

    @property
    def clip_end(self) -> int:
        return self.clip_ms + self.duration_ms

    @property
    def stream_end(self) -> int:
        return self.stream_ms + self.duration_ms


@dataclass(frozen=True)
class Gap:
    clip_ms: int
    stream_ms_from: int
    stream_ms_to: int
    reason: GapReason


class SegmentTiming(Protocol):
    """Что нужно от строки индекса сегментов, чтобы построить карту."""

    @property
    def stream_ms(self) -> int: ...
    @property
    def duration_ms(self) -> int: ...
    @property
    def gap_before(self) -> str | None: ...


@dataclass
class TimeMap:
    pieces: list[TimeMapPiece]
    gaps: list[Gap] = field(default_factory=list)
    time_approx: bool = False

    def __post_init__(self) -> None:
        if not self.pieces:
            raise ValueError("карта времени без кусков")
        expected = 0
        for p in self.pieces:
            if p.clip_ms != expected or p.duration_ms <= 0:
                raise ValueError("куски карты должны идти подряд и иметь длительность > 0")
            expected = p.clip_end
        self._starts = [p.clip_ms for p in self.pieces]

    @property
    def duration_ms(self) -> int:
        return self.pieces[-1].clip_end

    def clip_to_stream(self, clip_ms: int) -> int:
        """Всегда определено: вне клипа — продолжение крайнего куска."""
        i = max(0, bisect.bisect_right(self._starts, clip_ms) - 1)
        p = self.pieces[i]
        return p.stream_ms + (clip_ms - p.clip_ms)

    def stream_to_clip(self, stream_ms: int) -> int | None:
        """`None`, если время потока попадает в пропуск или вне клипа.

        Если куски перекрываются по времени потока (скачок назад), берётся первый.
        Конец последнего куска считается внутри клипа.
        """
        last = len(self.pieces) - 1
        for i, p in enumerate(self.pieces):
            if p.stream_ms <= stream_ms < p.stream_end or (i == last and stream_ms == p.stream_end):
                return p.clip_ms + (stream_ms - p.stream_ms)
        return None

    def to_json(self) -> dict[str, Any]:
        return {
            "pieces": [asdict(p) for p in self.pieces],
            "gaps": [asdict(g) for g in self.gaps],
            "time_approx": self.time_approx,
        }

    @classmethod
    def from_json(cls, data: dict[str, Any]) -> TimeMap:
        gaps = [Gap(int(g["clip_ms"]), int(g["stream_ms_from"]), int(g["stream_ms_to"]),
                    gap_reason(g["reason"])) for g in data.get("gaps", [])]
        return cls(
            pieces=[TimeMapPiece(int(p["clip_ms"]), int(p["stream_ms"]), int(p["duration_ms"]))
                    for p in data["pieces"]],
            gaps=gaps,
            time_approx=bool(data.get("time_approx", False)),
        )

    @classmethod
    def from_segments(cls, segments: Iterable[SegmentTiming], *,
                      time_approx: bool = False) -> TimeMap:
        """Карта по сегментам в порядке склейки.

        `clip_ms` сегмента — сумма длительностей предыдущих. Новый кусок начинается, если у
        сегмента есть `gap_before` или его время потока расходится с концом предыдущего
        больше чем на `CONTINUITY_TOLERANCE_MS` (причина такого пропуска — `lost`).
        """
        pieces: list[TimeMapPiece] = []
        gaps: list[Gap] = []
        clip = 0
        cur: TimeMapPiece | None = None
        for s in segments:
            if s.duration_ms <= 0:
                continue
            if cur is not None:
                drift = s.stream_ms - cur.stream_end
                reason = s.gap_before
                if reason is None and abs(drift) > CONTINUITY_TOLERANCE_MS:
                    reason = "lost"
                if reason is not None:
                    pieces.append(cur)
                    gaps.append(Gap(clip, cur.stream_end, s.stream_ms, gap_reason(reason)))
                    cur = None
            if cur is None:
                cur = TimeMapPiece(clip, s.stream_ms, s.duration_ms)
            else:
                cur = TimeMapPiece(cur.clip_ms, cur.stream_ms, cur.duration_ms + s.duration_ms)
            clip += s.duration_ms
        if cur is None:
            raise ValueError("нет сегментов для карты времени")
        pieces.append(cur)
        return cls(pieces, gaps, time_approx)


def parse_program_date_time(value: str) -> int:
    """`EXT-X-PROGRAM-DATE-TIME` → UTC мс. Время без пояса считается UTC."""
    dt = datetime.fromisoformat(value.strip())
    return datetime_to_ms(dt)


def datetime_to_ms(dt: datetime) -> int:
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    return round(dt.timestamp() * 1000)


def gap_reason(value: str) -> GapReason:
    for r in GAP_REASONS:
        if r == value:
            return r
    raise ValueError(f"неизвестная причина пропуска: {value}")
