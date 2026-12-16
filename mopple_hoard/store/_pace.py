"""How the memory of a running app is answering: ready, warming, slow or failing.

A caller that waited too long cannot tell a memory that is busy from one that is not there. The running app answers
``GET /api/store/pulse`` from its event loop, without touching the database, so the pulse comes back at once while a
search is still reading. No answer at all to the pulse means the app is down; an answer says what the searches are
doing: which ones are running and for how long, how long the last ones took, and whether the model and the matrix of
vectors are still being read.
"""

from __future__ import annotations

import threading
import time
from collections import deque
from contextlib import contextmanager
from itertools import count

#: A search is slow from here on. The first page of a warm store takes a few tenths.
SLOW_S = 1.5
_KEPT = 60


class Pace:
    def __init__(self):
        self._lock = threading.Lock()
        self._ids = count()
        self._running: dict[int, tuple[str, float]] = {}
        self._done: deque[tuple[str, float, bool, float]] = deque(maxlen=_KEPT)
        self.warm = {"state": "idle"}

    @contextmanager
    def track(self, operation: str):
        """Time one call; the value yielded is filled with ``ms`` and ``state`` when it ends."""
        started, taken, failed = time.monotonic(), {}, True
        with self._lock:
            number = next(self._ids)
            self._running[number] = operation, started
        try:
            yield taken
            failed = False
        finally:
            seconds = time.monotonic() - started
            with self._lock:
                self._running.pop(number, None)
                self._done.append((operation, seconds, failed, time.time()))
            taken.update(ms=round(seconds * 1000), state=self._state_of(seconds))

    def forgive(self) -> None:
        """Forget the last call: it was refused for what it asked."""
        with self._lock:
            if self._done:
                self._done.pop()

    def _state_of(self, seconds: float) -> str:
        if self.warm.get("state") == "warming":
            return "warming"
        return "slow" if seconds >= SLOW_S else "ready"

    def pulse(self) -> dict:
        now = time.monotonic()
        with self._lock:
            running = sorted(((name, now - begun) for name, begun in self._running.values()), key=lambda pair: -pair[1])
            done = list(self._done)
        times = sorted(seconds for _, seconds, failed, _ in done if not failed)
        last = done[-5:]
        if len(last) >= 3 and all(failed for _, _, failed, _ in last[-3:]):
            state = "failing"
        elif self.warm.get("state") == "warming":
            state = "warming"
        elif (running and running[0][1] >= SLOW_S) or sum(s >= SLOW_S for _, s, _, _ in last) >= 2:
            state = "slow"
        else:
            state = "ready"

        def at(share):
            return round(times[min(len(times) - 1, int(len(times) * share))] * 1000) if times else None
        return {"state": state, "running": [{"operation": name, "ms": round(s * 1000)} for name, s in running[:10]],
                "last_ms": round(done[-1][1] * 1000) if done else None, "median_ms": at(0.5), "p95_ms": at(0.95),
                "samples": len(times), "slow_from_ms": round(SLOW_S * 1000), "warm": dict(self.warm)}


_paces: dict[str, Pace] = {}
_lock = threading.Lock()


def of(path) -> Pace:
    """The pace of one database, shared by every store the app opened on it."""
    with _lock:
        return _paces.setdefault(str(path), Pace())
