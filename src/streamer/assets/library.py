"""Библиотека ассетов: шрифты, фоновые видео, музыка, картинки баннеров.

Ассет адресуется хэшем содержимого: файл лежит в `assets/<aa>/<sha256>.<ext>`, в EDL на него
ссылаются как `sha256:<hex>`. Пути для `ffmpeg` строятся только из хэша и расширения из базы,
имя исходного файла в путь не попадает.

Фоновые видео после импорта нормализуются задачей `normalize_asset` (ширина 1080, 60 fps,
H.264, ключевой кадр раз в секунду, без звука) в `<sha256>.norm.mp4`.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import json
import logging
import shutil
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from streamer import paths
from streamer.db import Database, repo
from streamer.edl.compiler import AssetMeta
from streamer.edl.schema import Project, Template
from streamer.render import ffmpeg
from streamer.render.jobs import Job, JobContext

log = logging.getLogger(__name__)

REF_PREFIX = "sha256:"
CHUNK = 1 << 20
MAX_BYTES = 2 << 30  # 2 ГБ

FONT_EXT = {"ttf", "otf"}
IMAGE_EXT = {"png", "jpg", "jpeg", "webp"}
AUDIO_EXT = {"mp3", "wav", "m4a", "aac", "ogg", "flac", "opus"}
VIDEO_EXT = {"mp4", "mov", "mkv", "webm", "m4v"}
THUMB_W = 240

SubmitFn = Callable[[str, str | None, dict[str, Any]], Awaitable[str]]


class AssetError(Exception):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


def kind_of(ext: str) -> str | None:
    e = ext.lower()
    for kind, exts in (("font", FONT_EXT), ("image", IMAGE_EXT), ("audio", AUDIO_EXT),
                       ("video", VIDEO_EXT)):
        if e in exts:
            return kind
    return None


def to_ref(sha: str) -> str:
    return REF_PREFIX + sha


def from_ref(ref: str) -> str:
    if not ref.startswith(REF_PREFIX) or len(ref) != len(REF_PREFIX) + 64:
        raise AssetError("invalid", "неверная ссылка на ассет")
    sha = ref[len(REF_PREFIX):]
    if any(c not in "0123456789abcdef" for c in sha):
        raise AssetError("invalid", "неверная ссылка на ассет")
    return sha


def hash_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        while chunk := f.read(CHUNK):
            h.update(chunk)
    return h.hexdigest()


def font_family(path: Path) -> str:
    """Имя семейства шрифта: `name` ID 16 (типографское), иначе ID 1."""
    from fontTools.ttLib import TTFont

    with TTFont(str(path), lazy=True) as font:
        name = font["name"]
        for name_id in (16, 1):
            rec = name.getDebugName(name_id)
            if rec:
                return str(rec).strip()
    raise AssetError("bad_font", "в шрифте нет имени семейства")


@dataclass(frozen=True)
class Imported:
    asset: dict[str, Any]
    created: bool
    job_id: str | None = None


class AssetLibrary:
    def __init__(self, db: Database, *, root: Path | None = None,
                 clips_root: Path | None = None, submit: SubmitFn | None = None) -> None:
        self.db = db
        self.root = root or paths.assets_dir()
        self.clips_root = clips_root or paths.clips_dir()
        self._submit = submit

    def bind_queue(self, submit: SubmitFn) -> None:
        self._submit = submit

    # --- пути ---

    def file_path(self, sha: str, ext: str, *, normalized: bool = False) -> Path:
        name = f"{sha}.norm.mp4" if normalized else f"{sha}.{ext}"
        return self.root / sha[:2] / name

    def thumb_path(self, sha: str) -> Path:
        return self.root / sha[:2] / f"{sha}.thumb.jpg"

    async def path_for(self, sha: str, normalized: bool = False) -> Path:
        row = await self.db.run(repo.assets_get, sha)
        if row is None:
            raise AssetError("not_found", "ассет не найден")
        return self.file_path(sha, row["ext"], normalized=normalized and row["normalized"])

    # --- импорт ---

    async def import_file(self, src: Path, orig_name: str) -> Imported:
        ext = Path(orig_name).suffix.lstrip(".").lower()
        kind = kind_of(ext)
        if kind is None:
            raise AssetError("unsupported", f"тип файла .{ext} не поддерживается")
        size = src.stat().st_size
        if size == 0 or size > MAX_BYTES:
            raise AssetError("too_large" if size else "empty", "недопустимый размер файла")
        sha = await asyncio.to_thread(hash_file, src)
        existing = await self.db.run(repo.assets_get, sha)
        if existing is not None:
            return Imported(existing, False)

        meta: dict[str, Any] = {}
        if kind == "font":
            try:
                meta["font_family"] = await asyncio.to_thread(font_family, src)
            except AssetError:
                raise
            except Exception as e:
                raise AssetError("bad_font", "файл шрифта не читается") from e
        else:
            try:
                info = await ffmpeg.probe(src)
            except (ffmpeg.FfmpegError, TimeoutError, OSError) as e:
                raise AssetError("bad_media", "файл не распознан ffprobe") from e
            if kind in ("video", "image") and not (info.width and info.height):
                raise AssetError("bad_media", "в файле нет изображения")
            if kind == "audio" and not info.audio_codec:
                raise AssetError("bad_media", "в файле нет звука")
            meta.update(width=info.width if kind != "audio" else None,
                        height=info.height if kind != "audio" else None,
                        duration_ms=info.duration_ms if kind in ("video", "audio") else None)
            if kind == "video" and not info.duration_ms:
                raise AssetError("bad_media", "у видео нет длительности")

        dest = self.file_path(sha, ext)
        dest.parent.mkdir(parents=True, exist_ok=True)
        if not dest.exists():
            tmp = dest.with_suffix(dest.suffix + ".part")
            await asyncio.to_thread(shutil.copyfile, src, tmp)
            tmp.replace(dest)
        created = await self.db.run(repo.assets_insert, sha256=sha, kind=kind, ext=ext,
                                    orig_name=Path(orig_name).name[:200], bytes_=size, **meta)
        job_id = None
        if created and kind == "video" and self._submit is not None:
            job_id = await self._submit("normalize_asset", None, {"sha256": sha})
        row = await self.db.run(repo.assets_get, sha)
        assert row is not None
        return Imported(row, created, job_id)

    # --- нормализация фона ---

    def normalize_argv(self, src: Path, out: Path) -> list[str]:
        return [ffmpeg.ffmpeg_bin(), "-hide_banner", "-nostdin", "-y", "-loglevel", "error",
                "-i", str(src), "-map", "0:v:0", "-an", "-sn", "-dn",
                "-vf", "scale=1080:-2,fps=60,format=yuv420p",
                "-c:v", "libx264", "-preset", "veryfast", "-crf", "20", "-g", "60",
                "-keyint_min", "60", "-sc_threshold", "0", "-map_metadata", "-1",
                "-movflags", "+faststart", "-progress", "pipe:1", "-nostats", str(out)]

    async def normalize_runner(self, job: Job, ctx: JobContext) -> dict[str, Any]:
        sha = str(job.payload.get("sha256", ""))
        row = await self.db.run(repo.assets_get, sha)
        if row is None or row["kind"] != "video":
            raise AssetError("not_found", "фоновое видео не найдено")
        src = self.file_path(sha, row["ext"])
        out = self.file_path(sha, row["ext"], normalized=True)
        tmp = out.with_name(out.name + ".part.mp4")
        try:
            await ffmpeg.run_progress(self.normalize_argv(src, tmp),
                                      total_s=(row["duration_ms"] or 1000) / 1000,
                                      on_progress=ctx.progress, cancel=ctx.cancel)
            tmp.replace(out)
        finally:
            with contextlib.suppress(OSError):
                tmp.unlink()
        await self.db.run(repo.assets_set_normalized, sha, True)
        return {"sha256": sha}

    # --- миниатюры ---

    async def thumb(self, sha: str) -> Path | None:
        """Миниатюра для видео и картинок; для звука и шрифтов — None (значок типа)."""
        row = await self.db.run(repo.assets_get, sha)
        if row is None:
            raise AssetError("not_found", "ассет не найден")
        if row["kind"] not in ("video", "image"):
            return None
        out = self.thumb_path(sha)
        if out.exists():
            return out
        src = self.file_path(sha, row["ext"])
        seek = ["-ss", "1"] if row["kind"] == "video" and (row["duration_ms"] or 0) > 1500 else []
        argv = [ffmpeg.ffmpeg_bin(), "-hide_banner", "-nostdin", "-y", "-loglevel", "error",
                *seek, "-i", str(src), "-frames:v", "1", "-vf", f"scale={THUMB_W}:-2",
                "-q:v", "4", str(out)]
        await ffmpeg.run(argv, timeout=30)
        return out

    # --- ссылки и удаление ---

    async def references(self, sha: str) -> list[str]:
        """Кто ссылается на ассет: `template:<id>` и `clip:<id>` (клипы не `discarded`)."""
        ref = to_ref(sha)
        found: list[str] = []
        for t in await self.db.run(repo.templates_list):
            with contextlib.suppress(ValueError):
                if ref in Template.model_validate(t["body"]).asset_refs():
                    found.append(f"template:{t['id']}")
        clips = await self.db.run(repo.clips_list, None, 100_000)
        for c in clips:
            if c["status"] == "discarded":
                continue
            pfile = self.clips_root / c["id"] / "project.json"
            try:
                text = await asyncio.to_thread(pfile.read_text, encoding="utf-8")
            except OSError:
                continue
            if ref in text:
                with contextlib.suppress(ValueError, json.JSONDecodeError):
                    if ref in Project.model_validate_json(text).asset_refs():
                        found.append(f"clip:{c['id']}")
        return found

    async def delete(self, sha: str) -> None:
        row = await self.db.run(repo.assets_get, sha)
        if row is None:
            raise AssetError("not_found", "ассет не найден")
        refs = await self.references(sha)
        if refs:
            raise AssetError("in_use", "ассет используется: " + ", ".join(refs[:5]))
        await self.db.run(repo.assets_delete, sha)
        for p in (self.file_path(sha, row["ext"]),
                  self.file_path(sha, row["ext"], normalized=True), self.thumb_path(sha)):
            with contextlib.suppress(OSError):
                p.unlink()

    # --- для компилятора ---

    async def resolve(self, refs: set[str]) -> dict[str, AssetMeta]:
        """Метаданные ассетов проекта; фон — нормализованная копия, если она готова."""
        shas = {from_ref(r): r for r in refs}
        rows = await self.db.run(repo.assets_many, list(shas))
        missing = [r for s, r in shas.items() if s not in rows]
        if missing:
            raise AssetError("missing_asset", "нет ассетов: " + ", ".join(missing))
        out: dict[str, AssetMeta] = {}
        for sha, ref in shas.items():
            row = rows[sha]
            path = self.file_path(sha, row["ext"],
                                  normalized=row["kind"] == "video" and row["normalized"])
            if not path.exists():
                raise AssetError("missing_asset", f"файл ассета {ref} отсутствует на диске")
            out[ref] = AssetMeta(path, row["width"], row["height"], row["duration_ms"])
        return out

    async def font_of(self, ref: str | None) -> tuple[Path | None, str | None]:
        """Файл и имя семейства шрифта субтитров (None — встроенный)."""
        if ref is None:
            return None, None
        sha = from_ref(ref)
        row = await self.db.run(repo.assets_get, sha)
        if row is None or row["kind"] != "font":
            raise AssetError("missing_asset", f"нет шрифта {ref}")
        return self.file_path(sha, row["ext"]), row["font_family"]
