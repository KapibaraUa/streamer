"""Чтение медиаплейлиста HLS: свой цикл на `httpx` и разбор библиотекой `m3u8`.

Читатель не знает про базу и файлы: каждый записываемый сегмент отдаётся в `on_segment`,
каждый пропуск — в `on_gap`. Причина пропуска ставится в `gap_before` следующего сегмента.
Поддерживаются MPEG-TS и fMP4 (`EXT-X-MAP`): у Twitch контейнер зависит от канала
(spikes/RESULTS.md, прототип 3).
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field

import httpx
import m3u8

from streamer.capture.ads import DateRange, is_ad_segment
from streamer.capture.errors import Blocked, PlaylistExpired, StreamEnded, cloudflare_block
from streamer.timebase import GapReason, datetime_to_ms, parse_program_date_time

log = logging.getLogger(__name__)

USER_AGENT = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
              "(KHTML, like Gecko) Chrome/131.0 Safari/537.36")
SEGMENT_RETRY_DELAYS = (0.5, 1.0)          # 3 попытки
PLAYLIST_RETRY_DELAYS = (1.0, 2.0, 4.0, 8.0)
HTTP_TIMEOUT_S = 10.0
DATERANGE_KEEP_MS = 30 * 60 * 1000


# --- разбор плейлиста --------------------------------------------------------------

@dataclass(frozen=True)
class PlaylistSegment:
    media_seq: int
    uri: str
    duration_ms: int
    title: str | None
    pdt_ms: int | None            # из тега `EXT-X-PROGRAM-DATE-TIME` этого сегмента
    discontinuity: bool
    init_uri: str | None


@dataclass
class MediaPlaylist:
    media_sequence: int
    target_duration_s: float
    endlist: bool
    segments: list[PlaylistSegment]
    dateranges: list[DateRange]


def _strip(v: object) -> str:
    s = str(v)
    return s[1:-1] if len(s) >= 2 and s[0] == s[-1] == '"' else s


def _daterange(d: m3u8.model.DateRange) -> DateRange:
    start = parse_program_date_time(d.start_date) if d.start_date else None
    end = parse_program_date_time(d.end_date) if d.end_date else None
    dur = d.duration if d.duration is not None else d.planned_duration
    attrs = {k.upper().replace("_", "-"): _strip(v) for k, v in (d.x_client_attrs or [])}
    return DateRange(id=_strip(d.id or ""), klass=_strip(d.class_) if d.class_ else None,
                     start_ms=start, end_ms=end,
                     duration_ms=round(float(dur) * 1000) if dur is not None else None,
                     attrs=attrs)


def parse_media_playlist(text: str, url: str) -> MediaPlaylist:
    pl = m3u8.loads(text, uri=url)
    base = pl.media_sequence or 0
    segments: list[PlaylistSegment] = []
    dateranges: list[DateRange] = []
    for i, s in enumerate(pl.segments):
        dateranges.extend(_daterange(d) for d in (s.dateranges or []))
        init = s.init_section.absolute_uri if s.init_section is not None else None
        segments.append(PlaylistSegment(
            media_seq=base + i,
            uri=s.absolute_uri,
            duration_ms=round(float(s.duration or 0) * 1000),
            title=s.title or None,
            pdt_ms=datetime_to_ms(s.program_date_time) if s.program_date_time else None,
            discontinuity=bool(s.discontinuity),
            init_uri=init,
        ))
    return MediaPlaylist(media_sequence=base, target_duration_s=float(pl.target_duration or 2),
                         endlist=bool(pl.is_endlist), segments=segments, dateranges=dateranges)


# --- читатель ---------------------------------------------------------------------

@dataclass
class SegmentMeta:
    media_seq: int
    stream_ms: int
    duration_ms: int
    discontinuity: bool
    gap_before: GapReason | None
    ext: str                       # "ts" или "m4s"
    init_data: bytes | None = None  # новый init-сегмент (fMP4), если сменился
    init_uri: str | None = None
    time_approx: bool = False


OnSegment = Callable[[bytes, SegmentMeta], Awaitable[None]]
OnGap = Callable[[GapReason], Awaitable[None]]
Sleep = Callable[[float], Awaitable[None]]


@dataclass
class _State:
    last_seq: int | None = None
    last_end_ms: int | None = None
    pending_gap: GapReason | None = None
    init_uri: str | None = None
    time_approx: bool | None = None
    dateranges: dict[str, DateRange] = field(default_factory=dict)
    segments_written: int = 0


class HlsReader:
    def __init__(self, playlist_url: str, platform: str, on_segment: OnSegment, on_gap: OnGap,
                 initial_gap: GapReason | None = None, *, fake_block: bool = False,
                 client: httpx.AsyncClient | None = None, sleep: Sleep = asyncio.sleep,
                 clock: Callable[[], float] = time.time) -> None:
        self.playlist_url = playlist_url
        self.platform = platform
        self.on_segment = on_segment
        self.on_gap = on_gap
        self.fake_block = fake_block
        self._client = client
        self._sleep = sleep
        self._clock = clock
        self.state = _State(pending_gap=initial_gap)

    @property
    def segments_written(self) -> int:
        return self.state.segments_written

    async def run(self) -> None:
        """Работает до исключения: `Blocked`, `PlaylistExpired` или `StreamEnded`."""
        if self._client is not None:
            await self._loop(self._client)
            return
        async with httpx.AsyncClient(timeout=HTTP_TIMEOUT_S, follow_redirects=True,
                                     headers={"User-Agent": USER_AGENT}) as client:
            await self._loop(client)

    async def _loop(self, client: httpx.AsyncClient) -> None:
        while True:
            pl = await self._fetch_playlist(client)
            await self._process(client, pl)
            if pl.endlist:
                raise StreamEnded()
            await self._sleep(max(0.5, pl.target_duration_s / 2))

    # --- плейлист ---

    async def _fetch_playlist(self, client: httpx.AsyncClient) -> MediaPlaylist:
        if self.fake_block:
            raise Blocked("Cloudflare: STREAMER_FAKE_BLOCK")
        for attempt in range(len(PLAYLIST_RETRY_DELAYS) + 1):
            try:
                r = await client.get(self.playlist_url)
            except httpx.HTTPError as e:
                problem = f"сеть: {type(e).__name__}"
            else:
                if r.status_code == 200:
                    return parse_media_playlist(r.text, str(r.url))
                reason = cloudflare_block(r.status_code, r.headers, r.text)
                if reason:
                    raise Blocked(reason)
                if r.status_code in (403, 404, 410):
                    raise PlaylistExpired(f"плейлист: HTTP {r.status_code}")
                problem = f"HTTP {r.status_code}"
            if attempt < len(PLAYLIST_RETRY_DELAYS):
                log.info("плейлист недоступен (%s), повтор через %.0f с", problem,
                         PLAYLIST_RETRY_DELAYS[attempt])
                await self._sleep(PLAYLIST_RETRY_DELAYS[attempt])
        raise PlaylistExpired(f"плейлист: {problem} после повторов")

    # --- сегменты ---

    async def _gap(self, reason: GapReason) -> None:
        if self.state.pending_gap is None:
            self.state.pending_gap = reason
        await self.on_gap(reason)

    async def _process(self, client: httpx.AsyncClient, pl: MediaPlaylist) -> None:
        st = self.state
        now_ms = round(self._clock() * 1000)
        for d in pl.dateranges:
            st.dateranges[d.id] = d
        if st.dateranges:
            horizon = now_ms - DATERANGE_KEEP_MS
            st.dateranges = {k: d for k, d in st.dateranges.items()
                             if d.start_ms is None or d.start_ms >= horizon}
        if st.time_approx is None:
            st.time_approx = not any(s.pdt_ms is not None for s in pl.segments)
            if st.time_approx:
                log.warning("в плейлисте нет EXT-X-PROGRAM-DATE-TIME: время приблизительное")

        if st.last_seq is not None:
            if pl.segments and pl.segments[-1].media_seq < st.last_seq - 10:
                raise PlaylistExpired("MEDIA-SEQUENCE начался заново")
            if pl.media_sequence > st.last_seq + 1:
                log.info("потеряны сегменты %d–%d", st.last_seq + 1, pl.media_sequence - 1)
                await self._gap("lost")
                st.last_end_ms = None  # время после пропуска — только по тегу

        new = [s for s in pl.segments if st.last_seq is None or s.media_seq > st.last_seq]
        approx_start = None
        if st.time_approx and st.last_end_ms is None:
            approx_start = now_ms - sum(s.duration_ms for s in pl.segments)
            approx_start += sum(s.duration_ms for s in pl.segments if s not in new)

        for seg in new:
            stream_ms = self._stream_ms(seg, approx_start)
            approx_start = None
            st.last_seq = seg.media_seq
            if is_ad_segment(self.platform, seg.title, stream_ms,
                             st.dateranges.values()):
                await self._gap("ad")
                st.last_end_ms = stream_ms + seg.duration_ms
                continue
            init_data = None
            if seg.init_uri is not None and seg.init_uri != st.init_uri:
                init_data = await self._download(client, seg.init_uri)
                if init_data is None:
                    await self._gap("lost")
                    st.last_end_ms = stream_ms + seg.duration_ms
                    continue
                st.init_uri = seg.init_uri
            data = await self._download(client, seg.uri)
            if data is None:
                if init_data is not None:
                    st.init_uri = None  # init не записан — скачать снова со следующим
                await self._gap("lost")
                st.last_end_ms = stream_ms + seg.duration_ms
                continue
            meta = SegmentMeta(
                media_seq=seg.media_seq, stream_ms=stream_ms, duration_ms=seg.duration_ms,
                discontinuity=seg.discontinuity, gap_before=st.pending_gap,
                ext="m4s" if seg.init_uri else "ts", init_data=init_data,
                init_uri=seg.init_uri, time_approx=bool(st.time_approx))
            await self.on_segment(data, meta)
            st.pending_gap = None
            st.segments_written += 1
            st.last_end_ms = stream_ms + seg.duration_ms

    def _stream_ms(self, seg: PlaylistSegment, approx_start: int | None) -> int:
        if seg.pdt_ms is not None:
            return seg.pdt_ms
        if self.state.last_end_ms is not None:
            return self.state.last_end_ms
        if approx_start is not None:
            return approx_start
        return round(self._clock() * 1000)

    async def _download(self, client: httpx.AsyncClient, uri: str) -> bytes | None:
        for attempt in range(len(SEGMENT_RETRY_DELAYS) + 1):
            try:
                r = await client.get(uri)
            except httpx.HTTPError as e:
                problem = type(e).__name__
            else:
                if r.status_code == 200:
                    return r.content
                reason = cloudflare_block(r.status_code, r.headers, r.text)
                if reason:
                    raise Blocked(reason)
                problem = f"HTTP {r.status_code}"
            if attempt < len(SEGMENT_RETRY_DELAYS):
                await self._sleep(SEGMENT_RETRY_DELAYS[attempt])
        log.warning("сегмент не скачался за 3 попытки (%s)", problem)
        return None
