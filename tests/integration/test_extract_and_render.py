"""Сквозной путь этапа 3: буфер → клип → проект с шаблоном и ассетами → снимок, превью,
прокси, экспорт; критерий G3 (снимок совпадает с кадром экспорта)."""

from __future__ import annotations

import asyncio
import json
import subprocess
from pathlib import Path
from typing import Any

import numpy as np
import pytest

from streamer.assets import builtin
from streamer.assets.library import AssetLibrary, to_ref
from streamer.config import Settings
from streamer.db import Database, repo
from streamer.edl.schema import Project, default_project
from streamer.events import EventBus
from streamer.render import ffmpeg
from streamer.render.jobs import JobQueue
from streamer.render.service import RenderService, SnapshotCancelled
from tests.test_extractor import Env

pytestmark = pytest.mark.ffmpeg

W, H = 540, 960
SUB_ROWS = slice(470, 660)


def make(out: Path, *args: str) -> Path:
    subprocess.run([ffmpeg.ffmpeg_bin(), "-hide_banner", "-loglevel", "error", "-y", *args,
                    str(out)], check=True)
    return out


def frame_rgb(path: Path, seek_s: float | None = None) -> np.ndarray:
    seek = ["-ss", f"{seek_s:.3f}"] if seek_s is not None else []
    raw = subprocess.run([ffmpeg.ffmpeg_bin(), "-hide_banner", "-loglevel", "error", *seek,
                          "-i", str(path), "-frames:v", "1", "-vf", f"scale={W}:{H}",
                          "-f", "rawvideo", "-pix_fmt", "rgb24", "-"],
                         check=True, capture_output=True).stdout
    return np.frombuffer(raw, np.uint8).reshape(H, W, 3)


def strong_diff_share(a: np.ndarray, b: np.ndarray) -> float:
    diff = np.abs(a[SUB_ROWS].astype(int) - b[SUB_ROWS].astype(int)).max(axis=2)
    return float((diff > 64).mean())


class Stack:
    def __init__(self, db: Database, tmp: Path) -> None:
        self.db = db
        self.bus = EventBus()
        self.settings = Settings(exports_dir=str(tmp / "exports"), encoder="libx264")
        self.jobs = JobQueue(db, self.bus)
        self.lib = AssetLibrary(db, root=tmp / "assets", clips_root=tmp / "clips",
                                submit=self.jobs.submit)
        self.render = RenderService(db, self.bus, self.jobs, self.lib, lambda: self.settings,
                                    clips_root=tmp / "clips")

    async def wait(self, job_id: str, timeout: float = 120) -> dict[str, Any]:
        async def poll() -> dict[str, Any]:
            while True:
                row = await self.db.run(repo.jobs_get, job_id)
                assert row is not None
                if row["status"] in ("done", "failed", "cancelled"):
                    return row
                await asyncio.sleep(0.1)
        return await asyncio.wait_for(poll(), timeout)


@pytest.fixture
def media(tmp_path: Path) -> dict[str, Path]:
    d = tmp_path / "media"
    d.mkdir()
    return {
        "bg": make(d / "bg.mp4", "-f", "lavfi", "-i", "testsrc2=size=640x360:rate=30",
                   "-t", "4", "-c:v", "libx264", "-preset", "ultrafast"),
        "music": make(d / "music.mp3", "-f", "lavfi", "-i", "sine=f=330", "-t", "20"),
        "banner": make(d / "banner.png", "-f", "lavfi", "-i", "color=yellow:size=600x150",
                       "-frames:v", "1"),
    }


async def test_extract_and_render(db: Database, tmp_path: Path, hls_media: dict[str, Path],
                                  media: dict[str, Path]) -> None:
    st = Stack(db, tmp_path)
    await builtin.ensure(db, st.lib)
    env = Env(db, tmp_path)
    env.ex._template = lambda: builtin.default_template(db)
    await env.feed(hls_media["ts"], skip={4})  # рекламная пауза: 1 с пропуска
    clip_id = await env.ex.create(env.channel_id, "manual", T0_START, T0_START + 12_000, [])
    cdir = tmp_path / "clips" / clip_id
    timemap = json.loads((cdir / "timemap.json").read_text(encoding="utf-8"))
    assert len(timemap["gaps"]) == 1 and timemap["gaps"][0]["reason"] == "ad"
    project = Project.model_validate_json((cdir / "project.json").read_text(encoding="utf-8"))
    assert project.subtitles.style.uppercase  # шаблон по умолчанию применён

    await st.jobs.start()
    try:
        bg = await st.lib.import_file(media["bg"], "bg.mp4")
        assert bg.job_id is not None and (await st.wait(bg.job_id))["status"] == "done"
        music = await st.lib.import_file(media["music"], "music.mp3")
        banner = await st.lib.import_file(media["banner"], "banner.png")

        body = project.model_dump()
        body["source"].update(in_ms=1000, out_ms=9000)
        body["layout"] = {"preset": "split_top_bottom", "main_height_ratio": 0.5}
        body["background"] = {"asset": to_ref(bg.asset["sha256"]), "start_ms": 500,
                              "mode": "loop"}
        body["music"] = {"asset": to_ref(music.asset["sha256"]), "start_ms": 0,
                         "gain_db": -18, "duck_under_speech": True}
        body["banner"] = {"asset": to_ref(banner.asset["sha256"]), "x": 90, "y": 1600,
                          "w": 900, "from_ms": 2000, "to_ms": None}
        body["subtitles"]["cues"] = [
            {"start_ms": 1500, "end_ms": 4000, "text": "Привет, это {проверка} субтитров"},
            {"start_ms": 4000, "end_ms": 8500, "text": "вторая реплика"}]
        project = Project.model_validate(body)
        (cdir / "project.json").write_text(project.model_dump_json(), encoding="utf-8")

        jpeg = await st.render.snapshot(clip_id, project, 3000)
        assert jpeg[:2] == b"\xff\xd8"
        assert not (cdir / "render").exists() or not any((cdir / "render").iterdir())

        # Новый снимок того же клипа отменяет предыдущий.
        first = asyncio.ensure_future(st.render.snapshot(clip_id, project, 2000))
        await asyncio.sleep(0.05)
        second = await st.render.snapshot(clip_id, project, 2500)
        with pytest.raises(SnapshotCancelled):
            await first
        assert second[:2] == b"\xff\xd8"

        preview = await st.wait(await st.render.submit("preview", clip_id))
        assert preview["status"] == "done", preview["error"]
        info = await ffmpeg.probe(cdir / "preview.mp4")
        assert (info.width, info.height) == (540, 960)

        proxy = await st.wait(await st.render.submit("proxy", clip_id))
        assert proxy["status"] == "done", proxy["error"]
        assert (await ffmpeg.probe(cdir / "proxy.mp4")).height == 180  # меньше 540 — без апскейла

        export = await st.wait(await st.render.submit("export", clip_id))
        assert export["status"] == "done", export["error"]
        result = export["payload"]["result"]
        out = Path(result["path"])
        assert out.parent == tmp_path / "exports" and out.name.startswith("ABC_")
        info = await ffmpeg.probe(out)
        assert (info.width, info.height, info.codec) == (1080, 1920, "h264")
        assert (info.audio_codec, info.sample_rate) == ("aac", 48000)
        assert info.duration_ms == pytest.approx(8000, abs=100)
        assert b"Lavf" not in out.read_bytes()
        assert not list(out.parent.glob("*.part.mp4"))
        rows = await db.run(repo.exports_of_clip, clip_id)
        assert rows and rows[0]["path"] == str(out) and rows[0]["encoder"] == "libx264"
        assert (await db.run(repo.clips_get, clip_id))["status"] == "exported"  # type: ignore[index]

        # Второй экспорт того же клипа не перезаписывает первый.
        again = await st.wait(await st.render.submit("export", clip_id))
        assert Path(again["payload"]["result"]["path"]) != out
    finally:
        await st.jobs.stop()


T0_START = 1_796_422_724_000


@pytest.mark.parametrize("t_ms", [2500, 6000, 8500])
async def test_g3_snapshot_matches_export(db: Database, tmp_path: Path, t_ms: int) -> None:
    """G3: на ровном фоне область субтитров снимка и экспорта совпадает (≤ 0,5 % пикселей
    с отличием больше 64 по любому каналу)."""
    st = Stack(db, tmp_path)
    clip_id = "g3clip"
    cdir = tmp_path / "clips" / clip_id
    cdir.mkdir(parents=True)
    make(cdir / "source.mp4", "-f", "lavfi", "-i", "color=c=0x305070:size=1280x720:rate=30",
         "-f", "lavfi", "-i", "sine=f=220:sample_rate=48000", "-t", "10", "-c:v", "libx264",
         "-preset", "ultrafast", "-g", "30", "-c:a", "aac")
    await db.run(repo.clips_insert, clip_id=clip_id, channel_id=None, channel_name="g3",
                 kind="manual", status="opened", window_start_ms=0, window_end_ms=10_000,
                 reasons=[], codec="h264", width=1280, height=720, sample_rate=48000,
                 bytes_=0, expires_at=None)
    body = default_project(clip_id, width=1280, height=720, duration_ms=10_000,
                           fps=30).model_dump()
    body["source"].update(in_ms=1000, out_ms=9000)
    body["subtitles"]["style"].update(uppercase=True, margin_v_px=800)
    body["subtitles"]["cues"] = [
        {"start_ms": 1200, "end_ms": 4500, "text": "Снимок должен совпасть с экспортом"},
        {"start_ms": 4500, "end_ms": 8800, "text": "ВТОРАЯ строка, длинная, с переносом"}]
    project = Project.model_validate(body)
    (cdir / "project.json").write_text(project.model_dump_json(), encoding="utf-8")

    await st.jobs.start()
    try:
        snap_path = tmp_path / "snap.jpg"
        snap_path.write_bytes(await st.render.snapshot(clip_id, project, t_ms))
        export = await st.wait(await st.render.submit("export", clip_id))
        assert export["status"] == "done", export["error"]
        out = Path(export["payload"]["result"]["path"])
    finally:
        await st.jobs.stop()

    snap = frame_rgb(snap_path)
    exp = frame_rgb(out, (t_ms - 1000) / 1000)
    sub = np.abs(snap[SUB_ROWS].astype(int) - np.array([0x30, 0x50, 0x70])).max(axis=2)
    assert (sub > 64).mean() > 0.01, "в области субтитров нет текста — метрика бессмысленна"
    share = strong_diff_share(snap, exp)
    (tmp_path / "g3.json").write_text(json.dumps({"t_ms": t_ms, "share": share}))
    assert share <= 0.005, f"доля сильно отличающихся пикселей {share:.4%}"
