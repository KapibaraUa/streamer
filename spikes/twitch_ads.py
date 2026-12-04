# /// script
# requires-python = ">=3.12,<3.13"
# dependencies = ["httpx", "m3u8", "streamlink"]
# ///
"""Прототип 3: медиаплейлисты Twitch во время рекламы, кодеки и теги времени.

Что делает:
  1. Находит канал Twitch в эфире (из аргументов или из списка популярных).
  2. Получает ссылку на медиаплейлист через streamlink (как приложение: только URL).
  3. Каждые 2 с скачивает медиаплейлист, сохраняет каждый уникальный вариант в
     spikes/out/twitch_ads/<канал>/NNNN.m3u8 и разбирает его:
       - есть ли EXT-X-PROGRAM-DATE-TIME у сегментов;
       - EXT-X-DATERANGE с CLASS="twitch-stitched-ad" или ID "stitched-ad-*";
       - заголовок EXTINF (live / не live);
       - EXT-X-TWITCH-PREFETCH, EXT-X-MAP, EXT-X-DISCONTINUITY.
  4. Читает мультивариантный плейлист: CODECS каждого варианта.
  5. Копирует первый плейлист с рекламой в tests/fixtures/hls/twitch_ad_break.m3u8,
     а первый без рекламы — в tests/fixtures/hls/twitch_live.m3u8.

Реклама для анонимного зрителя обычно идёт сразу после получения ссылки (preroll),
поэтому прототип по умолчанию получает ссылку заново каждые --reresolve секунд.

Запуск:
  uv run spikes/twitch_ads.py [канал ...] [--minutes 6] [--reresolve 120]
"""

from __future__ import annotations

import argparse
import json
import re
import shutil
import sys
import time
from pathlib import Path
from typing import Any

import httpx
import m3u8
import streamlink

ROOT = Path(__file__).resolve().parents[1]
OUT = Path(__file__).parent / "out" / "twitch_ads"
FIXTURES = ROOT / "tests" / "fixtures" / "hls"
POPULAR = ["kaicenat", "xqc", "summit1g", "shroud", "zackrawrr", "jynxzi", "caseoh_",
           "ibai", "auronplay", "tarik", "esl_csgo", "lirik", "timthetatman", "loltyler1"]

AD_RE = re.compile(r'#EXT-X-DATERANGE:[^\n]*(CLASS="twitch-stitched-ad"|ID="stitched-ad-)')


def analyze(text: str) -> dict[str, Any]:
    pl = m3u8.loads(text)
    segs = pl.segments
    extinf_titles = sorted({(s.title or "").strip() for s in segs})
    pdt = [s.program_date_time for s in segs]
    return {
        "media_sequence": pl.media_sequence,
        "target_duration": pl.target_duration,
        "segments": len(segs),
        "with_program_date_time": sum(1 for p in pdt if p is not None),
        "extinf_titles": extinf_titles,
        "non_live_extinf": sum(1 for s in segs if (s.title or "").strip() not in ("live", "")),
        "ad_daterange": bool(AD_RE.search(text)),
        "prefetch": text.count("#EXT-X-TWITCH-PREFETCH"),
        "map": "#EXT-X-MAP" in text,
        "discontinuity": text.count("#EXT-X-DISCONTINUITY"),
        "daterange_classes": sorted(set(re.findall(r'CLASS="([^"]+)"', text))),
        "endlist": pl.is_endlist,
    }


def resolve(session: streamlink.Streamlink, channel: str) -> tuple[str, str, Any] | None:
    streams = session.streams(f"https://www.twitch.tv/{channel}")
    if not streams:
        return None
    for q in ("1080p60", "1080p", "720p60", "best"):
        if q in streams:
            st = streams[q]
            return q, st.url, getattr(st, "multivariant", None)
    return None


def variants(multivariant: Any) -> list[dict[str, Any]]:
    out = []
    for p in getattr(multivariant, "playlists", []) or []:
        info = p.stream_info
        out.append({"name": getattr(p, "media", None) and None, "resolution": info.resolution,
                    "codecs": info.codecs, "bandwidth": info.bandwidth,
                    "frame_rate": getattr(info, "frame_rate", None)})
    return out


def main() -> int:
    sys.stdout.reconfigure(encoding="utf-8")  # type: ignore[attr-defined]
    ap = argparse.ArgumentParser()
    ap.add_argument("channels", nargs="*")
    ap.add_argument("--minutes", type=float, default=6.0)
    ap.add_argument("--reresolve", type=float, default=120.0,
                    help="через сколько секунд получать ссылку заново (новый preroll)")
    args = ap.parse_args()

    session = streamlink.Streamlink()
    channel, found = None, None
    for ch in args.channels or POPULAR:
        try:
            found = resolve(session, ch)
        except Exception as e:  # noqa: BLE001
            print(f"  {ch}: ошибка {e}")
            continue
        print(f"  {ch}: {'в эфире' if found else 'офлайн'}", flush=True)
        if found:
            channel = ch
            break
    if not channel or not found:
        print("Нет канала в эфире")
        return 1

    out_dir = OUT / channel
    out_dir.mkdir(parents=True, exist_ok=True)
    quality, url, mv = found
    report: dict[str, Any] = {
        "channel": channel, "quality": quality, "streamlink_version": streamlink.__version__,
        "supported_codecs_default": "h264", "variants": variants(mv), "playlists": [],
        "resolves": 1,
    }
    print(f"Канал {channel}, качество {quality}")
    for v in report["variants"]:
        print(f"  вариант {v['resolution']} {v['codecs']}")

    client = httpx.Client(timeout=10, headers={"User-Agent": "Mozilla/5.0"})
    seen: set[str] = set()
    saved_ad = saved_live = False
    deadline = time.monotonic() + args.minutes * 60
    next_resolve = time.monotonic() + args.reresolve
    n = 0
    while time.monotonic() < deadline:
        if time.monotonic() >= next_resolve:
            again = resolve(session, channel)
            if again:
                quality, url, _ = again
                report["resolves"] += 1
                print(f"  [{time.strftime('%H:%M:%S')}] новая ссылка")
            next_resolve = time.monotonic() + args.reresolve
        try:
            text = client.get(url).text
        except httpx.HTTPError as e:
            print(f"  ошибка плейлиста: {e}")
            time.sleep(2)
            continue
        if text in seen:
            time.sleep(2)
            continue
        seen.add(text)
        n += 1
        a = analyze(text)
        path = out_dir / f"{n:04d}.m3u8"
        path.write_text(text, encoding="utf-8")
        a["file"] = path.name
        a["t"] = time.strftime("%H:%M:%S")
        report["playlists"].append(a)
        is_ad = a["ad_daterange"] or a["non_live_extinf"] > 0
        if is_ad:
            print(f"  [{a['t']}] РЕКЛАМА: seq {a['media_sequence']}, "
                  f"классы {a['daterange_classes']}, EXTINF {a['extinf_titles']}", flush=True)
        if is_ad and not saved_ad:
            FIXTURES.mkdir(parents=True, exist_ok=True)
            shutil.copy(path, FIXTURES / "twitch_ad_break.m3u8")
            saved_ad = True
        if not is_ad and not saved_live and a["segments"] > 0:
            FIXTURES.mkdir(parents=True, exist_ok=True)
            shutil.copy(path, FIXTURES / "twitch_live.m3u8")
            saved_live = True
        time.sleep(2)

    pls = report["playlists"]
    summary = {
        "unique_playlists": len(pls),
        "with_ads": sum(1 for p in pls if p["ad_daterange"] or p["non_live_extinf"]),
        "all_segments_have_pdt": all(p["with_program_date_time"] == p["segments"] for p in pls),
        "prefetch_seen": any(p["prefetch"] for p in pls),
        "map_seen": any(p["map"] for p in pls),
        "extinf_titles": sorted({t for p in pls for t in p["extinf_titles"]}),
        "daterange_classes": sorted({c for p in pls for c in p["daterange_classes"]}),
        "fixture_ad_saved": saved_ad,
        "fixture_live_saved": saved_live,
    }
    report["summary"] = summary
    (out_dir / "report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2,
                                                    default=str), encoding="utf-8")
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0 if saved_ad else 2


if __name__ == "__main__":
    sys.exit(main())
