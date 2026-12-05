from __future__ import annotations

from dataclasses import dataclass, field

import httpx
import pytest
import respx

from streamer.capture.errors import Blocked, PlaylistExpired, StreamEnded
from streamer.capture.hls_reader import HlsReader, SegmentMeta

PL = "https://video.example/live/pl.m3u8"
BASE = "https://video.example/live/"
T0 = "2026-12-04T22:18:44.000Z"
T0_MS = 1_796_422_724_000


def playlist(first_seq: int, n: int, *, tags: bool = True, endlist: bool = False,
             init: str | None = None, discontinuity_at: int | None = None,
             title: str = "live", untagged: set[int] | None = None,
             extra: dict[int, str] | None = None) -> str:
    lines = ["#EXTM3U", "#EXT-X-VERSION:6", "#EXT-X-TARGETDURATION:2",
             f"#EXT-X-MEDIA-SEQUENCE:{first_seq}"]
    if init:
        lines.append(f'#EXT-X-MAP:URI="{init}"')
    for seq in range(first_seq, first_seq + n):
        if extra and seq in extra:
            lines.append(extra[seq])
        if discontinuity_at == seq:
            lines.append("#EXT-X-DISCONTINUITY")
        if tags and seq not in (untagged or set()):
            ms = T0_MS + (seq - 100) * 2000
            sec, msec = divmod(ms, 1000)
            import datetime as dt
            stamp = dt.datetime.fromtimestamp(sec, dt.UTC).strftime("%Y-%m-%dT%H:%M:%S")
            lines.append(f"#EXT-X-PROGRAM-DATE-TIME:{stamp}.{msec:03d}Z")
        lines.append(f"#EXTINF:2.000,{title}")
        lines.append(f"seg_{seq}.ts")
        lines.append(f"#EXT-X-TWITCH-PREFETCH:{BASE}prefetch_{seq}.ts")
    if endlist:
        lines.append("#EXT-X-ENDLIST")
    return "\n".join(lines) + "\n"


@dataclass
class Sink:
    segments: list[tuple[bytes, SegmentMeta]] = field(default_factory=list)
    gaps: list[str] = field(default_factory=list)
    sleeps: list[float] = field(default_factory=list)

    async def on_segment(self, data: bytes, meta: SegmentMeta) -> None:
        self.segments.append((data, meta))

    async def on_gap(self, reason: str) -> None:
        self.gaps.append(reason)

    async def sleep(self, s: float) -> None:
        self.sleeps.append(s)

    @property
    def seqs(self) -> list[int]:
        return [m.media_seq for _, m in self.segments]


def reader(sink: Sink, platform: str = "twitch", **kw: object) -> HlsReader:
    return HlsReader(PL, platform, sink.on_segment, sink.on_gap, sleep=sink.sleep,
                     clock=lambda: T0_MS / 1000 + 100, **kw)  # type: ignore[arg-type]


def serve_segments(mock: respx.MockRouter) -> None:
    mock.get(url__regex=r".*/seg_\d+\.ts").mock(
        side_effect=lambda req: httpx.Response(200, content=req.url.path.encode()))
    mock.get(url__regex=r".*/prefetch_\d+\.ts").mock(return_value=httpx.Response(500))


@respx.mock
async def test_new_segments_then_endlist() -> None:
    serve_segments(respx.mock)
    respx.get(PL).mock(side_effect=[
        httpx.Response(200, text=playlist(100, 3)),
        httpx.Response(200, text=playlist(101, 4)),
        httpx.Response(200, text=playlist(103, 3, endlist=True)),
    ])
    sink = Sink()
    with pytest.raises(StreamEnded):
        await reader(sink).run()
    assert sink.seqs == [100, 101, 102, 103, 104, 105]
    assert sink.gaps == []
    assert sink.sleeps == [1.0, 1.0]  # TARGETDURATION / 2
    first = sink.segments[0][1]
    assert first.stream_ms == T0_MS and first.duration_ms == 2000 and first.ext == "ts"
    assert [m.stream_ms - T0_MS for _, m in sink.segments] == [0, 2000, 4000, 6000, 8000, 10000]
    assert sink.segments[0][0] == b"/live/seg_100.ts"
    assert not any(b"prefetch" in d for d, _ in sink.segments)


@respx.mock
async def test_media_sequence_jump_is_lost_gap() -> None:
    serve_segments(respx.mock)
    respx.get(PL).mock(side_effect=[
        httpx.Response(200, text=playlist(100, 2)),
        httpx.Response(200, text=playlist(110, 2, endlist=True)),
    ])
    sink = Sink()
    with pytest.raises(StreamEnded):
        await reader(sink).run()
    assert sink.seqs == [100, 101, 110, 111]
    assert sink.gaps == ["lost"]
    assert [m.gap_before for _, m in sink.segments] == [None, None, "lost", None]


@pytest.mark.parametrize("status", [403, 404, 410])
@respx.mock
async def test_expired_playlist(status: int) -> None:
    respx.get(PL).mock(return_value=httpx.Response(status, text="gone"))
    with pytest.raises(PlaylistExpired):
        await reader(Sink()).run()


@respx.mock
async def test_cloudflare_on_playlist_and_segment() -> None:
    respx.get(PL).mock(return_value=httpx.Response(403, headers={"cf-mitigated": "challenge"}))
    with pytest.raises(Blocked) as e:
        await reader(Sink(), "kick").run()
    assert "cf-mitigated" in e.value.reason

    respx.get(PL).mock(return_value=httpx.Response(200, text=playlist(100, 1)))
    respx.get(f"{BASE}seg_100.ts").mock(
        return_value=httpx.Response(403, text="<title>Just a moment...</title>"))
    with pytest.raises(Blocked):
        await reader(Sink(), "kick").run()


async def test_fake_block() -> None:
    with pytest.raises(Blocked):
        await reader(Sink(), "kick", fake_block=True).run()


@respx.mock
async def test_playlist_retries_then_expired() -> None:
    respx.get(PL).mock(side_effect=[httpx.Response(503), httpx.ConnectTimeout("t"),
                                    httpx.Response(502), httpx.Response(500),
                                    httpx.Response(500)])
    sink = Sink()
    with pytest.raises(PlaylistExpired):
        await reader(sink).run()
    assert sink.sleeps == [1.0, 2.0, 4.0, 8.0]


@respx.mock
async def test_playlist_retry_recovers() -> None:
    serve_segments(respx.mock)
    respx.get(PL).mock(side_effect=[httpx.Response(503),
                                    httpx.Response(200, text=playlist(100, 1, endlist=True))])
    sink = Sink()
    with pytest.raises(StreamEnded):
        await reader(sink).run()
    assert sink.seqs == [100]


@respx.mock
async def test_fmp4_init_downloaded_once() -> None:
    serve_segments(respx.mock)
    init = respx.get(f"{BASE}init_0.mp4").mock(return_value=httpx.Response(200, content=b"INIT"))
    respx.get(PL).mock(side_effect=[
        httpx.Response(200, text=playlist(100, 2, init="init_0.mp4")),
        httpx.Response(200, text=playlist(101, 3, init="init_0.mp4", endlist=True)),
    ])
    sink = Sink()
    with pytest.raises(StreamEnded):
        await reader(sink).run()
    assert init.call_count == 1
    metas = [m for _, m in sink.segments]
    assert [m.ext for m in metas] == ["m4s"] * 4
    assert metas[0].init_data == b"INIT" and metas[0].init_uri == f"{BASE}init_0.mp4"
    assert all(m.init_data is None for m in metas[1:])


@respx.mock
async def test_untagged_segment_continues_previous_time() -> None:
    serve_segments(respx.mock)
    respx.get(PL).mock(return_value=httpx.Response(
        200, text=playlist(100, 3, untagged={101, 102}, endlist=True)))
    sink = Sink()
    with pytest.raises(StreamEnded):
        await reader(sink).run()
    assert [m.stream_ms - T0_MS for _, m in sink.segments] == [0, 2000, 4000]
    assert not any(m.time_approx for _, m in sink.segments)


@respx.mock
async def test_no_tags_means_time_approx() -> None:
    serve_segments(respx.mock)
    respx.get(PL).mock(return_value=httpx.Response(
        200, text=playlist(100, 3, tags=False, endlist=True)))
    sink = Sink()
    with pytest.raises(StreamEnded):
        await reader(sink).run()
    metas = [m for _, m in sink.segments]
    assert all(m.time_approx for m in metas)
    now = T0_MS + 100_000
    assert [m.stream_ms for m in metas] == [now - 6000, now - 4000, now - 2000]


@respx.mock
async def test_discontinuity_flag() -> None:
    serve_segments(respx.mock)
    respx.get(PL).mock(return_value=httpx.Response(
        200, text=playlist(100, 3, discontinuity_at=101, endlist=True)))
    sink = Sink()
    with pytest.raises(StreamEnded):
        await reader(sink).run()
    assert [m.discontinuity for _, m in sink.segments] == [False, True, False]


@respx.mock
async def test_initial_gap() -> None:
    serve_segments(respx.mock)
    respx.get(PL).mock(return_value=httpx.Response(200, text=playlist(100, 2, endlist=True)))
    sink = Sink()
    with pytest.raises(StreamEnded):
        await reader(sink, initial_gap="reconnect").run()
    assert [m.gap_before for _, m in sink.segments] == ["reconnect", None]


@respx.mock
async def test_ads_are_skipped() -> None:
    serve_segments(respx.mock)
    ad = ('#EXT-X-DATERANGE:ID="stitched-ad-1",CLASS="twitch-stitched-ad",'
          'START-DATE="2026-12-04T22:18:46.000Z",DURATION=4.0')
    respx.get(PL).mock(return_value=httpx.Response(
        200, text=playlist(100, 5, extra={101: ad}, endlist=True)))
    sink = Sink()
    with pytest.raises(StreamEnded):
        await reader(sink).run()
    assert sink.seqs == [100, 103, 104]
    assert sink.gaps == ["ad", "ad"]
    assert [m.gap_before for _, m in sink.segments] == [None, "ad", None]

    sink = Sink()
    with pytest.raises(StreamEnded):
        await reader(sink, "kick").run()  # у Kick тот же плейлист — без фильтра
    assert sink.seqs == [100, 101, 102, 103, 104]


@respx.mock
async def test_segment_failing_three_times_is_lost() -> None:
    respx.get(f"{BASE}seg_101.ts").mock(return_value=httpx.Response(404))
    serve_segments(respx.mock)
    respx.get(PL).mock(return_value=httpx.Response(200, text=playlist(100, 3, endlist=True)))
    sink = Sink()
    with pytest.raises(StreamEnded):
        await reader(sink).run()
    assert sink.seqs == [100, 102]
    assert sink.gaps == ["lost"]
    assert sink.sleeps == [0.5, 1.0]
    assert sink.segments[1][1].gap_before == "lost"
