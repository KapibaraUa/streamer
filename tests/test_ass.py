from __future__ import annotations

from pathlib import Path

import pytest

from streamer.edl.ass import ass_color, ass_time, build_ass, escape_text, missing_glyphs, wrap
from streamer.edl.schema import Cue, SubtitleStyle


def dialogues(text: str) -> list[str]:
    return [line for line in text.splitlines() if line.startswith("Dialogue:")]


def test_basics() -> None:
    assert ass_time(3_723_456) == "1:02:03.46"
    assert ass_color("#FF8800") == "&H000088FF"


def test_escape_blocks_tags() -> None:
    assert escape_text("{\\b1}жирно") == "\\{\\\u2060b1\\}жирно"
    assert "\\N" not in escape_text("a\\Nb")


def test_wrap() -> None:
    assert wrap("один два три четыре", 9) == ["один два", "три", "четыре"]
    assert wrap("оченьдлинноеслово", 5) == ["оченьдлинноеслово"]


def test_times_speed_and_clipping() -> None:
    cues = [Cue(start_ms=500, end_ms=1500, text="до in"),
            Cue(start_ms=3000, end_ms=4000, text="внутри"),
            Cue(start_ms=9500, end_ms=12_000, text="после out"),
            Cue(start_ms=11_000, end_ms=12_000, text="вне")]
    out = build_ass(SubtitleStyle(uppercase=True), cues, speed=1.0, in_ms=1000, out_ms=10_000,
                    font_family="Montserrat ExtraBold")
    d = dialogues(out)
    assert len(d) == 3
    assert d[0].startswith("Dialogue: 0,0:00:00.00,0:00:00.50,") and d[0].endswith("ДО IN")
    assert "0:00:02.00,0:00:03.00" in d[1]
    assert "0:00:08.50,0:00:09.00" in d[2]
    assert "PlayResX: 1080" in out and "Montserrat ExtraBold,72," in out

    fast = dialogues(build_ass(SubtitleStyle(), cues[1:2], speed=1.03, in_ms=1000,
                               out_ms=10_000, font_family=None))
    assert "0:00:01.94,0:00:02.91" in fast[0]  # (3000−1000)/1.03 = 1941.7 мс


@pytest.mark.skipif(not Path(r"C:\Windows\Fonts\arialbd.ttf").exists(), reason="нет Arial")
def test_missing_glyphs() -> None:
    assert missing_glyphs(Path(r"C:\Windows\Fonts\arialbd.ttf"), ["Привет 🙂"]) == ["🙂"]
