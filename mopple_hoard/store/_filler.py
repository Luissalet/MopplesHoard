"""Vectors for what was saved without one: imports run with no model, and a new model leaves the old vectors behind.
A small thread gives them out in batches while the app is up, so a search by meaning covers everything in time."""

from __future__ import annotations

import os
import threading

#: Small on purpose: the model serves one call at a time, so a search waits for the batch in flight.
BATCH = 16
IDLE_S = 300.0
BUSY_S = 0.05
WAIT_S = 30.0


class Filler:
    def __init__(self, store_of, *, batch: int = BATCH):
        self._store_of = store_of
        self._batch = batch
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self.state = {"status": "idle", "embedded": 0, "model": None, "dim": None, "error": None}

    def step(self) -> dict:
        try:
            store = self._store_of()
            result = store.embed_missing(self._batch)
            # What an import wrote since the last round is read here, so the next search does not wait for it.
            if not result["embedded"] and result["status"] == "available" and hasattr(store, "warm"):
                store.warm()
        except Exception as exc:  # noqa: BLE001 - the store may be busy or the model gone; the next round tries again
            self.state.update(status="error", error=f"{type(exc).__name__}: {exc}"[:200])
            return {"status": "error", "embedded": 0}
        self.state.update(status=result["status"] if result["embedded"] or result["status"] != "available" else "complete",
                          embedded=self.state["embedded"] + result["embedded"], model=result.get("model"),
                          dim=result.get("dim"), error=None)
        return result

    def _run(self) -> None:
        while not self._stop.is_set():
            result = self.step()
            if result["embedded"]:
                pause = BUSY_S
            elif result["status"] == "available":
                pause = IDLE_S
            else:
                pause = WAIT_S
            self._stop.wait(pause)

    def start(self) -> None:
        if self._thread is None or not self._thread.is_alive():
            self._stop.clear()
            self._thread = threading.Thread(target=self._run, name="mopple-vector-filler", daemon=True)
            self._thread.start()

    def stop(self) -> None:
        self._stop.set()


def enabled() -> bool:
    return os.environ.get("MOPPLE_VECTOR_FILLER", "1").strip().lower() not in ("0", "false", "no", "off")
