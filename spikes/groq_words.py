# /// script
# requires-python = ">=3.12,<3.13"
# dependencies = ["httpx"]
# ///
"""Прототип 2: метки времени по словам у Groq `whisper-large-v3-turbo`.

Что нужно:
  * переменная окружения GROQ_API_KEY (ключ в файлы не пишется);
  * аудио или видео с речью (берутся первые 120 с);
  * файл разметки CSV `слово,начало_в_секундах` — 20 слов, начала отмечены вручную
    по волне (например, в Audacity). Слова пишутся как слышатся, регистр и знаки
    препинания не важны. Пример:
        привет,1.240
        ребята,1.610

Запуск:
  $env:GROQ_API_KEY = "..."      (PowerShell)
  uv run spikes/groq_words.py speech.mp4 --labels labels.csv [--language ru]

Критерии (план, этап 0):
  метки по словам есть; медианная ошибка начала ≤ 150 мс, максимальная ≤ 400 мс;
  ответ на 2 минуты ≤ 10 с.
Результат: spikes/out/groq/response.json, spikes/out/groq/result.json; при успехе копия
ответа в tests/fixtures/groq/verbose_words.json.
"""

from __future__ import annotations

import argparse
import csv
import json
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path
from statistics import median
from typing import Any

import httpx

ROOT = Path(__file__).resolve().parents[1]
OUT = Path(__file__).parent / "out" / "groq"
URL = "https://api.groq.com/openai/v1/audio/transcriptions"
MODEL = "whisper-large-v3-turbo"


def norm(word: str) -> str:
    return re.sub(r"[^\w]", "", word.lower().replace("ё", "е"))


def to_flac(src: Path, dst: Path) -> None:
    subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-i", str(src),
                    "-t", "120", "-vn", "-ac", "1", "-ar", "16000", "-c:a", "flac", str(dst)],
                   check=True)


def transcribe(flac: Path, key: str, language: str | None) -> tuple[dict[str, Any], float]:
    data: list[tuple[str, str]] = [
        ("model", MODEL), ("response_format", "verbose_json"),
        ("timestamp_granularities[]", "word"), ("timestamp_granularities[]", "segment"),
        ("temperature", "0"),
    ]
    if language:
        data.append(("language", language))
    t0 = time.perf_counter()
    with flac.open("rb") as f:
        r = httpx.post(URL, headers={"Authorization": f"Bearer {key}"}, data=data,
                       files={"file": (flac.name, f, "audio/flac")}, timeout=120)
    elapsed = time.perf_counter() - t0
    if r.status_code != 200:
        print(f"Ошибка {r.status_code}: {r.text[:500]}")
        r.raise_for_status()
    return r.json(), elapsed


def compare(words: list[dict[str, Any]], labels: list[tuple[str, float]]) -> dict[str, Any]:
    errors: list[dict[str, Any]] = []
    for text, start in labels:
        cands = [w for w in words if norm(w["word"]) == norm(text)]
        if not cands:
            errors.append({"word": text, "label_s": start, "found": False})
            continue
        best = min(cands, key=lambda w: abs(float(w["start"]) - start))
        errors.append({"word": text, "label_s": start, "whisper_s": best["start"], "found": True,
                       "error_ms": round(abs(float(best["start"]) - start) * 1000)})
    found = [e["error_ms"] for e in errors if e["found"]]
    return {"labels": len(labels), "matched": len(found),
            "median_ms": median(found) if found else None,
            "max_ms": max(found) if found else None, "details": errors}


def main() -> int:
    sys.stdout.reconfigure(encoding="utf-8")  # type: ignore[attr-defined]
    ap = argparse.ArgumentParser()
    ap.add_argument("audio", type=Path)
    ap.add_argument("--labels", type=Path)
    ap.add_argument("--language", default=None)
    args = ap.parse_args()
    key = os.environ.get("GROQ_API_KEY")
    if not key:
        print("Нет GROQ_API_KEY в окружении")
        return 2
    OUT.mkdir(parents=True, exist_ok=True)
    flac = OUT / "speech_120s.flac"
    to_flac(args.audio, flac)
    print(f"FLAC: {flac.stat().st_size / 1e6:.2f} МБ")

    resp, elapsed = transcribe(flac, key, args.language)
    (OUT / "response.json").write_text(json.dumps(resp, ensure_ascii=False, indent=2),
                                       encoding="utf-8")
    words = resp.get("words") or []
    segments = resp.get("segments") or []
    result: dict[str, Any] = {
        "model": MODEL, "elapsed_s": round(elapsed, 2), "language": resp.get("language"),
        "duration_s": resp.get("duration"), "has_word_timestamps": bool(words),
        "words": len(words), "segments": len(segments),
        "word_keys": sorted(words[0].keys()) if words else None,
        "segment_keys": sorted(segments[0].keys()) if segments else None,
    }
    print(f"Ответ за {elapsed:.2f} с; слов с метками: {len(words)}; сегментов: {len(segments)}")

    passed = bool(words) and elapsed <= 10
    if args.labels and words:
        with args.labels.open(encoding="utf-8-sig") as f:
            labels = [(row[0].strip(), float(row[1])) for row in csv.reader(f) if len(row) >= 2]
        cmp = compare(words, labels)
        result["comparison"] = cmp
        print(f"Разметка: найдено {cmp['matched']} из {cmp['labels']}; "
              f"медиана {cmp['median_ms']} мс, максимум {cmp['max_ms']} мс")
        passed = (passed and cmp["matched"] == cmp["labels"]
                  and cmp["median_ms"] is not None and cmp["median_ms"] <= 150
                  and cmp["max_ms"] <= 400)
    elif not args.labels:
        print("Разметки нет — точность меток не проверена")
        passed = False
    result["passed"] = passed
    (OUT / "result.json").write_text(json.dumps(result, ensure_ascii=False, indent=2),
                                     encoding="utf-8")
    if words:
        fx = ROOT / "tests" / "fixtures" / "groq"
        fx.mkdir(parents=True, exist_ok=True)
        shutil.copy(OUT / "response.json", fx / "verbose_words.json")
    print(f"Итог: {'прошёл' if passed else 'не прошёл'}. {OUT / 'result.json'}")
    return 0 if passed else 1


if __name__ == "__main__":
    sys.exit(main())
