# /// script
# requires-python = ">=3.12,<3.13"
# dependencies = ["numpy"]
# ///
"""Прототип 4: совпадает ли кадр-снимок с кадром экспорта (G3) и каким способом перематывать.

Тестовый клип: testsrc2 1920x1080 60 fps, ключевой кадр раз в 2 с (перемотка не попадает
на ключевой кадр). Проект: in = 3000 мс, out = 15000 мс, раскладка `full`, ASS-субтитры
с PlayRes 1080x1920, метки реплик — время клипа минус in (как в компиляторе EDL).

Экспорт: весь граф с начала, libx264. Эталонный кадр берётся из экспорта по номеру кадра.

Варианты снимка в точке T (время клипа), g = T − in (время графа):
  A  `-ss T -copyts -i`, `trim=start=in`, `setpts=PTS-STARTPTS`  — как сейчас в документе;
  B  `-i`, тот же граф, что у экспорта, `-ss g` на выходе           — точно, но декодирует с начала;
  C  `-ss T -copyts -i`, `trim=start=in`, `setpts=PTS-in/TB`       — время графа = T − in;
  D  `-ss T -i` (без copyts), `setpts=PTS+g/TB`                     — то же без copyts.

Меры (кадры приведены к 540x960, область субтитров — строки SUB_ROWS):
  - доля пикселей, у которых разница хотя бы в одном канале > 64 (основная мера);
  - средняя абсолютная разница (мера из плана; плохо отделяет короткий текст от сжатия).
Картинки для проверки на глаз: spikes/out/snapshot/cmp_<вариант>_<точка>.png
(слева снимок, справа экспорт).

Запуск: uv run spikes/snapshot_copyts.py [--flat]
  --flat — однотонный фон: разница в области субтитров даёт только текст (мера для теста G3).
"""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
import time
from pathlib import Path

import numpy as np

WORK = Path(__file__).parent / "out" / "snapshot"
FPS = 60
IN_MS, OUT_MS = 3000, 15000
POINTS_MS = [5017, 7250, 11000]          # время клипа; 5017 — первый кадр после смены реплики
SUB_ROWS = (470, 660)                    # строки области субтитров в кадре 540x960

CUES = [  # время клипа, мс
    (3200, 5000, "Первая реплика"),
    (5000, 7200, "Вторая реплика длиннее и переносится на две строки"),
    (7200, 9000, "ТРЕТЬЯ"),
    (9000, 11000, "Четвёртая, с запятой"),
    (11000, 13000, "Пятая реплика: 123 456"),
]


def run(args: list[str]) -> float:
    t0 = time.perf_counter()
    subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", *args],
                   cwd=WORK, check=True)
    return time.perf_counter() - t0


def ass_time(ms: int) -> str:
    cs = round(ms / 10)
    h, cs = divmod(cs, 360000)
    m, cs = divmod(cs, 6000)
    s, cs = divmod(cs, 100)
    return f"{h}:{m:02d}:{s:02d}.{cs:02d}"


def write_ass() -> None:
    lines = [
        "[Script Info]", "ScriptType: v4.00+", "PlayResX: 1080", "PlayResY: 1920",
        "WrapStyle: 0", "ScaledBorderAndShadow: yes", "",
        "[V4+ Styles]",
        "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, "
        "BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, "
        "BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding",
        "Style: Default,Arial,72,&H00FFFFFF,&H00FFFFFF,&H00000000,&H00000000,-1,0,0,0,100,100,"
        "0,0,1,6,0,2,60,60,700,1",
        "", "[Events]",
        "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text",
    ]
    for start, end, text in CUES:
        a, b = max(0, start - IN_MS), end - IN_MS       # t' = t − in (скорость 1)
        lines.append(f"Dialogue: 0,{ass_time(a)},{ass_time(b)},Default,,0,0,0,,{text}")
    (WORK / "subs.ass").write_text("\n".join(lines) + "\n", encoding="utf-8-sig")


def tail() -> str:
    return ("scale=1080:1920:force_original_aspect_ratio=decrease,"
            "pad=1080:1920:(ow-iw)/2:(oh-ih)/2:black,"
            "subtitles=filename=subs.ass:fontsdir=fonts")


def read_frame(path: str) -> np.ndarray:
    raw = subprocess.run(
        ["ffmpeg", "-hide_banner", "-loglevel", "error", "-i", path,
         "-vf", "scale=540:960:flags=area", "-f", "rawvideo", "-pix_fmt", "rgb24", "-"],
        cwd=WORK, check=True, capture_output=True).stdout
    return np.frombuffer(raw, dtype=np.uint8).reshape(960, 540, 3).astype(np.int16)


def main() -> int:
    sys.stdout.reconfigure(encoding="utf-8")  # type: ignore[attr-defined]
    flat = "--flat" in sys.argv
    global WORK
    WORK = WORK.with_name("snapshot_flat" if flat else "snapshot")
    if WORK.exists():
        shutil.rmtree(WORK)
    (WORK / "fonts").mkdir(parents=True)
    shutil.copy(r"C:\Windows\Fonts\arialbd.ttf", WORK / "fonts" / "arialbd.ttf")
    write_ass()

    print("Исходник и экспорт…")
    source = (f"color=c=0x305070:size=1920x1080:rate={FPS}" if flat
              else f"testsrc2=size=1920x1080:rate={FPS}")
    run(["-f", "lavfi", "-i", source, "-t", "20",
         "-c:v", "libx264", "-preset", "veryfast", "-g", str(2 * FPS), "-keyint_min", str(2 * FPS),
         "-sc_threshold", "0", "-pix_fmt", "yuv420p", "src.mp4"])
    t_export = run(["-i", "src.mp4", "-filter_complex",
                    f"[0:v]trim=start={IN_MS / 1000}:end={OUT_MS / 1000},setpts=PTS-STARTPTS,"
                    f"{tail()}[v]", "-map", "[v]", "-c:v", "libx264", "-preset", "veryfast",
                    "-crf", "16", "-r", str(FPS), "export.mp4"])

    results: dict[str, dict] = {}
    for T in POINTS_MS:
        g = (T - IN_MS) / 1000
        frame_no = round(g * FPS)
        run(["-i", "export.mp4", "-vf", f"select=eq(n\\,{frame_no})", "-fps_mode", "passthrough",
             "-frames:v", "1", f"ref_{T}.png"])
        ref = read_frame(f"ref_{T}.png")
        variants = {
            "A": ["-ss", f"{T / 1000}", "-copyts", "-i", "src.mp4", "-vf",
                  f"trim=start={IN_MS / 1000},setpts=PTS-STARTPTS,{tail()}"],
            "B": ["-i", "src.mp4", "-vf",
                  f"trim=start={IN_MS / 1000}:end={OUT_MS / 1000},setpts=PTS-STARTPTS,{tail()}",
                  "-ss", f"{g}"],
            "C": ["-ss", f"{T / 1000}", "-copyts", "-i", "src.mp4", "-vf",
                  f"trim=start={IN_MS / 1000},setpts=PTS-{IN_MS / 1000}/TB,{tail()}"],
            "D": ["-ss", f"{T / 1000}", "-i", "src.mp4", "-vf",
                  f"setpts=PTS+{g}/TB,{tail()}"],
        }
        for name, args in variants.items():
            out = f"snap_{name}_{T}.png"
            try:
                secs = run([*args, "-frames:v", "1", out])
            except subprocess.CalledProcessError as e:
                results.setdefault(name, {})[str(T)] = {"error": str(e)}
                continue
            snap = read_frame(out)
            sub = np.abs(snap[SUB_ROWS[0]:SUB_ROWS[1]] - ref[SUB_ROWS[0]:SUB_ROWS[1]]).mean()
            full = np.abs(snap - ref).mean()
            strong = (np.abs(snap[SUB_ROWS[0]:SUB_ROWS[1]] - ref[SUB_ROWS[0]:SUB_ROWS[1]])
                      .max(axis=2) > 64).mean() * 100
            run(["-i", out, "-i", f"ref_{T}.png", "-filter_complex",
                 "[0]scale=540:960[a];[1]scale=540:960[b];[a][b]hstack", f"cmp_{name}_{T}.png"])
            results.setdefault(name, {})[str(T)] = {
                "sub_mad": round(float(sub), 3), "full_mad": round(float(full), 3),
                "sub_strong_pct": round(float(strong), 3),
                "seconds": round(secs, 3)}

    print(f"Экспорт 12 с: {t_export:.2f} с")
    print(f"{'вариант':8}" + "".join(f"{p:>26}" for p in POINTS_MS))
    for name, per in results.items():
        cells = []
        for p in POINTS_MS:
            r = per.get(str(p), {})
            cells.append(f"{'ошибка':>26}" if "error" in r else
                         f"{r['sub_strong_pct']:>7}% /{r['sub_mad']:>7} /{r['seconds']:>6}с")
        print(f"{name:8}" + "".join(cells))
    print("(доля пикселей области субтитров с разницей > 64 / средняя разница там же / "
          "время снимка)")
    (WORK / "results.json").write_text(
        json.dumps({"export_seconds": t_export, "points_ms": POINTS_MS, "in_ms": IN_MS,
                    "sub_rows_540x960": SUB_ROWS, "variants": results},
                   ensure_ascii=False, indent=2), encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
