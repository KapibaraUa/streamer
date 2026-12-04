"""Job Object: дочерние процессы завершаются вместе с приложением."""

from __future__ import annotations

import subprocess
import sys
import time

import pytest

from streamer import winproc

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="только Windows")

SLEEPER = [sys.executable, "-c", "import time; time.sleep(60)"]


def test_closing_job_kills_children() -> None:
    job = winproc.JobObject()
    proc = subprocess.Popen(SLEEPER)
    try:
        job.assign(proc.pid)
        assert proc.poll() is None
        job.close()
        deadline = time.monotonic() + 5
        while proc.poll() is None and time.monotonic() < deadline:
            time.sleep(0.05)
        assert proc.poll() is not None, "процесс должен завершиться при закрытии Job Object"
    finally:
        if proc.poll() is None:
            proc.kill()


async def test_spawn_assigns_to_app_job() -> None:
    winproc.init_job()
    try:
        proc = await winproc.spawn(SLEEPER)
        assert proc.returncode is None
        winproc.close_job()
        await __import__("asyncio").wait_for(proc.wait(), 5)
        assert proc.returncode is not None
    finally:
        winproc.close_job()


def test_single_instance() -> None:
    name = f"Local\\StreamerTest{time.time_ns()}"
    first = winproc.SingleInstance(name)
    second = winproc.SingleInstance(name)
    try:
        assert first.acquired
        assert not second.acquired
    finally:
        second.release()
        first.release()
