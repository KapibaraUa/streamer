# /// script
# requires-python = ">=3.12,<3.13"
# dependencies = ["httpx", "websockets", "streamlink"]
# ///
"""Прототип 1: чат Kick и плейлист Kick с домашнего IP.

Веб-клиент Kick (декабрь 2026) читает чат не через Pusher, а через Centrifugo:
  1. GET  https://kick.com/api/v2/channels/<slug>                      -> id канала, chatroom.id
  2. POST https://web.kick.com/api/v1/realtime/channels/<id>/chat/connection
         {"client": {"id": <uuid>, "type": "web"},
          "capabilities": {"accepted_providers": [{"provider": "centrifugo"}]}}
                                                                        -> адрес WebSocket
  3. POST https://web.kick.com/api/v1/realtime/auth/connection {"client_id": <uuid>}
                                                                        -> гостевой JWT
  4. WebSocket (JSON-протокол Centrifugo):
         {"id": 1, "connect": {"token": <jwt>, "name": "js"}}
         {"id": 2, "subscribe": {"channel": "chatrooms.<chatroom_id>.v2"}}
     Сервер шлёт "{}" (ping) — ответ "{}". Сообщение чата:
         {"push": {"channel": ..., "pub": {"data": {"event": "App\\Events\\ChatMessageEvent",
                                                   "data": "<JSON-строка с created_at, content>"}}}}

Прототип проверяет каждый шаг, считает сообщения и (опционально) опрашивает
плейлист Kick через streamlink, чтобы увидеть блокировки Cloudflare.

Запуск:
  uv run spikes/kick_chat.py [slug ...] [--minutes 5] [--poll-minutes 180]
Без slug перебирает список популярных каналов и берёт первый, который в эфире.
Результат: spikes/out/kick_chat_<slug>.json и сводка в консоли.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
import time
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any

import httpx
import websockets

OUT = Path(__file__).parent / "out"
WEB_API = "https://web.kick.com/api/v1/realtime"
POPULAR = ["adinross", "xqc", "amouranth", "trainwreckstv", "roshtein", "classybeef",
           "westcol", "elzeein", "suspendas", "iceposeidon"]

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
    ),
    "Accept": "application/json, text/plain, */*",
    "Accept-Language": "en-US,en;q=0.9",
    "Origin": "https://kick.com",
    "Referer": "https://kick.com/",
}


def describe(resp: httpx.Response) -> dict[str, Any]:
    return {
        "status": resp.status_code,
        "cf_mitigated": resp.headers.get("cf-mitigated"),
        "server": resp.headers.get("server"),
        "just_a_moment": "Just a moment" in resp.text,
        "body_head": resp.text[:200],
    }


def fetch_channel(c: httpx.Client, slug: str) -> dict[str, Any]:
    url = f"https://kick.com/api/v2/channels/{slug}"
    t0 = time.perf_counter()
    resp = c.get(url)
    res: dict[str, Any] = {"url": url, "elapsed_s": round(time.perf_counter() - t0, 3),
                           "response": describe(resp), "ok": False}
    if resp.status_code == 200:
        data = resp.json()
        res.update(ok=True, channel_id=data.get("id"),
                   chatroom_id=(data.get("chatroom") or {}).get("id"),
                   is_live=bool(data.get("livestream")),
                   json_paths={"channel_id": "id", "chatroom_id": "chatroom.id",
                               "is_live": "livestream != null"})
    return res


def realtime_connection(c: httpx.Client, channel_id: int) -> dict[str, Any]:
    client_id = str(uuid.uuid4())
    res: dict[str, Any] = {"client_id": client_id}
    r = c.post(f"{WEB_API}/channels/{channel_id}/chat/connection",
               json={"client": {"id": client_id, "type": "web"},
                     "capabilities": {"accepted_providers": [{"provider": "pusher"},
                                                             {"provider": "centrifugo"}]}})
    res["connection_response"] = describe(r)
    if r.status_code != 200:
        return res
    conns = r.json()["data"]["connections"]
    res["providers"] = [x["provider"] for x in conns]
    centrifugo = next((x for x in conns if x["provider"] == "centrifugo"), None)
    if centrifugo:
        res["ws_url"] = centrifugo["credentials"]["url"]
    r = c.post(f"{WEB_API}/auth/connection", json={"client_id": client_id})
    res["auth_response"] = describe(r)
    if r.status_code == 200:
        res["token"] = r.json()["data"]["token"]
    return res


async def read_chat(ws_url: str, token: str, chatroom_id: int, minutes: float) -> dict[str, Any]:
    res: dict[str, Any] = {"channel": f"chatrooms.{chatroom_id}.v2"}
    messages = 0
    lags_ms: list[int] = []
    samples: list[dict[str, Any]] = []
    events: dict[str, int] = {}
    async with websockets.connect(ws_url, open_timeout=15,
                                  additional_headers={"Origin": "https://kick.com"}) as ws:
        await ws.send(json.dumps({"id": 1, "connect": {"token": token, "name": "js"}}))
        res["connect_reply"] = json.loads(await asyncio.wait_for(ws.recv(), 10))
        await ws.send(json.dumps({"id": 2, "subscribe": {"channel": res["channel"]}}))
        deadline = time.monotonic() + minutes * 60
        while time.monotonic() < deadline:
            try:
                raw = await asyncio.wait_for(ws.recv(), 5)
            except TimeoutError:
                continue
            for line in str(raw).splitlines():
                if line.strip() == "{}":
                    await ws.send("{}")
                    events["ping"] = events.get("ping", 0) + 1
                    continue
                msg = json.loads(line)
                if msg.get("id") == 2:
                    res["subscribe_reply"] = msg
                    continue
                pub = (msg.get("push") or {}).get("pub") or {}
                data = pub.get("data") or {}
                ev = data.get("event", "?")
                events[ev] = events.get(ev, 0) + 1
                if ev != "App\\Events\\ChatMessageEvent":
                    continue
                messages += 1
                payload = json.loads(data["data"]) if isinstance(data.get("data"), str) else data["data"]
                created = datetime.fromisoformat(payload["created_at"])
                lags_ms.append(int(time.time() * 1000 - created.timestamp() * 1000))
                if len(samples) < 3:
                    samples.append({"created_at": payload["created_at"],
                                    "keys": sorted(payload.keys()),
                                    "content_len": len(payload.get("content") or "")})
    lags_ms.sort()
    res.update(messages=messages, per_minute=round(messages / minutes, 1), events=events,
               samples=samples, ok=messages > 0,
               lag_ms_median=lags_ms[len(lags_ms) // 2] if lags_ms else None,
               note="created_at с точностью до секунды; задержка = часы ПК − created_at")
    return res


def poll_playlist(slug: str, minutes: float, interval_s: float) -> dict[str, Any]:
    import streamlink

    session = streamlink.Streamlink()
    url = f"https://kick.com/{slug}"
    polls: list[dict[str, Any]] = []
    deadline = time.monotonic() + minutes * 60
    while True:
        entry: dict[str, Any] = {"t": time.strftime("%H:%M:%S")}
        t0 = time.perf_counter()
        try:
            streams = session.streams(url)
            entry["streams"] = sorted(streams.keys())
        except Exception as e:  # noqa: BLE001 — прототип: записываем любую ошибку
            msg = f"{type(e).__name__}: {e}"
            entry["error"] = msg[:300]
            entry["blocked"] = "403" in msg or "Just a moment" in msg or "cloudflare" in msg.lower()
        entry["elapsed_s"] = round(time.perf_counter() - t0, 2)
        polls.append(entry)
        print(f"    {entry['t']}: {entry.get('streams') or entry.get('error')}", flush=True)
        if time.monotonic() + interval_s > deadline:
            break
        time.sleep(interval_s)
    return {"streamlink_version": streamlink.__version__, "interval_s": interval_s,
            "polls": len(polls), "blocked": sum(1 for p in polls if p.get("blocked")),
            "errors": sum(1 for p in polls if "error" in p), "log": polls}


def main() -> int:
    sys.stdout.reconfigure(encoding="utf-8")  # type: ignore[attr-defined]
    ap = argparse.ArgumentParser()
    ap.add_argument("slugs", nargs="*")
    ap.add_argument("--minutes", type=float, default=5.0, help="сколько читать чат")
    ap.add_argument("--poll-minutes", type=float, default=0.0,
                    help="сколько опрашивать плейлист через streamlink (0 — не опрашивать)")
    ap.add_argument("--poll-interval", type=float, default=120.0)
    args = ap.parse_args()
    OUT.mkdir(parents=True, exist_ok=True)

    c = httpx.Client(headers=HEADERS, timeout=20, follow_redirects=True)
    candidates = args.slugs or POPULAR
    ch: dict[str, Any] = {}
    slug = candidates[0]
    print("[1] API канала")
    for slug in candidates:
        ch = fetch_channel(c, slug)
        print(f"    {slug}: статус {ch['response']['status']}, cf-mitigated="
              f"{ch['response']['cf_mitigated']}, в эфире={ch.get('is_live')}")
        if not ch["ok"] or ch.get("is_live") or args.slugs:
            break
    report: dict[str, Any] = {"slug": slug, "started": time.strftime("%Y-%m-%d %H:%M:%S"),
                              "channel_api": ch}
    ok = bool(ch.get("ok"))
    if ok:
        print("[2] Параметры подключения к чату")
        rt = realtime_connection(c, int(ch["channel_id"]))
        report["realtime"] = {k: v for k, v in rt.items() if k != "token"}
        print(f"    провайдеры={rt.get('providers')}, ws={rt.get('ws_url')}, "
              f"токен={'есть' if rt.get('token') else 'нет'}")
        ok = bool(rt.get("ws_url") and rt.get("token"))
        if ok:
            print(f"[3] Чат {args.minutes} мин")
            chat = asyncio.run(read_chat(rt["ws_url"], rt["token"], int(ch["chatroom_id"]),
                                         args.minutes))
            report["chat"] = chat
            print(f"    сообщений {chat['messages']} ({chat['per_minute']}/мин), "
                  f"медианная задержка {chat['lag_ms_median']} мс, ttl токена "
                  f"{chat['connect_reply'].get('connect', {}).get('ttl')} с")
            ok = chat["ok"]
    if args.poll_minutes > 0:
        print(f"[4] streamlink: {args.poll_minutes} мин, раз в {args.poll_interval} с")
        report["playlist_poll"] = poll_playlist(slug, args.poll_minutes, args.poll_interval)
        p = report["playlist_poll"]
        print(f"    опросов {p['polls']}, блокировок {p['blocked']}, ошибок {p['errors']}")
    path = OUT / f"kick_chat_{slug}.json"
    path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"Итог: {'работает' if ok else 'НЕ работает'}. Отчёт: {path}")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
