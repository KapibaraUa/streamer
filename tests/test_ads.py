from __future__ import annotations

from pathlib import Path

from streamer.capture.ads import DateRange, is_ad_segment
from streamer.capture.hls_reader import parse_media_playlist

FIX = Path(__file__).parent / "fixtures" / "hls"


def _ads(name: str, platform: str) -> list[bool]:
    pl = parse_media_playlist((FIX / name).read_text(encoding="utf-8"), "https://x/pl.m3u8")
    return [is_ad_segment(platform, s.title, s.pdt_ms, pl.dateranges) for s in pl.segments]


def test_live_twitch_has_no_ads() -> None:
    assert not any(_ads("twitch_live.m3u8", "twitch"))
    assert not any(_ads("twitch_live_fmp4.m3u8", "twitch"))


def test_synthetic_ad_break() -> None:
    # Сегменты 3–5: DATERANGE+заголовок, только DATERANGE (4 с), только заголовок.
    assert _ads("twitch_ad_break.m3u8", "twitch") == [False, False, False, True, True, True,
                                                       False, False]


def test_kick_never_ad() -> None:
    assert not any(_ads("kick_live.m3u8", "kick"))
    assert not is_ad_segment("kick", "Amazon|1", 0, [])


def test_daterange_variants() -> None:
    by_id = DateRange("stitched-ad-1-2", None, 1000, duration_ms=500)
    by_attr = DateRange("x", "other", 1000, attrs={"X-TV-TWITCH-AD-ROLL-TYPE": "PREROLL"})
    not_ad = DateRange("source-1", "twitch-stream-source", 0)
    assert by_id.is_ad() and by_id.contains(1499) and not by_id.contains(1500)
    assert by_attr.is_ad() and by_attr.contains(10**12)  # без конца — до бесконечности
    assert not not_ad.is_ad()
    assert is_ad_segment("twitch", "live", 1200, [by_id])
    assert not is_ad_segment("twitch", "live", 1600, [by_id, not_ad])
    assert is_ad_segment("twitch", "Amazon|42", None, [])
    assert not is_ad_segment("twitch", None, None, [])  # без заголовка — не реклама
