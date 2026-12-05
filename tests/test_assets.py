from __future__ import annotations

import asyncio
import json
import subprocess
from pathlib import Path

import pytest

from streamer.assets import builtin
from streamer.assets.library import AssetError, AssetLibrary, from_ref, to_ref
from streamer.db import Database, repo
from streamer.edl.schema import Template, default_project
from streamer.render import ffmpeg as ff
from streamer.render.jobs import Job, JobContext

ARIAL = Path(r"C:\Windows\Fonts\arialbd.ttf")


def lavfi(ffmpeg: Path, out: Path, *args: str) -> Path:
    subprocess.run([str(ffmpeg), "-hide_banner", "-loglevel", "error", "-y", *args, str(out)],
                   check=True)
    return out


@pytest.fixture(scope="module")
def media(tmp_path_factory: pytest.TempPathFactory) -> dict[str, Path]:
    ffmpeg = Path(ff.ffmpeg_bin())
    d = tmp_path_factory.mktemp("media")
    return {
        "video": lavfi(ffmpeg, d / "bg.mp4", "-f", "lavfi", "-i",
                       "testsrc2=size=640x360:rate=30", "-f", "lavfi", "-i", "sine", "-t", "3",
                       "-c:v", "libx264", "-preset", "ultrafast", "-c:a", "aac"),
        "image": lavfi(ffmpeg, d / "banner.png", "-f", "lavfi", "-i",
                       "color=red:size=400x200", "-frames:v", "1"),
        "audio": lavfi(ffmpeg, d / "music.mp3", "-f", "lavfi", "-i", "sine=f=440", "-t", "2"),
    }


def library(db: Database, tmp_path: Path) -> tuple[AssetLibrary, list[tuple[str, dict]]]:
    submitted: list[tuple[str, dict]] = []

    async def submit(kind: str, clip_id: str | None, payload: dict) -> str:
        submitted.append((kind, payload))
        return "job-1"

    return AssetLibrary(db, root=tmp_path / "assets", clips_root=tmp_path / "clips",
                        submit=submit), submitted


def ctx_for(job: Job) -> JobContext:
    return JobContext(job, asyncio.Event(), lambda f: None)


@pytest.mark.ffmpeg
async def test_import_normalize_thumb_resolve(db: Database, tmp_path: Path,
                                              media: dict[str, Path]) -> None:
    lib, submitted = library(db, tmp_path)
    video = await lib.import_file(media["video"], "My Background.MP4")
    sha = video.asset["sha256"]
    assert video.created and video.asset["kind"] == "video" and video.asset["width"] == 640
    assert video.asset["duration_ms"] == pytest.approx(3000, abs=100)
    assert lib.file_path(sha, "mp4") == tmp_path / "assets" / sha[:2] / f"{sha}.mp4"
    assert submitted == [("normalize_asset", {"sha256": sha})]

    again = await lib.import_file(media["video"], "copy.mp4")
    assert not again.created and len(submitted) == 1

    job = Job("j", "normalize_asset", None, {"sha256": sha}, 4, 0)
    await lib.normalize_runner(job, ctx_for(job))
    norm = lib.file_path(sha, "mp4", normalized=True)
    info = await ff.probe(norm)
    assert (info.width, info.height, info.fps, info.audio_codec) == (1080, 608, 60, None)
    assert (await db.run(repo.assets_get, sha))["normalized"]  # type: ignore[index]

    image = await lib.import_file(media["image"], "banner.png")
    audio = await lib.import_file(media["audio"], "music.mp3")
    assert image.asset["kind"] == "image" and image.asset["duration_ms"] is None
    assert audio.asset["kind"] == "audio" and audio.asset["width"] is None

    thumb = await lib.thumb(sha)
    assert thumb is not None and (await ff.probe(thumb)).width == 240
    assert await lib.thumb(audio.asset["sha256"]) is None

    refs = {to_ref(sha), to_ref(image.asset["sha256"]), to_ref(audio.asset["sha256"])}
    resolved = await lib.resolve(refs)
    assert resolved[to_ref(sha)].path == norm  # фон — нормализованная копия
    assert resolved[to_ref(image.asset["sha256"])].width == 400


async def test_rejects_unknown_and_broken(db: Database, tmp_path: Path) -> None:
    lib, _ = library(db, tmp_path)
    bad = tmp_path / "x.exe"
    bad.write_bytes(b"MZ")
    with pytest.raises(AssetError) as e:
        await lib.import_file(bad, "x.exe")
    assert e.value.code == "unsupported"
    fake = tmp_path / "f.ttf"
    fake.write_bytes(b"not a font")
    with pytest.raises(AssetError) as e:
        await lib.import_file(fake, "f.ttf")
    assert e.value.code == "bad_font"
    with pytest.raises(AssetError):
        from_ref("sha256:../../etc")
    with pytest.raises(AssetError) as e:
        await lib.resolve({to_ref("a" * 64)})
    assert e.value.code == "missing_asset"


@pytest.mark.skipif(not ARIAL.exists(), reason="нет Arial")
async def test_font_and_delete_guard(db: Database, tmp_path: Path) -> None:
    lib, _ = library(db, tmp_path)
    font = await lib.import_file(ARIAL, "arialbd.ttf")
    sha = font.asset["sha256"]
    assert font.asset["font_family"] == "Arial"
    path, family = await lib.font_of(to_ref(sha))
    assert path is not None and path.exists() and family == "Arial"

    body = Template().model_dump()
    body["subtitles"]["style"]["font"] = to_ref(sha)
    await db.run(repo.templates_upsert, template_id="t1", name="мой", body=body, origin="local")
    with pytest.raises(AssetError) as e:
        await lib.delete(sha)
    assert e.value.code == "in_use" and "template:t1" in e.value.message

    await db.run(repo.templates_delete, "t1")
    clip = "c1"
    await db.run(repo.clips_insert, clip_id=clip, channel_id=None, channel_name="x",
                 kind="manual", status="opened", window_start_ms=0, window_end_ms=1,
                 reasons=[], codec=None, width=None, height=None, sample_rate=None, bytes_=0,
                 expires_at=None)
    project = Template.model_validate(body).apply_to(
        default_project(clip, width=1920, height=1080, duration_ms=5000))
    (tmp_path / "clips" / clip).mkdir(parents=True)
    (tmp_path / "clips" / clip / "project.json").write_text(project.model_dump_json(),
                                                            encoding="utf-8")
    assert await lib.references(sha) == [f"clip:{clip}"]
    await db.run(repo.clips_update, clip, status="discarded")
    await lib.delete(sha)
    assert not path.exists() and await db.run(repo.assets_get, sha) is None


async def test_builtin_template(db: Database, tmp_path: Path) -> None:
    lib, _ = library(db, tmp_path)
    resources = tmp_path / "res"
    (resources / "fonts").mkdir(parents=True)
    src = Path(__file__).parents[1] / "src" / "streamer" / "resources" / "default_template.json"
    (resources / "default_template.json").write_text(src.read_text(encoding="utf-8"),
                                                     encoding="utf-8")
    tpl = await builtin.ensure(db, lib, resources=resources)
    assert tpl.layout.preset == "full" and tpl.subtitles.style.font is None
    assert tpl.subtitles.style.primary == "#FFFFFF" and tpl.background is None
    assert (await builtin.default_template(db)) == tpl
    assert not await db.run(repo.templates_delete, builtin.BUILTIN_ID)  # встроенный не удалить

    # Шаблон пользователя по умолчанию; битая настройка — откат к встроенному.
    custom = tpl.model_dump()
    custom["layout"]["preset"] = "split_top_bottom"
    await db.run(repo.templates_upsert, template_id="mine", name="мой", body=custom,
                 origin="local")
    from streamer import config
    await db.run(config.set_internal, builtin.DEFAULT_KEY, "mine")
    got = await builtin.default_template(db)
    assert got is not None and got.layout.preset == "split_top_bottom"
    await db.run(config.set_internal, builtin.DEFAULT_KEY, "нет-такого")
    assert await builtin.default_template(db) == tpl

    if ARIAL.exists():
        (resources / "fonts" / "arialbd.ttf").write_bytes(ARIAL.read_bytes())
        with_font = await builtin.ensure(db, lib, resources=resources)
        assert with_font.subtitles.style.font is not None
        row = await db.run(repo.templates_get, builtin.BUILTIN_ID)
        assert row is not None and row["origin"] == "builtin"
        assert json.dumps(row["body"]).count("sha256:") == 1
