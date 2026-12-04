"""Защита локального сервера от чужих сайтов в браузере и от других пользователей ПК.

* `Host` — только `127.0.0.1:<порт>` и `localhost:<порт>` (против DNS rebinding) → иначе 400.
* `Origin` того же адреса — для методов кроме `GET`/`HEAD` и для WebSocket → иначе 403.
* Вход: значок в трее открывает `/auth?code=<одноразовый>`; код живёт 60 с и
  используется один раз; сервер выдаёт cookie `sid` (`HttpOnly; SameSite=Strict`, 30 дней).
* `/api/*` и `/ws` без действующей `sid` → 401; страницы → текст «Откройте интерфейс
  через значок в трее».
* `--dev`: дополнительно `Host: localhost:5173` и `Origin: http://localhost:5173`
  (прокси Vite), ссылка входа ведёт на `http://localhost:5173/auth?code=…`.

Сессии хранятся в таблице `settings` (ключ `_sessions`) как SHA-256 от `sid`.
"""

from __future__ import annotations

import hashlib
import json
import secrets
import threading
import time
from collections.abc import Awaitable, Callable, MutableMapping
from typing import Any
from urllib.parse import parse_qs

from streamer import config
from streamer.db import Database

CODE_TTL_S = 60.0
SESSION_TTL_S = 30 * 24 * 3600.0
SESSIONS_KEY = "_sessions"
COOKIE_NAME = "sid"
DEV_UI_PORT = 5173
LOGIN_HINT = "Откройте интерфейс через значок в трее."

Scope = MutableMapping[str, Any]
Message = MutableMapping[str, Any]
Receive = Callable[[], Awaitable[Message]]
Send = Callable[[Message], Awaitable[None]]
ASGIApp = Callable[[Scope, Receive, Send], Awaitable[None]]


def _hash(sid: str) -> str:
    return hashlib.sha256(sid.encode()).hexdigest()


class Security:
    def __init__(self, db: Database, port: int, *, dev: bool = False,
                 clock: Callable[[], float] = time.time) -> None:
        self.db = db
        self.port = port
        self.dev = dev
        self.clock = clock
        self.instance_secret = secrets.token_urlsafe(32)
        self._codes: dict[str, float] = {}
        self._sessions: dict[str, float] = {}
        self._lock = threading.Lock()

    # --- адреса -------------------------------------------------------------

    def allowed_hosts(self) -> set[str]:
        hosts = {f"127.0.0.1:{self.port}", f"localhost:{self.port}"}
        if self.dev:
            hosts.add(f"localhost:{DEV_UI_PORT}")
        return hosts

    def allowed_origins(self) -> set[str]:
        origins = {f"http://127.0.0.1:{self.port}", f"http://localhost:{self.port}"}
        if self.dev:
            origins.add(f"http://localhost:{DEV_UI_PORT}")
        return origins

    def base_url(self) -> str:
        return f"http://localhost:{DEV_UI_PORT}" if self.dev else f"http://127.0.0.1:{self.port}"

    # --- одноразовые коды ---------------------------------------------------

    def new_login_url(self) -> str:
        code = secrets.token_urlsafe(32)
        now = self.clock()
        with self._lock:
            self._codes = {c: exp for c, exp in self._codes.items() if exp > now}
            self._codes[code] = now + CODE_TTL_S
        return f"{self.base_url()}/auth?code={code}"

    def consume_code(self, code: str) -> bool:
        with self._lock:
            expires = self._codes.pop(code, None)
        return expires is not None and expires > self.clock()

    # --- сессии -------------------------------------------------------------

    def load_sessions_sync(self) -> None:
        stored = self.db.call_sync(config.get_internal, SESSIONS_KEY, {}) or {}
        now = self.clock()
        with self._lock:
            self._sessions = {h: float(exp) for h, exp in stored.items() if float(exp) > now}

    async def create_session(self) -> str:
        sid = secrets.token_urlsafe(32)
        now = self.clock()
        with self._lock:
            self._sessions = {h: exp for h, exp in self._sessions.items() if exp > now}
            self._sessions[_hash(sid)] = now + SESSION_TTL_S
            snapshot = dict(self._sessions)
        await self.db.run(config.set_internal, SESSIONS_KEY, snapshot)
        return sid

    def session_valid(self, sid: str | None) -> bool:
        if not sid:
            return False
        with self._lock:
            expires = self._sessions.get(_hash(sid))
        return expires is not None and expires > self.clock()

    def check_instance_secret(self, value: str | None) -> bool:
        return bool(value) and secrets.compare_digest(value or "", self.instance_secret)


def _headers(scope: Scope) -> dict[str, str]:
    return {k.decode("latin-1").lower(): v.decode("latin-1") for k, v in scope.get("headers", [])}


def _cookie(headers: dict[str, str], name: str) -> str | None:
    for part in headers.get("cookie", "").split(";"):
        k, _, v = part.strip().partition("=")
        if k == name:
            return v
    return None


async def _respond(send: Send, status: int, body: bytes, content_type: str,
                   extra: list[tuple[bytes, bytes]] | None = None) -> None:
    headers = [(b"content-type", content_type.encode()),
               (b"content-length", str(len(body)).encode()),
               (b"cache-control", b"no-store"), *(extra or [])]
    await send({"type": "http.response.start", "status": status, "headers": headers})
    await send({"type": "http.response.body", "body": body})


async def _error(send: Send, status: int, code: str, message: str) -> None:
    body = json.dumps({"error": code, "message": message}, ensure_ascii=False).encode()
    await _respond(send, status, body, "application/json; charset=utf-8")


class SecurityMiddleware:
    """Чистый ASGI-слой: работает и для HTTP, и для WebSocket."""

    PUBLIC_PATHS = frozenset({"/auth", "/internal/login-url"})

    def __init__(self, app: ASGIApp, security: Security) -> None:
        self.app = app
        self.security = security

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        kind = scope["type"]
        if kind not in ("http", "websocket"):
            await self.app(scope, receive, send)
            return
        sec = self.security
        headers = _headers(scope)
        path: str = scope.get("path", "/")
        is_ws = kind == "websocket"

        if headers.get("host", "").lower() not in sec.allowed_hosts():
            await self._reject(scope, receive, send, 400, "bad_host", "Недопустимый Host")
            return

        method = scope.get("method", "GET")
        if (is_ws or method not in ("GET", "HEAD")) and \
                headers.get("origin") not in sec.allowed_origins():
            await self._reject(scope, receive, send, 403, "bad_origin", "Недопустимый Origin")
            return

        if path == "/auth" and not is_ws:
            await self._auth(scope, send)
            return

        if path not in self.PUBLIC_PATHS and \
                not sec.session_valid(_cookie(headers, COOKIE_NAME)):
            if is_ws or path.startswith("/api/") or path == "/api":
                await self._reject(scope, receive, send, 401, "unauthorized", LOGIN_HINT)
            else:
                await _respond(send, 401, LOGIN_HINT.encode(), "text/plain; charset=utf-8")
            return

        await self.app(scope, receive, send)

    async def _reject(self, scope: Scope, receive: Receive, send: Send, status: int,
                      code: str, message: str) -> None:
        if scope["type"] == "websocket":
            await receive()  # websocket.connect
            # Закрытие до accept: uvicorn отвечает на рукопожатие HTTP 403.
            await send({"type": "websocket.close", "code": 4000 + status})
            return
        await _error(send, status, code, message)

    async def _auth(self, scope: Scope, send: Send) -> None:
        query = parse_qs(scope.get("query_string", b"").decode())
        code = (query.get("code") or [""])[0]
        if not self.security.consume_code(code):
            await _respond(send, 401, ("Ссылка входа недействительна или устарела. "
                                       + LOGIN_HINT).encode(), "text/plain; charset=utf-8")
            return
        sid = await self.security.create_session()
        cookie = (f"{COOKIE_NAME}={sid}; HttpOnly; SameSite=Strict; Path=/; "
                  f"Max-Age={int(SESSION_TTL_S)}")
        await _respond(send, 303, b"", "text/plain",
                       [(b"location", b"/"), (b"set-cookie", cookie.encode())])
