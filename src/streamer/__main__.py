"""Точка входа.

Порядок запуска: пути → логи → база и миграции → настройки → Job Object →
фоновый поток `core` (один цикл asyncio: uvicorn, шина событий, позже — каналы и
очередь задач) → трей в главном потоке. Трей обращается к `core` через
`asyncio.run_coroutine_threadsafe`. Каналы запускаются в `core` до сервера и
останавливаются после него.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import json
import logging
import os
import sys
import threading
import time
import webbrowser
from collections.abc import Callable
from typing import Any

import httpx
import uvicorn

from streamer import __version__, config, logging_setup, paths, winproc
from streamer.assets import builtin
from streamer.assets.library import AssetLibrary
from streamer.capture.buffer import Buffer
from streamer.capture.channel_worker import WorkerDeps
from streamer.capture.manager import CaptureManager
from streamer.clips.extractor import Extractor
from streamer.db import Database
from streamer.events import EventBus
from streamer.render import encoders
from streamer.render.jobs import JobQueue
from streamer.render.service import RenderService
from streamer.web.app import AppContext, create_app
from streamer.web.security import Security

log = logging.getLogger("streamer")

MUTEX_NAME = "Local\\StreamerClipperSingleInstance"
LOOP_LAG_WARN_S = 0.5


def _loop_exception(loop: asyncio.AbstractEventLoop, context: dict[str, Any]) -> None:
    """Обрыв соединения браузером при закрытии сокета Proactor — не ошибка приложения."""
    if isinstance(context.get("exception"), ConnectionResetError):
        log.debug("соединение сброшено клиентом: %s", context.get("message"))
        return
    loop.default_exception_handler(context)


class Core(threading.Thread):
    """Поток с единственным циклом asyncio приложения."""

    def __init__(self, ctx: AppContext, port: int) -> None:
        super().__init__(name="core", daemon=True)
        self.ctx = ctx
        self.port = port
        self.loop: asyncio.AbstractEventLoop | None = None
        self.server: uvicorn.Server | None = None
        self.failed: BaseException | None = None
        self.capture: CaptureManager | None = None
        self.on_recording: Callable[[bool], None] | None = None
        self._probe: asyncio.Task[Any] | None = None

    def run(self) -> None:
        loop = asyncio.new_event_loop()  # ProactorEventLoop на Windows
        asyncio.set_event_loop(loop)
        loop.set_exception_handler(_loop_exception)
        self.loop = loop
        self.ctx.bus.bind(loop)
        cfg = uvicorn.Config(create_app(self.ctx), host="127.0.0.1", port=self.port,
                             log_config=None, access_log=False, lifespan="off",
                             ws="auto")
        self.server = uvicorn.Server(cfg)
        try:
            loop.run_until_complete(self._main())
        except BaseException as e:
            self.failed = e
            log.exception("поток core завершился с ошибкой")
        finally:
            loop.close()

    @property
    def paused(self) -> bool:
        return self.capture is not None and self.capture.paused

    def _build_capture(self) -> CaptureManager:
        ctx = self.ctx
        buffer = Buffer(ctx.db, paths.buffer_dir())
        deps = WorkerDeps(db=ctx.db, buffer=buffer, bus=ctx.bus,
                          live_poll_s=lambda: float(ctx.settings.live_poll_s), dev=ctx.dev)
        manager = CaptureManager(deps, lambda: ctx.settings)
        ctx.capture = manager
        ctx.extractor = Extractor(ctx.db, buffer, ctx.bus, lambda: ctx.settings,
                                  template=lambda: builtin.default_template(ctx.db))
        ctx.channel_statuses = manager.statuses
        return manager

    async def _build_render(self) -> JobQueue:
        """Очередь задач, библиотека ассетов, рендер; встроенный шаблон; проба кодировщиков."""
        ctx = self.ctx
        jobs = JobQueue(ctx.db, ctx.bus)
        library = AssetLibrary(ctx.db, submit=jobs.submit)
        ctx.jobs, ctx.library = jobs, library
        ctx.render = RenderService(ctx.db, ctx.bus, jobs, library, lambda: ctx.settings)
        try:
            await builtin.ensure(ctx.db, library)
        except Exception:
            log.exception("встроенный шаблон не установлен")
        self._probe = await encoders.probe_in_background(ctx.db)
        await jobs.start()
        return jobs

    async def _main(self) -> None:
        assert self.server is not None
        jobs = await self._build_render()
        self.capture = self._build_capture()
        await self.capture.start()
        tasks = [asyncio.create_task(self._lag_monitor()),
                 asyncio.create_task(self._recording_monitor())]
        try:
            await self.server.serve()
        finally:
            for t in tasks:
                t.cancel()
            for t in tasks:
                with contextlib.suppress(asyncio.CancelledError):
                    await t
            await self.capture.stop()
            await jobs.stop()
            if self._probe is not None:
                self._probe.cancel()

    async def _recording_monitor(self) -> None:
        """Значок трея: красный, пока хотя бы один канал пишет."""
        shown: bool | None = None
        while True:
            rec = self.capture is not None and self.capture.is_recording()
            if rec != shown and self.on_recording is not None:
                shown = rec
                self.on_recording(rec)
            await asyncio.sleep(2.0)

    def toggle_pause(self) -> None:
        if self.loop is None or self.capture is None:
            return
        coro = self.capture.resume_all() if self.capture.paused else self.capture.pause_all()
        asyncio.run_coroutine_threadsafe(coro, self.loop).result(15)

    async def _lag_monitor(self) -> None:
        loop = asyncio.get_running_loop()
        while True:
            start = loop.time()
            await asyncio.sleep(1.0)
            lag = loop.time() - start - 1.0
            if lag > LOOP_LAG_WARN_S:
                log.warning("задержка цикла asyncio %.0f мс", lag * 1000)

    def wait_started(self, timeout: float = 15.0) -> bool:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if self.server is not None and self.server.started:
                return True
            if not self.is_alive():
                return False
            time.sleep(0.05)
        return False

    def stop(self, timeout: float = 10.0) -> None:
        if self.server is not None:
            self.server.should_exit = True
        self.join(timeout)


def parse_args(argv: list[str] | None) -> argparse.Namespace:
    ap = argparse.ArgumentParser(prog="streamer")
    ap.add_argument("--dev", action="store_true",
                    help="режим разработки: интерфейс с dev-сервера Vite, браузер не открывается")
    ap.add_argument("--port", type=int, help="порт на время запуска (перекрывает настройку)")
    ap.add_argument("--no-tray", action="store_true", help="без значка в трее (Ctrl+C — выход)")
    ap.add_argument("--no-browser", action="store_true",
                    help="не открывать браузер при запуске, только напечатать ссылку входа")
    ap.add_argument("--version", action="version", version=__version__)
    return ap.parse_args(argv)


def write_instance(port: int, secret: str) -> None:
    """`instance.json` лежит в `%LOCALAPPDATA%\\Streamer` — доступ только у пользователя."""
    path = paths.instance_file()
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps({"port": port, "secret": secret, "pid": os.getpid()}),
                   encoding="utf-8")
    tmp.replace(path)


def open_from_second_instance() -> int:
    """Второй запуск: получить ссылку входа у работающего экземпляра и открыть браузер."""
    try:
        info: dict[str, Any] = json.loads(paths.instance_file().read_text(encoding="utf-8"))
        port = int(info["port"])
        r = httpx.post(f"http://127.0.0.1:{port}/internal/login-url",
                       headers={"X-Instance-Secret": info["secret"],
                                "Origin": f"http://127.0.0.1:{port}"}, timeout=5)
        r.raise_for_status()
        webbrowser.open(r.json()["url"])
        return 0
    except (OSError, ValueError, KeyError, httpx.HTTPError) as e:
        print(f"Приложение уже запущено, но открыть интерфейс не удалось: {e}", file=sys.stderr)
        return 1


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    paths.ensure_dirs()
    instance = winproc.SingleInstance(MUTEX_NAME)
    if not instance.acquired:
        return open_from_second_instance()

    logging_setup.setup(paths.logs_dir(), console=args.dev)
    log.info("запуск %s (dev=%s)", __version__, args.dev)
    db = Database(paths.db_path())
    db.open_sync()
    settings = db.call_sync(config.load)
    port = args.port or settings.port
    winproc.init_job()

    bus = EventBus()
    security = Security(db, port, dev=args.dev)
    security.load_sessions_sync()
    ctx = AppContext(db=db, settings=settings, bus=bus, security=security, dev=args.dev)
    core = Core(ctx, port)
    core.start()
    exit_code = 0
    try:
        if not core.wait_started():
            log.error("сервер не запустился (порт %s занят?)", port)
            print(f"Не удалось запустить сервер на 127.0.0.1:{port}. Подробности в логе: "
                  f"{paths.logs_dir()}", file=sys.stderr)
            return 1
        write_instance(port, security.instance_secret)
        login = security.new_login_url()
        if args.dev or args.no_browser:
            print(f"Вход в интерфейс: {login}", flush=True)
        else:
            webbrowser.open(login)

        if args.no_tray:
            with contextlib.suppress(KeyboardInterrupt):
                while core.is_alive():
                    core.join(0.5)
        else:
            from streamer.tray import Tray

            def open_ui() -> None:
                webbrowser.open(security.new_login_url())

            tray = Tray(on_open=open_ui, on_toggle_pause=core.toggle_pause,
                        is_paused=lambda: core.paused, on_exit=lambda: None)
            core.on_recording = tray.set_recording
            tray.run()
    finally:
        core.stop()
        winproc.close_job()
        db.close()
        with contextlib.suppress(OSError):
            paths.instance_file().unlink()
        instance.release()
        log.info("выход")
    return exit_code


if __name__ == "__main__":
    sys.exit(main())
