from __future__ import annotations

from dataclasses import dataclass

import pytest

from streamer.timebase import Gap, TimeMap, TimeMapPiece, parse_program_date_time


@dataclass
class Seg:
    stream_ms: int
    duration_ms: int
    gap_before: str | None = None


T0 = 1_796_422_724_549  # 2026-12-04T22:18:44.549Z


def test_parse_program_date_time() -> None:
    assert parse_program_date_time("2026-12-04T22:18:44.549Z") == T0
    assert parse_program_date_time("2026-12-04T22:18:44.549+00:00") == T0
    assert parse_program_date_time("2026-12-05T01:18:44.549+03:00") == T0
    assert parse_program_date_time("2026-12-04T22:18:44.549") == T0  # без пояса — UTC


def test_continuous_segments_make_one_piece() -> None:
    tm = TimeMap.from_segments([Seg(T0, 2000), Seg(T0 + 2000, 2000), Seg(T0 + 4010, 2000)])
    assert tm.pieces == [TimeMapPiece(0, T0, 6000)]
    assert tm.gaps == []
    assert tm.duration_ms == 6000
    assert tm.clip_to_stream(0) == T0
    assert tm.clip_to_stream(5000) == T0 + 5000
    assert tm.stream_to_clip(T0 + 1234) == 1234
    assert tm.stream_to_clip(T0 + 6000) == 6000  # конец клипа — внутри
    assert tm.stream_to_clip(T0 - 1) is None
    assert tm.stream_to_clip(T0 + 6001) is None


def test_forward_gap_ad() -> None:
    # 2 сегмента, реклама 30 с, ещё 2 сегмента.
    segs = [Seg(T0, 2000), Seg(T0 + 2000, 2000),
            Seg(T0 + 34_000, 2000, "ad"), Seg(T0 + 36_000, 2000)]
    tm = TimeMap.from_segments(segs)
    assert tm.pieces == [TimeMapPiece(0, T0, 4000), TimeMapPiece(4000, T0 + 34_000, 4000)]
    assert tm.gaps == [Gap(4000, T0 + 4000, T0 + 34_000, "ad")]
    assert tm.clip_to_stream(3999) == T0 + 3999
    assert tm.clip_to_stream(4000) == T0 + 34_000
    assert tm.clip_to_stream(5000) == T0 + 35_000
    assert tm.stream_to_clip(T0 + 10_000) is None  # внутри пропуска
    assert tm.stream_to_clip(T0 + 35_000) == 5000


def test_backward_jump_is_a_gap() -> None:
    # Новая ссылка отдала участок, который уже был (скачок назад на 3 с).
    segs = [Seg(T0, 2000), Seg(T0 + 2000, 2000), Seg(T0 + 1000, 2000, "reconnect")]
    tm = TimeMap.from_segments(segs)
    assert tm.pieces == [TimeMapPiece(0, T0, 4000), TimeMapPiece(4000, T0 + 1000, 2000)]
    assert tm.gaps == [Gap(4000, T0 + 4000, T0 + 1000, "reconnect")]
    assert tm.clip_to_stream(4500) == T0 + 1500
    # Перекрытие: берётся первый кусок.
    assert tm.stream_to_clip(T0 + 1500) == 1500


def test_unflagged_drift_is_lost() -> None:
    tm = TimeMap.from_segments([Seg(T0, 2000), Seg(T0 + 2051, 2000)])
    assert [g.reason for g in tm.gaps] == ["lost"]
    tm = TimeMap.from_segments([Seg(T0, 2000), Seg(T0 + 2050, 2000)])
    assert tm.gaps == []


def test_clip_to_stream_outside_extrapolates() -> None:
    tm = TimeMap([TimeMapPiece(0, T0, 1000), TimeMapPiece(1000, T0 + 5000, 1000)])
    assert tm.clip_to_stream(-100) == T0 - 100
    assert tm.clip_to_stream(2500) == T0 + 6500


def test_json_roundtrip() -> None:
    segs = [Seg(T0, 2000), Seg(T0 + 9000, 2000, "lost")]
    tm = TimeMap.from_segments(segs, time_approx=True)
    again = TimeMap.from_json(tm.to_json())
    assert again == tm
    assert again.time_approx is True


def test_invalid_maps() -> None:
    with pytest.raises(ValueError):
        TimeMap([])
    with pytest.raises(ValueError):
        TimeMap([TimeMapPiece(0, T0, 1000), TimeMapPiece(1500, T0, 1000)])
    with pytest.raises(ValueError):
        TimeMap.from_segments([])
    with pytest.raises(ValueError):
        TimeMap.from_json({"pieces": [{"clip_ms": 0, "stream_ms": 0, "duration_ms": 1}],
                           "gaps": [{"clip_ms": 0, "stream_ms_from": 0, "stream_ms_to": 1,
                                     "reason": "weird"}]})
