"""Получение ссылки на медиаплейлист через `streamlink` и проверка эфира.

Для Kick сначала идёт свой запрос к API канала (spikes/RESULTS.md, прототип 1): он же
говорит, идёт ли эфир, и даёт ID чат-комнаты. `streamlink` вызывается в потоке-исполнителе.
"""

from __future__ import annotations

import asyncio
import logging
import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

import httpx

from streamer.capture.errors import cloudflare_block
from streamer.capture.hls_reader import USER_AGENT

log = logging.getLogger(__name__)

KICK_CHANNEL_API = "https://kick.com/api/v2/channels/{slug}"
DEFAULT_QUALITY = ("1080p60", "1080p", "720p60", "best")

_URL_RE = re.compile(
    r"^(?:https?://)?(?:www\.|m\.)?(?P<host>twitch\.tv|kick\.com)/(?P<slug>[A-Za-z0-9_]{2,40})/?"
    r"(?:[?#].*)?$")


@dataclass(frozen=True)
class ChannelRef:
    platform: str
    slug: str
    url: str


def parse_channel_url(url: str) -> ChannelRef | None:
    m = _URL_RE.match(url.strip())
    if not m:
        return None
    platform = "twitch" if m["host"] == "twitch.tv" else "kick"
    slug = m["slug"].lower()
    if platform == "twitch" and slug in {"directory", "videos", "settings", "downloads"}:
        return None
    return ChannelRef(platform, slug, f"https://{m['host']}/{slug}")


# --- результат ---

@dataclass(frozen=True)
class Live:
    playlist_url: str
    quality: str
    kick_chatroom_id: int | None = None


@dataclass(frozen=True)
class Offline:
    kick_chatroom_id: int | None = None


@dataclass(frozen=True)
class Blocked:
    reason: str


@dataclass(frozen=True)
class Error:
    message: str


ResolveResult = Live | Offline | Blocked | Error


# --- Kick API ---

@dataclass(frozen=True)
class KickChannel:
    channel_id: int
    chatroom_id: int | None
    live: bool
    display_name: str | None


async def fetch_kick_channel(
        slug: str, client: httpx.AsyncClient | None = None) -> KickChannel | Blocked | Error:
    own = client is None
    c = client or httpx.AsyncClient(timeout=10, follow_redirects=True)
    try:
        r = await c.get(KICK_CHANNEL_API.format(slug=slug),
                        headers={"User-Agent": USER_AGENT, "Accept": "application/json"})
    except httpx.HTTPError as e:
        return Error(f"Kick API: {type(e).__name__}")
    finally:
        if own:
            await c.aclose()
    reason = cloudflare_block(r.status_code, r.headers, r.text)
    if reason:
        return Blocked(reason)
    if r.status_code == 404:
        return Error("Kick: канал не найден")
    if r.status_code != 200:
        return Error(f"Kick API: HTTP {r.status_code}")
    try:
        data = r.json()
        chatroom = data.get("chatroom") or {}
        user = data.get("user") or {}
        return KickChannel(channel_id=int(data["id"]),
                           chatroom_id=int(chatroom["id"]) if chatroom.get("id") else None,
                           live=data.get("livestream") is not None,
                           display_name=user.get("username"))
    except (ValueError, KeyError, TypeError) as e:
        return Error(f"Kick API: неожиданный ответ ({e})")


# --- streamlink ---

StreamsFn = Callable[[str], Mapping[str, Any]]


def _streamlink_streams(url: str) -> Mapping[str, Any]:
    from streamlink.session.session import Streamlink

    session = Streamlink()
    streams: Mapping[str, Any] = session.streams(url)
    return streams


def pick_quality(streams: Mapping[str, Any], prefs: Sequence[str]) -> str | None:
    for q in prefs:
        if q in streams:
            return q
    return "best" if "best" in streams else None


def _blocked_from_error(text: str) -> str | None:
    if "403" in text and ("cloudflare" in text.lower() or "Just a moment" in text
                          or "cf-mitigated" in text):
        return f"Cloudflare: {text[:200]}"
    return None


async def resolve(channel: Mapping[str, Any], *, streams_fn: StreamsFn = _streamlink_streams,
                  client: httpx.AsyncClient | None = None) -> ResolveResult:
    platform = channel["platform"]
    prefs = channel.get("quality_prefs") or DEFAULT_QUALITY
    chatroom: int | None = None
    if platform == "kick":
        kc = await fetch_kick_channel(channel["slug"], client)
        if isinstance(kc, Blocked | Error):
            return kc
        chatroom = kc.chatroom_id
        if not kc.live:
            return Offline(kick_chatroom_id=chatroom)
    try:
        streams = await asyncio.to_thread(streams_fn, channel["url"])
    except Exception as e:  # streamlink: PluginError, NoPluginError, ошибки сети
        text = f"{type(e).__name__}: {e}"
        reason = _blocked_from_error(text) if platform == "kick" else None
        if reason:
            return Blocked(reason)
        return Error(text[:300])
    if not streams:
        return Offline(kick_chatroom_id=chatroom)
    quality = pick_quality(streams, prefs)
    if quality is None:
        return Error(f"нет подходящего качества среди {sorted(streams)}")
    url = getattr(streams[quality], "url", None)
    if not isinstance(url, str):
        return Error(f"поток {quality} не HLS")
    return Live(playlist_url=url, quality=quality, kick_chatroom_id=chatroom)
