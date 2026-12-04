"""Защита локального сервера: Host, Origin, cookie, одноразовые коды."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from urllib.parse import urlsplit

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from streamer import config
from streamer.db import Database
from streamer.events import EventBus
from streamer.web.app import AppContext, create_app
from streamer.web.security import CODE_TTL_S, Security

PORT = 8765
BASE = f"http://127.0.0.1:{PORT}"
ORIGIN = {"origin": BASE}
WS_URL = f"ws://127.0.0.1:{PORT}/ws"


class Clock:
    def __init__(self) -> None:
        self.t = 1_000_000.0

    def __call__(self) -> float:
        return self.t


@pytest.fixture
def clock() -> Clock:
    return Clock()


def make_ctx(db: Database, tmp_path: Path, clock: Clock, dev: bool = False) -> AppContext:
    dist = tmp_path / "dist"
    dist.mkdir(exist_ok=True)
    (dist / "index.html").write_text("<!doctype html><title>ui</title>", encoding="utf-8")
    sec = Security(db, PORT, dev=dev, clock=clock)
    sec.load_sessions_sync()
    return AppContext(db=db, settings=db.call_sync(config.load), bus=EventBus(), security=sec,
                      dev=dev, web_dist=dist,
                      channel_statuses=lambda: [{"id": 1, "state": "offline"}])


@pytest.fixture
def ctx(db: Database, tmp_path: Path, clock: Clock) -> AppContext:
    return make_ctx(db, tmp_path, clock)


@pytest.fixture
def client(ctx: AppContext) -> Iterator[TestClient]:
    with TestClient(create_app(ctx), base_url=BASE) as c:
        yield c


def login_path(sec: Security) -> str:
    parts = urlsplit(sec.new_login_url())
    return f"{parts.path}?{parts.query}"


def login(client: TestClient, ctx: AppContext) -> None:
    r = client.get(login_path(ctx.security), follow_redirects=False)
    assert r.status_code == 303
    assert "sid" in client.cookies


def test_foreign_host_rejected(client: TestClient) -> None:
    r = client.get("/api/health", headers={"host": "evil.example"})
    assert r.status_code == 400
    assert r.json()["error"] == "bad_host"


def test_dns_rebinding_host_with_our_port_rejected(client: TestClient) -> None:
    r = client.get("/api/health", headers={"host": f"evil.example:{PORT}"})
    assert r.status_code == 400


def test_localhost_host_allowed(client: TestClient, ctx: AppContext) -> None:
    login(client, ctx)
    r = client.get("/api/health", headers={"host": f"localhost:{PORT}"})
    assert r.status_code == 200


def test_api_without_cookie_is_401(client: TestClient) -> None:
    r = client.get("/api/settings")
    assert r.status_code == 401
    assert r.json()["error"] == "unauthorized"


def test_page_without_cookie_shows_tray_hint(client: TestClient) -> None:
    r = client.get("/")
    assert r.status_code == 401
    assert "значок в трее" in r.text


def test_login_sets_cookie_and_opens_api(client: TestClient, ctx: AppContext) -> None:
    r = client.get(login_path(ctx.security), follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/"
    cookie = r.headers["set-cookie"]
    assert "HttpOnly" in cookie and "SameSite=Strict" in cookie and "Path=/" in cookie
    assert client.get("/api/settings").status_code == 200
    assert client.get("/").status_code == 200


def test_code_cannot_be_used_twice(client: TestClient, ctx: AppContext) -> None:
    path = login_path(ctx.security)
    assert client.get(path, follow_redirects=False).status_code == 303
    client.cookies.clear()
    assert client.get(path, follow_redirects=False).status_code == 401


def test_code_expires_after_60s(client: TestClient, ctx: AppContext, clock: Clock) -> None:
    path = login_path(ctx.security)
    clock.t += CODE_TTL_S + 1
    assert client.get(path, follow_redirects=False).status_code == 401


def test_session_expires(client: TestClient, ctx: AppContext, clock: Clock) -> None:
    login(client, ctx)
    clock.t += 31 * 24 * 3600
    assert client.get("/api/settings").status_code == 401


def test_session_survives_restart(db: Database, tmp_path: Path, clock: Clock) -> None:
    ctx1 = make_ctx(db, tmp_path, clock)
    with TestClient(create_app(ctx1), base_url=BASE) as c1:
        login(c1, ctx1)
        sid = c1.cookies["sid"]
    ctx2 = make_ctx(db, tmp_path, clock)
    with TestClient(create_app(ctx2), base_url=BASE, cookies={"sid": sid}) as c2:
        assert c2.get("/api/settings").status_code == 200


def test_mutating_request_needs_same_origin(client: TestClient, ctx: AppContext) -> None:
    login(client, ctx)
    body = {"grab_seconds": 90}
    assert client.put("/api/settings", json=body).status_code == 403
    r = client.put("/api/settings", json=body, headers={"origin": "https://evil.example"})
    assert r.status_code == 403
    assert r.json()["error"] == "bad_origin"
    r = client.put("/api/settings", json=body, headers=ORIGIN)
    assert r.status_code == 200
    assert r.json()["grab_seconds"] == 90


def test_websocket_foreign_origin_rejected(client: TestClient, ctx: AppContext) -> None:
    login(client, ctx)
    with pytest.raises(WebSocketDisconnect) as exc, \
            client.websocket_connect(WS_URL, headers={"origin": "https://evil.example"}):
        pass
    assert exc.value.code == 4403


def test_websocket_without_cookie_rejected(client: TestClient) -> None:
    with pytest.raises(WebSocketDisconnect) as exc, \
            client.websocket_connect(WS_URL, headers=ORIGIN):
        pass
    assert exc.value.code == 4401


def test_websocket_sends_channel_statuses(client: TestClient, ctx: AppContext) -> None:
    login(client, ctx)
    with client.websocket_connect(WS_URL, headers=ORIGIN) as ws:
        msg = ws.receive_json()
    assert msg == {"type": "channel_status", "payload": {"id": 1, "state": "offline"}}


def test_internal_login_url_needs_secret(client: TestClient, ctx: AppContext) -> None:
    r = client.post("/internal/login-url", headers={**ORIGIN, "x-instance-secret": "wrong"})
    assert r.status_code == 401
    r = client.post("/internal/login-url",
                    headers={**ORIGIN, "x-instance-secret": ctx.security.instance_secret})
    assert r.status_code == 200
    assert r.json()["url"].startswith(f"{BASE}/auth?code=")


def test_dev_mode_allows_vite_origin(db: Database, tmp_path: Path, clock: Clock) -> None:
    ctx = make_ctx(db, tmp_path, clock, dev=True)
    assert ctx.security.new_login_url().startswith("http://localhost:5173/auth?code=")
    with TestClient(create_app(ctx), base_url="http://localhost:5173") as c:
        login(c, ctx)
        r = c.put("/api/settings", json={"grab_seconds": 60},
                  headers={"origin": "http://localhost:5173"})
        assert r.status_code == 200


def test_settings_validation_error(client: TestClient, ctx: AppContext) -> None:
    login(client, ctx)
    r = client.put("/api/settings", json={"grab_seconds": 5}, headers=ORIGIN)
    assert r.status_code == 422
    assert r.json()["error"] == "validation"
    r = client.put("/api/settings", json={"no_such_key": 1}, headers=ORIGIN)
    assert r.status_code == 422
