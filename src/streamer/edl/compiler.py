"""Компилятор проекта в аргументы `ffmpeg` (чистые функции).

Правила — «Контракт композиции» и «Компилятор EDL → ffmpeg» в документе дизайна:
*   только фильтры из белого списка `ALLOWED_FILTERS`;
*   строки из проекта в argv не попадают: текст — только в ASS, пути к ассетам строятся
    из `sha256` вызывающей стороной (`AssetMeta.path`);
*   время графа = `(время клипа − in) / speed` во всех режимах. Снимок: `-ss T -copyts
    -start_at_zero` на входе, `setpts=(PTS − in/TB)/s` — вариант C прототипа 4.

`ffmpeg` запускается с текущей папкой `render_dir`: ASS и папка шрифтов передаются
относительными путями, чтобы не экранировать пути Windows внутри `filter_complex`.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

from streamer.edl.schema import CANVAS_H, CANVAS_W, Project

ALLOWED_FILTERS = frozenset({
    "trim", "atrim", "setpts", "asetpts", "crop", "scale", "pad", "overlay", "eq", "unsharp",
    "hue", "noise", "fps", "format", "subtitles", "volume", "amix", "sidechaincompress",
    "atempo", "asetrate", "aresample", "afade", "asplit",
})
ENCODERS = ("h264_nvenc", "h264_amf", "h264_qsv", "libx264")
Encoder = Literal["h264_nvenc", "h264_amf", "h264_qsv", "libx264"]

ASS_NAME = "subs.ass"
FONTS_DIR = "fonts"
PREVIEW_W, PREVIEW_H = 540, 960


# --- режимы ---

@dataclass(frozen=True)
class Snapshot:
    t_ms: int   # время клипа (позиция в source.mp4)


@dataclass(frozen=True)
class Preview:
    pass


@dataclass(frozen=True)
class Export:
    pass


Mode = Snapshot | Preview | Export


@dataclass(frozen=True)
class UniqValues:
    """Значения уникализации. Этап 3: всегда нейтральные (профиль `off`)."""

    crop_pct: float = 0.0         # микрокроп с каждой стороны, доля
    gamma: float = 1.0
    saturation: float = 1.0
    hue_deg: float = 0.0
    speed: float = 1.0
    pitch: float = 1.0
    noise: int = 0
    bg_offset_ms: int = 0


@dataclass(frozen=True)
class AssetMeta:
    path: Path                     # построен из sha256 (`library.path_for`)
    width: int | None = None
    height: int | None = None
    duration_ms: int | None = None


@dataclass(frozen=True)
class Inputs:
    source: Path
    source_has_audio: bool
    sample_rate: int | None
    assets: dict[str, AssetMeta] = field(default_factory=dict)  # ключ — "sha256:…"
    has_subtitles: bool = False


# --- ограничения значений ---

def clamp(v: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, v))


def even(v: float) -> int:
    n = round(v)
    return n - n % 2


def _num(v: float) -> str:
    """Число для фильтра: без экспоненты и лишних нулей."""
    s = f"{v:.6f}".rstrip("0").rstrip(".")
    return s if s not in ("", "-0") else "0"


# --- кодировщики ---

def encoder_args(encoder: str, *, preview: bool, fps: int) -> list[str]:
    if encoder not in ENCODERS:
        raise ValueError(f"неизвестный кодировщик: {encoder}")
    if preview:
        args = {
            "h264_nvenc": ["-preset", "p1", "-cq", "28"],
            "h264_amf": ["-quality", "speed"],
            "h264_qsv": ["-preset", "veryfast", "-global_quality", "28"],
            "libx264": ["-preset", "ultrafast", "-crf", "28"],
        }[encoder]
    else:
        args = {
            "h264_nvenc": ["-preset", "p5", "-rc", "vbr", "-cq", "21", "-b:v", "12M",
                           "-maxrate", "16M"],
            "h264_amf": ["-quality", "balanced", "-rc", "vbr_peak", "-b:v", "12M",
                         "-maxrate", "16M"],
            "h264_qsv": ["-preset", "medium", "-global_quality", "22"],
            "libx264": ["-preset", "veryfast", "-crf", "20"],
        }[encoder]
    return ["-c:v", encoder, *args, "-pix_fmt", "yuv420p", "-profile:v", "high",
            "-g", str(2 * fps)]


# --- граф ---

def main_area(project: Project) -> tuple[int, int, int, int]:
    """(y основного видео, высота основного, y фона, высота фона) по раскладке."""
    preset = project.layout.preset
    if preset == "full":
        return 0, CANVAS_H, 0, 0
    h = even(CANVAS_H * clamp(project.layout.main_height_ratio, 0.3, 0.7))
    if preset == "split_top_bottom":
        return 0, h, h, CANVAS_H - h
    return CANVAS_H - h, h, 0, CANVAS_H - h


def compile_args(project: Project, mode: Mode, inputs: Inputs, *, encoder: str = "libx264",
                 uniq: UniqValues | None = None, output: str = "out.mp4") -> list[str]:
    """Аргументы `ffmpeg` после имени программы. Текущая папка — папка рендера."""
    u = uniq or UniqValues()
    s = clamp(u.speed, 0.5, 2.0)
    p = clamp(u.pitch, 0.5, 2.0)
    fps = project.canvas.fps
    src = project.source
    in_s, out_s = src.in_ms / 1000, src.out_ms / 1000
    dur_out = (src.out_ms - src.in_ms) / 1000 / s     # длительность результата, с
    snapshot = isinstance(mode, Snapshot)
    g = 0.0
    if isinstance(mode, Snapshot):
        t = clamp(mode.t_ms, src.in_ms, src.out_ms)
        g = (t - src.in_ms) / 1000 / s

    argv: list[str] = ["-hide_banner", "-nostdin", "-loglevel", "error", "-y"]
    if snapshot:
        argv += ["-ss", _num(in_s + g * s), "-copyts", "-start_at_zero"]
    argv += ["-i", str(inputs.source)]
    n_inputs = 1
    graph: list[str] = []

    # Основное видео: отрезок, кроп источника, микрокроп, цвет, масштаб в область.
    c = src.crop
    chain = [f"trim=start={_num(in_s)}:end={_num(out_s)}",
             f"setpts=(PTS-{_num(in_s)}/TB)/{_num(s)}",
             f"crop={c.w}:{c.h}:{c.x}:{c.y}"]
    cp = clamp(u.crop_pct, 0.0, 0.05)
    if cp > 0:
        mw, mh = even(c.w * (1 - 2 * cp)), even(c.h * (1 - 2 * cp))
        chain += [f"crop={mw}:{mh}:(iw-{mw})/2:(ih-{mh})/2", f"scale={c.w}:{c.h}"]
    f = project.filters
    sat = clamp(f.saturation * u.saturation, 0.5, 1.5)
    con = clamp(f.contrast, 0.5, 1.5)
    bri = clamp(f.brightness, -0.2, 0.2)
    gam = clamp(u.gamma, 0.9, 1.1)
    if (sat, con, bri, gam) != (1.0, 1.0, 0.0, 1.0):
        chain.append(f"eq=contrast={_num(con)}:brightness={_num(bri)}:"
                     f"saturation={_num(sat)}:gamma={_num(gam)}")
    hue = clamp(u.hue_deg, -10, 10)
    if hue:
        chain.append(f"hue=h={_num(hue)}")
    sharpen = clamp(f.sharpen, 0, 1)
    if sharpen > 0:
        chain.append(f"unsharp=5:5:{_num(sharpen * 1.5)}:5:5:0")
    noise = int(clamp(u.noise, 0, 10))
    if noise:
        chain.append(f"noise=alls={noise}:allf=t")

    y_main, h_main, y_bg, h_bg = main_area(project)
    if project.layout.preset == "full":
        chain += [f"scale={CANVAS_W}:{CANVAS_H}:force_original_aspect_ratio=decrease",
                  f"pad={CANVAS_W}:{CANVAS_H}:(ow-iw)/2:(oh-ih)/2:black"]
    else:
        chain += [f"scale={CANVAS_W}:{h_main}:force_original_aspect_ratio=increase",
                  f"crop={CANVAS_W}:{h_main}",
                  f"pad={CANVAS_W}:{CANVAS_H}:0:{y_main}:black"]
    chain += [f"fps={fps}", "format=yuv420p"]
    graph.append(f"[0:v]{','.join(chain)}[base]")
    cur = "base"

    # Фон (только split).
    bg = project.background
    if project.layout.preset != "full" and bg is not None and bg.asset in inputs.assets:
        meta = inputs.assets[bg.asset]
        offset = (bg.start_ms + max(0, u.bg_offset_ms)) / 1000
        if meta.duration_ms:
            offset %= meta.duration_ms / 1000
        argv += ["-stream_loop", "-1", "-ss", _num(offset + g), "-i", str(meta.path)]
        idx = n_inputs
        n_inputs += 1
        graph.append(
            f"[{idx}:v]setpts=PTS-STARTPTS+{_num(g)}/TB,"
            f"scale={CANVAS_W}:{h_bg}:force_original_aspect_ratio=increase,"
            f"crop={CANVAS_W}:{h_bg},fps={fps},format=yuv420p[bg]")
        graph.append(f"[{cur}][bg]overlay=0:{y_bg}:eof_action=pass[withbg]")
        cur = "withbg"

    # Баннер.
    banner = project.banner
    if banner is not None and banner.asset in inputs.assets:
        meta = inputs.assets[banner.asset]
        w = even(clamp(banner.w, 100, CANVAS_W))
        x = int(clamp(banner.x, 0, CANVAS_W - w))
        h = even(w * meta.height / meta.width) if meta.width and meta.height else 0
        y = int(clamp(banner.y, 0, CANVAS_H))
        if h and y + h > CANVAS_H:
            y = CANVAS_H - h
        a = max(0.0, (banner.from_ms - src.in_ms) / 1000 / s)
        enable = (f"between(t,{_num(a)},{_num((banner.to_ms - src.in_ms) / 1000 / s)})"
                  if banner.to_ms is not None else f"gte(t,{_num(a)})")
        argv += ["-loop", "1", "-framerate", str(fps), "-i", str(meta.path)]
        idx = n_inputs
        n_inputs += 1
        graph.append(f"[{idx}:v]scale={w}:-2,format=rgba[bn]")
        graph.append(f"[{cur}][bn]overlay={x}:{y}:enable='{enable}':shortest=0:"
                     f"eof_action=repeat[withbn]")
        cur = "withbn"

    # Субтитры (до масштаба превью — перенос строк совпадает с экспортом).
    if inputs.has_subtitles:
        graph.append(f"[{cur}]subtitles=filename={ASS_NAME}:fontsdir={FONTS_DIR}[withsub]")
        cur = "withsub"
    if isinstance(mode, Preview):
        graph.append(f"[{cur}]scale={PREVIEW_W}:{PREVIEW_H}[vout]")
    else:
        graph.append(f"[{cur}]setpts=PTS[vout]")  # единое имя выхода
    video_out = "vout"

    # Аудио (не для снимка).
    audio_out: str | None = None
    if not snapshot:
        voice: str | None = None
        if inputs.source_has_audio:
            achain = [f"atrim=start={_num(in_s)}:end={_num(out_s)}",
                      f"asetpts=(PTS-{_num(in_s)}/TB)/{_num(s)}"]
            rate = inputs.sample_rate or 48000
            if abs(p - 1) > 1e-6:
                achain += [f"asetrate={round(rate * p)}", f"aresample={rate}",
                           f"atempo={_num(s / p)}"]
            elif abs(s - 1) > 1e-6:
                achain.append(f"atempo={_num(s)}")
            achain.append("aresample=48000")
            graph.append(f"[0:a]{','.join(achain)}[voice]")
            voice = "voice"
        music = project.music
        if music is not None and music.asset in inputs.assets:
            meta = inputs.assets[music.asset]
            argv += ["-stream_loop", "-1", "-i", str(meta.path)]
            idx = n_inputs
            n_inputs += 1
            gain = clamp(music.gain_db, -40, 6)
            fade_st = max(0.0, dur_out - 1)
            graph.append(
                f"[{idx}:a]atrim=start={_num(music.start_ms / 1000)},asetpts=PTS-STARTPTS,"
                f"atrim=end={_num(dur_out)},volume={_num(gain)}dB,"
                f"afade=t=out:st={_num(fade_st)}:d=1,aresample=48000[music]")
            if voice is None:
                audio_out = "music"
            elif music.duck_under_speech:
                graph.append(f"[{voice}]asplit=2[v1][v2]")
                graph.append("[music][v2]sidechaincompress=threshold=0.05:ratio=8:"
                             "attack=20:release=400[ducked]")
                graph.append("[v1][ducked]amix=inputs=2:duration=first:normalize=0[aout]")
                audio_out = "aout"
            else:
                graph.append(f"[{voice}][music]amix=inputs=2:duration=first:normalize=0[aout]")
                audio_out = "aout"
        else:
            audio_out = voice

    argv += ["-filter_complex", ";".join(graph), "-map", f"[{video_out}]"]
    if snapshot:
        argv += ["-frames:v", "1", "-q:v", "3", "-an", output]
        return argv
    if audio_out:
        argv += ["-map", f"[{audio_out}]", "-c:a", "aac", "-b:a", "192k", "-ar", "48000"]
    argv += encoder_args(encoder, preview=isinstance(mode, Preview), fps=fps)
    argv += ["-t", _num(dur_out), "-map_metadata", "-1", "-map_chapters", "-1",
             "-fflags", "+bitexact", "-flags:v", "+bitexact", "-flags:a", "+bitexact",
             "-metadata:s:v", "handler_name=", "-metadata:s:a", "handler_name=",
             "-movflags", "+faststart", "-progress", "pipe:1", "-nostats", output]
    return argv


def filters_used(filter_complex: str) -> set[str]:
    """Имена фильтров в строке `filter_complex` (для проверки белого списка)."""
    names = set()
    for part in re.split(r"[;,]", filter_complex):
        part = re.sub(r"^(\[[^\]]*\])+", "", part.strip())
        m = re.match(r"([a-z_]+)", part)
        if m:
            names.add(m.group(1))
    return names
