"""Event-loop watchdog (spec 2). Owner: G (interface).

The event loop writes a heartbeat every 10 s; a thread checks it; stale > 120 s ->
``faulthandler.dump_traceback`` + ``os._exit(1)`` (the supervisor / Docker restarts the app).

Usage (INTEGRATION)::

    dog = Watchdog(stale_s=settings.ops.watchdog_stale_s, dump_path=paths.logs_dir / "watchdog.log")
    dog.start()
    task = asyncio.create_task(heartbeat_loop(dog, interval_s=settings.ops.heartbeat_s, stop=stop_event))
    ...
    dog.stop()
"""

from __future__ import annotations

import asyncio
import contextlib
import faulthandler
import logging
import os
import sys
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import TextIO

log = logging.getLogger(__name__)

StaleHandler = Callable[[float], None]


def dump_and_exit(age_s: float, *, dump_path: Path | None = None, exit_code: int = 1) -> None:
    """Default stale handler: dump all thread tracebacks, then hard-exit the process."""
    log.critical("watchdog: event loop has not beaten for %.0f s; dumping tracebacks and exiting", age_s)
    try:
        if dump_path is not None:
            dump_path.parent.mkdir(parents=True, exist_ok=True)
            with dump_path.open("a", encoding="utf-8") as fh:
                fh.write(f"\n=== watchdog: event loop stale for {age_s:.0f} s at {time.ctime()} ===\n")
                fh.flush()
                faulthandler.dump_traceback(file=fh, all_threads=True)
        else:
            _dump_to(sys.stderr)
    except Exception:  # never let a failed dump prevent the exit
        pass
    finally:
        os._exit(exit_code)


def _dump_to(stream: TextIO) -> None:
    with contextlib.suppress(Exception):
        stream.flush()
        faulthandler.dump_traceback(file=stream, all_threads=True)


class Watchdog:
    """Heartbeat checker running in a daemon thread."""

    def __init__(
        self,
        *,
        stale_s: float = 120.0,
        check_interval_s: float = 5.0,
        on_stale: StaleHandler | None = None,
        dump_path: Path | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.stale_s = stale_s
        self.check_interval_s = check_interval_s
        self.dump_path = dump_path
        self._on_stale = on_stale
        self._clock = clock
        self._last_beat = clock()
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self.fired = False

    def beat(self) -> None:
        """Record a heartbeat (called from the event loop)."""
        with self._lock:
            self._last_beat = self._clock()

    def age(self) -> float:
        """Seconds since the last heartbeat."""
        with self._lock:
            return self._clock() - self._last_beat

    def is_stale(self) -> bool:
        return self.age() > self.stale_s

    def check(self) -> bool:
        """One check: call the stale handler (once) if the heartbeat is too old. Returns staleness."""
        age = self.age()
        if age <= self.stale_s or self.fired:
            return age > self.stale_s
        self.fired = True
        handler = self._on_stale or (lambda a: dump_and_exit(a, dump_path=self.dump_path))
        handler(age)
        return True

    @property
    def running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def start(self) -> None:
        """Start the checker thread."""
        if self.running:
            return
        self._stop.clear()
        self.fired = False
        self.beat()
        self._thread = threading.Thread(target=self._run, name="kelepir-watchdog", daemon=True)
        self._thread.start()

    def _run(self) -> None:
        while not self._stop.wait(self.check_interval_s):
            try:
                self.check()
            except Exception:
                log.exception("watchdog check failed")

    def stop(self) -> None:
        """Stop the checker thread."""
        self._stop.set()
        thread, self._thread = self._thread, None
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=max(1.0, self.check_interval_s * 2))


async def heartbeat_loop(watchdog: Watchdog, *, interval_s: float = 10.0, stop: asyncio.Event | None = None) -> None:
    """Beat every ``interval_s`` until ``stop`` is set."""
    stop = stop or asyncio.Event()
    while not stop.is_set():
        watchdog.beat()
        try:
            await asyncio.wait_for(stop.wait(), timeout=interval_s)
        except TimeoutError:
            continue
