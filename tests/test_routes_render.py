"""API библиотеки, снимка, задач и кодировщиков (этап 3)."""

from __future__ import annotations

import asyncio
from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from streamer.assets import builtin
from streamer.assets.library import AssetLibrary
from streamer.db import Database
from streamer.render.jobs import JobQueue
from streamer.render.service import RenderService
from streamer.web.app import AppContext, create_app
from tests.test_routes import add_twitch, fake, feed
from tests.test_routes import ctx as ctx  # фикстура
from tests.test_security import BASE, ORIGIN, login

ARIAL = Path(r"C:\Windows\Fonts\arialbd.ttf")


@pytest.fixture
def rctx(ctx: AppContext, db: Database, tmp_path: Path) -> AppContext:
    ctx.jobs = JobQueue(db, ctx.bus)
    ctx.library = AssetLibrary(db, root=tmp_path / "assets", clips_root=ctx.clips_root,
                               submit=ctx.jobs.submit)
    ctx.render = RenderService(db, ctx.bus, ctx.jobs, ctx.library, lambda: ctx.settings,
                               clips_root=ctx.clips_root)
    asyncio.run(builtin.ensure(db, ctx.library))
    assert ctx.extractor is not None
    ctx.extractor._template = lambda: builtin.default_template(db)
    return ctx


@pytest.fixture
def client(rctx: AppContext) -> Iterator[TestClient]:
    with TestClient(create_app(rctx), base_url=BASE, headers=ORIGIN) as c:
        login(c, rctx)
        yield c


def test_templates_crud(client: TestClient) -> None:
    items = client.get("/api/templates").json()
    assert [(t["id"], t["origin"], t["is_default"]) for t in items] == [("builtin", "builtin",
                                                                         True)]
    body = items[0]["body"]
    body["layout"]["preset"] = "split_bottom_top"
    r = client.post("/api/templates", json={"name": "Сплит", "body": body})
    assert r.status_code == 200, r.text
    tid = r.json()["id"]
    r = client.put(f"/api/templates/{tid}", json={"make_default": True, "name": "Сплит 2"})
    assert r.json()["is_default"] and r.json()["name"] == "Сплит 2"
    assert client.put("/api/templates/builtin", json={"name": "x"}).status_code == 422
    assert client.delete("/api/templates/builtin").status_code == 422

    bad = {**body, "layout": {"preset": "diagonal"}}
    assert client.post("/api/templates", json={"name": "x", "body": bad}).status_code == 422
    missing = {**body, "music": {"asset": "sha256:" + "e" * 64}}
    r = client.post("/api/templates", json={"name": "x", "body": missing})
    assert (r.status_code, r.json()["error"]) == (422, "missing_asset")

    assert client.delete(f"/api/templates/{tid}").status_code == 200
    assert client.get("/api/templates").json()[0]["is_default"]  # откат к встроенному


@pytest.mark.skipif(not ARIAL.exists(), reason="нет Arial")
def test_assets_upload_thumb_delete(client: TestClient) -> None:
    data = ARIAL.read_bytes()
    r = client.post("/api/assets", files={"file": ("arialbd.ttf", data, "font/ttf")})
    assert r.status_code == 200, r.text
    asset = r.json()["asset"]
    assert r.json()["created"] and asset["kind"] == "font" and asset["font_family"] == "Arial"
    assert asset["ref"] == "sha256:" + asset["sha256"]
    again = client.post("/api/assets", files={"file": ("copy.ttf", data, "font/ttf")})
    assert again.json()["created"] is False
    thumb = client.get(f"/api/assets/{asset['sha256']}/thumb")
    assert thumb.headers["content-type"].startswith("image/svg")
    assert [a["sha256"] for a in client.get("/api/assets?kind=font").json()] == [asset["sha256"]]
    r = client.post("/api/assets", files={"file": ("x.exe", b"MZ", "application/octet-stream")})
    assert (r.status_code, r.json()["error"]) == (422, "unsupported")
    assert client.get("/api/assets/..%2F..%2Fx/thumb").status_code == 404
    assert client.delete(f"/api/assets/{asset['sha256']}").status_code == 200
    assert client.get("/api/assets").json() == []


@pytest.mark.ffmpeg
def test_snapshot_and_jobs(client: TestClient, rctx: AppContext,
                           hls_media: dict[str, Path]) -> None:
    ch = add_twitch(client)
    feed(rctx, ch["id"], hls_media["ts"])
    fake(rctx).states[ch["id"]] = "live"
    clip_id = client.post(f"/api/channels/{ch['id']}/grab", json={"seconds": 10}).json()[
        "clip_id"]
    project = client.get(f"/api/clips/{clip_id}/project").json()["project"]
    assert project["subtitles"]["style"]["uppercase"] is True  # встроенный шаблон
    project["subtitles"]["cues"] = [{"start_ms": 0, "end_ms": 5000, "text": "кадр"}]

    r = client.post(f"/api/clips/{clip_id}/snapshot", json={"t_ms": 1000, "project": project})
    assert r.status_code == 200, r.text
    assert r.headers["content-type"] == "image/jpeg" and r.content[:2] == b"\xff\xd8"
    other = {**project, "source": {**project["source"], "clip_id": "x"}}
    assert client.post(f"/api/clips/{clip_id}/snapshot",
                       json={"t_ms": 0, "project": other}).status_code == 422

    # Очередь не запущена: задача остаётся в очереди, её можно отменить.
    job_id = client.post(f"/api/clips/{clip_id}/preview").json()["job_id"]
    job = client.get(f"/api/jobs/{job_id}").json()
    assert (job["kind"], job["status"], job["clip_id"]) == ("preview", "queued", clip_id)
    assert [j["id"] for j in client.get(f"/api/jobs?clip_id={clip_id}&active=true").json()] == [
        job_id]
    assert client.delete(f"/api/jobs/{job_id}").json() == {"ok": True}
    assert client.get(f"/api/jobs/{job_id}").json()["status"] == "cancelled"
    assert client.get("/api/jobs/nope").status_code == 404
    assert client.get(f"/api/clips/{clip_id}/exports").json() == []
    assert client.post("/api/exports/999/reveal").status_code == 404


def test_encoders_without_probe(client: TestClient) -> None:
    r = client.get("/api/settings/encoders").json()
    assert r["active"] == "libx264" and r["results"] == []
