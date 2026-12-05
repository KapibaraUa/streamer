"""API каналов и клипов (этап 2)."""

from __future__ import annotations

import asyncio
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import httpx
import pytest
import respx
from fastapi.testclient import TestClient

from streamer.capture.buffer import Buffer
from streamer.capture.hls_reader import SegmentMeta, parse_media_playlist
from streamer.clips.extractor import Extractor
from streamer.db import Database, repo
from streamer.web.app import AppContext, create_app
from tests.test_security import BASE, ORIGIN, Clock, login, make_ctx

T0 = 1_796_422_724_000


class FakeCapture:
    """То, что маршрутам нужно от `CaptureManager`."""

    def __init__(self, buffer: Buffer) -> None:
        self.buffer = buffer
        self.states: dict[int, str] = {}
        self.calls: list[tuple[str, int]] = []

    def status(self, channel_id: int) -> dict[str, Any] | None:
        state = self.states.get(channel_id, "offline")
        return {"channel_id": channel_id, "state": state, "reason": None, "since": 0,
                "session_id": None, "quality": None, "retry_at": None}

    async def add(self, channel_id: int) -> None:
        self.calls.append(("add", channel_id))

    async def refresh(self, channel_id: int) -> None:
        self.calls.append(("refresh", channel_id))

    async def remove(self, channel_id: int) -> None:
        self.calls.append(("remove", channel_id))


@pytest.fixture
def ctx(db: Database, tmp_path: Path) -> AppContext:
    c = make_ctx(db, tmp_path, Clock())
    buffer = Buffer(db, tmp_path / "buffer")
    c.capture = FakeCapture(buffer)  # type: ignore[assignment]
    c.clips_root = tmp_path / "clips"
    c.extractor = Extractor(db, buffer, c.bus, lambda: c.settings, clips_root=c.clips_root,
                            data_root=tmp_path)
    return c


@pytest.fixture
def client(ctx: AppContext) -> Iterator[TestClient]:
    with TestClient(create_app(ctx), base_url=BASE, headers=ORIGIN) as c:
        login(c, ctx)
        yield c


def fake(ctx: AppContext) -> FakeCapture:
    assert isinstance(ctx.capture, FakeCapture)
    return ctx.capture


def feed(ctx: AppContext, channel_id: int, playlist: Path) -> None:
    pl = parse_media_playlist(playlist.read_text(encoding="utf-8"), playlist.as_uri())
    buffer = fake(ctx).buffer

    async def run() -> None:
        sid = await buffer.open_session(channel_id)
        t = T0
        for i, s in enumerate(pl.segments):
            data = (playlist.parent / s.uri.rsplit("/", 1)[-1]).read_bytes()
            await buffer.write_segment(channel_id, sid, data,
                                       SegmentMeta(i, t, s.duration_ms, False, None, "ts"))
            t += s.duration_ms

    asyncio.run(run())


def add_twitch(client: TestClient, slug: str = "zackrawrr") -> dict[str, Any]:
    r = client.post("/api/channels", json={"url": f"https://www.twitch.tv/{slug}"})
    assert r.status_code == 200, r.text
    return r.json()  # type: ignore[no-any-return]


# --- каналы ---

def test_add_list_patch_delete(client: TestClient, ctx: AppContext) -> None:
    ch = add_twitch(client)
    assert (ch["platform"], ch["slug"], ch["url"]) == ("twitch", "zackrawrr",
                                                       "https://twitch.tv/zackrawrr")
    assert ch["status"]["state"] == "offline" and ch["buffered_ms"] == 0
    assert fake(ctx).calls == [("add", ch["id"])]

    r = client.post("/api/channels", json={"url": "twitch.tv/ZACKRAWRR"})
    assert (r.status_code, r.json()["error"]) == (409, "exists")
    r = client.post("/api/channels", json={"url": "https://youtube.com/@x"})
    assert (r.status_code, r.json()["error"]) == (422, "bad_url")

    r = client.patch(f"/api/channels/{ch['id']}", json={"quality_prefs": ["720p60", "best"],
                                                         "enabled": False})
    assert r.status_code == 200
    assert r.json()["quality_prefs"] == ["720p60", "best"] and r.json()["enabled"] is False
    assert ("refresh", ch["id"]) in fake(ctx).calls
    r = client.patch(f"/api/channels/{ch['id']}", json={"slug": "other"})
    assert r.status_code == 422

    assert [c["id"] for c in client.get("/api/channels").json()] == [ch["id"]]
    assert client.delete(f"/api/channels/{ch['id']}").status_code == 200
    assert client.get("/api/channels").json() == []
    assert client.delete(f"/api/channels/{ch['id']}").status_code == 404


@respx.mock(assert_all_mocked=False)  # TestClient ходит в приложение мимо respx
def test_add_kick_saves_chatroom(client: TestClient, respx_mock: respx.MockRouter) -> None:
    respx_mock.get("https://kick.com/api/v2/channels/trainwreckstv").mock(
        return_value=httpx.Response(200, json={"id": 715, "chatroom": {"id": 715},
                                               "livestream": None,
                                               "user": {"username": "Trainwreckstv"}}))
    r = client.post("/api/channels", json={"url": "kick.com/trainwreckstv"})
    assert r.status_code == 200, r.text
    assert r.json()["kick_chatroom_id"] == 715
    assert r.json()["display_name"] == "Trainwreckstv"


# --- захват ---

def test_grab_errors(client: TestClient, ctx: AppContext) -> None:
    ch = add_twitch(client)
    url = f"/api/channels/{ch['id']}/grab"
    assert client.post(url, json={"seconds": 5}).json()["error"] == "validation"
    assert client.post(url, json={"seconds": 10_000}).status_code == 422
    r = client.post(url, json={"seconds": 30})
    assert (r.status_code, r.json()["error"]) == (409, "channel_offline")
    fake(ctx).states[ch["id"]] = "live"
    r = client.post(url, json={"seconds": 30})
    assert (r.status_code, r.json()["error"]) == (409, "buffer_short")


@pytest.mark.ffmpeg
def test_grab_and_edit_clip(client: TestClient, ctx: AppContext,
                            hls_media: dict[str, Path]) -> None:
    ch = add_twitch(client)
    feed(ctx, ch["id"], hls_media["ts"])
    fake(ctx).states[ch["id"]] = "live"
    assert abs(client.get("/api/channels").json()[0]["buffered_ms"] - 12_000) <= 100

    # В буфере 12 с, просим 30 — берётся всё, что есть.
    r = client.post(f"/api/channels/{ch['id']}/grab", json={"seconds": 30})
    assert r.status_code == 200, r.text
    clip_id = r.json()["clip_id"]

    clip = client.get(f"/api/clips/{clip_id}").json()
    assert (clip["status"], clip["kind"], clip["codec"]) == ("opened", "manual", "h264")
    assert clip["reasons"] == ["manual"]
    assert [c["id"] for c in client.get("/api/clips?status=opened,exported").json()] == [clip_id]
    assert client.get("/api/clips?status=candidate").json() == []

    # Медиа с HTTP Range.
    r = client.get(f"/api/clips/{clip_id}/media/source.mp4", headers={"range": "bytes=0-99"})
    assert r.status_code == 206 and len(r.content) == 100
    assert client.get(f"/api/clips/{clip_id}/media/proxy.mp4").status_code == 404
    assert client.get(f"/api/clips/{clip_id}/media/..%2Fx").status_code == 404
    assert client.get(f"/api/clips/{clip_id}/waveform").json()["step_ms"] == 20
    assert len(client.get(f"/api/clips/{clip_id}/timemap").json()["pieces"]) == 1

    # Проект: ревизии, устаревшая ревизия, правка реплик.
    got = client.get(f"/api/clips/{clip_id}/project").json()
    assert got["revision"] == 0
    project = got["project"]
    project["source"]["in_ms"] = 2000
    r = client.put(f"/api/clips/{clip_id}/project", json={"revision": 0, "project": project})
    assert r.status_code == 200 and r.json()["revision"] == 1
    r = client.put(f"/api/clips/{clip_id}/project", json={"revision": 0, "project": project})
    assert (r.status_code, r.json()["error"]) == (409, "stale")
    assert client.get(f"/api/clips/{clip_id}").json()["subs_edited"] is False
    project["subtitles"]["cues"] = [{"start_ms": 2000, "end_ms": 3000, "text": "привет"}]
    r = client.put(f"/api/clips/{clip_id}/project", json={"revision": 1, "project": project})
    assert r.status_code == 200
    assert client.get(f"/api/clips/{clip_id}").json()["subs_edited"] is True
    assert client.get(f"/api/clips/{clip_id}/project").json()["project"]["source"]["in_ms"] == 2000

    bad = {**project, "source": {**project["source"], "out_ms": 999_999}}
    r = client.put(f"/api/clips/{clip_id}/project", json={"revision": 2, "project": bad})
    assert r.status_code == 422
    bad = {**project, "source": {**project["source"],
                                 "crop": {"x": 0, "y": 0, "w": 640, "h": 180}}}
    assert client.put(f"/api/clips/{clip_id}/project",
                      json={"revision": 2, "project": bad}).status_code == 422
    bad = {**project, "edl_version": 2}
    assert client.put(f"/api/clips/{clip_id}/project",
                      json={"revision": 2, "project": bad}).status_code == 422

    # Статус и удаление.
    r = client.patch(f"/api/clips/{clip_id}", json={"status": "discarded"})
    assert r.json()["status"] == "discarded"
    assert client.patch(f"/api/clips/{clip_id}", json={"status": "exported"}).status_code == 422
    assert client.delete(f"/api/clips/{clip_id}").status_code == 200
    assert not (ctx.clips_root / clip_id).exists()
    assert client.get(f"/api/clips/{clip_id}").status_code == 404


def test_clip_routes_need_session(ctx: AppContext) -> None:
    with TestClient(create_app(ctx), base_url=BASE) as c:
        assert c.get("/api/clips").status_code == 401
        assert c.get("/api/channels").status_code == 401


def test_grab_disk_limit(client: TestClient, ctx: AppContext, db: Database) -> None:
    ch = add_twitch(client)
    fake(ctx).states[ch["id"]] = "live"
    asyncio.run(_seg(ctx, ch["id"]))
    ctx.settings = ctx.settings.model_copy(update={"disk_limit_gb": 2.0})
    db.call_sync(repo.clips_insert, clip_id="big", channel_id=None, channel_name="x",
                 kind="manual", status="opened", window_start_ms=0, window_end_ms=1, reasons=[],
                 codec=None, width=None, height=None, sample_rate=None, bytes_=5 * 1024**3,
                 expires_at=None)
    r = client.post(f"/api/channels/{ch['id']}/grab", json={"seconds": 10})
    assert (r.status_code, r.json()["error"]) == (507, "disk_limit")


async def _seg(ctx: AppContext, channel_id: int) -> None:
    buffer = fake(ctx).buffer
    sid = await buffer.open_session(channel_id)
    for i in range(10):
        await buffer.write_segment(channel_id, sid, b"x",
                                   SegmentMeta(i, T0 + i * 2000, 2000, False, None, "ts"))
