"""Event-loop watchdog: staleness logic, checker thread, heartbeat loop, dump + exit handler."""

from __future__ import annotations

import asyncio
import threading
import time
from pathlib import Path

import pytest

from kelepir.ops import watchdog as wd


class FakeClock:
    def __init__(self) -> None:
        self.value = 1000.0

    def __call__(self) -> float:
        return self.value


def test_check_fires_once_after_stale() -> None:
    clock = FakeClock()
    fired: list[float] = []
    dog = wd.Watchdog(stale_s=120, on_stale=fired.append, clock=clock)
    assert dog.check() is False
    clock.value += 119
    assert dog.check() is False and not dog.is_stale()
    dog.beat()
    clock.value += 100
    assert dog.check() is False  # the beat reset the age
    clock.value += 25
    assert dog.check() is True and fired == [pytest.approx(125)]
    clock.value += 50
    assert dog.check() is True and len(fired) == 1  # fires only once


def test_thread_detects_a_stale_loop_quickly() -> None:
    fired = threading.Event()
    dog = wd.Watchdog(stale_s=0.15, check_interval_s=0.02, on_stale=lambda age: fired.set())
    dog.start()
    try:
        assert dog.running
        assert fired.wait(timeout=3.0), "watchdog did not fire"
    finally:
        dog.stop()
    assert not dog.running


def test_thread_stays_quiet_while_beating() -> None:
    fired = threading.Event()
    dog = wd.Watchdog(stale_s=0.3, check_interval_s=0.02, on_stale=lambda age: fired.set())
    dog.start()
    try:
        deadline = time.monotonic() + 0.8
        while time.monotonic() < deadline:
            dog.beat()
            time.sleep(0.03)
        assert not fired.is_set()
    finally:
        dog.stop()


async def test_heartbeat_loop_beats_until_stopped() -> None:
    beats: list[float] = []

    class Recorder(wd.Watchdog):
        def beat(self) -> None:
            beats.append(time.monotonic())
            super().beat()

    dog = Recorder(stale_s=1.0)
    stop = asyncio.Event()
    task = asyncio.create_task(wd.heartbeat_loop(dog, interval_s=0.02, stop=stop))
    await asyncio.sleep(0.15)
    stop.set()
    await asyncio.wait_for(task, timeout=1.0)
    assert len(beats) >= 3


async def test_heartbeat_keeps_watchdog_quiet_and_blocked_loop_fires() -> None:
    fired = threading.Event()
    dog = wd.Watchdog(stale_s=0.25, check_interval_s=0.02, on_stale=lambda age: fired.set())
    dog.start()
    stop = asyncio.Event()
    task = asyncio.create_task(wd.heartbeat_loop(dog, interval_s=0.03, stop=stop))
    try:
        await asyncio.sleep(0.4)
        assert not fired.is_set()
        time.sleep(0.5)  # block the event loop: no heartbeats
        assert fired.is_set()
    finally:
        stop.set()
        await task
        dog.stop()


def test_dump_and_exit_writes_traceback_then_exits(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    exits: list[int] = []

    def fake_exit(code: int) -> None:
        exits.append(code)

    monkeypatch.setattr(wd.os, "_exit", fake_exit)
    target = tmp_path / "logs" / "watchdog.log"
    wd.dump_and_exit(130.0, dump_path=target)
    assert exits == [1]
    text = target.read_text(encoding="utf-8")
    assert "event loop stale for 130 s" in text
    assert "Thread" in text or "File" in text  # faulthandler output


def test_dump_and_exit_exits_even_if_dump_fails(monkeypatch: pytest.MonkeyPatch) -> None:
    exits: list[int] = []
    monkeypatch.setattr(wd.os, "_exit", exits.append)

    def boom(*args: object, **kwargs: object) -> None:
        raise RuntimeError("no fileno")

    monkeypatch.setattr(wd.faulthandler, "dump_traceback", boom)
    wd.dump_and_exit(200.0)
    assert exits == [1]
