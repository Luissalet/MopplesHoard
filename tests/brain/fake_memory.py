"""An in-process memory source for the brain tests.

Mopple's Hoard has no memory store of its own yet; the brain reads memories
through ``host.set_memory``. These fakes keep the call shapes the engine uses
(learned items and personal entries) with the behaviour the tests rely on:
validation of the closed vocabularies, forget = tombstone + gone from listings,
correct = forget + a new item that points back with ``corrected_from``.
"""
from __future__ import annotations

import json
import os
import threading
import uuid
from datetime import datetime, timezone
from types import SimpleNamespace
from typing import Any, Dict, List, Optional

from mopple_hoard.brain import host

constants = SimpleNamespace(DATA_DIR="")


def _iso(value: Optional[datetime] = None) -> str:
    value = value or datetime.now(timezone.utc)
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


class FakeMemoryEngine:
    TYPES = ("preference", "fact", "procedure", "decision", "anti_pattern")
    LEVELS = ("working", "episodic", "semantic", "procedural")
    STATUSES = ("active", "deprecated", "anti_pattern")
    TRUST_CLASSES = {"human_explicit": 0.85, "agent_validated": 0.65, "agent_assertion": 0.50,
                     "legacy_import": 0.30}
    SENSITIVITIES = ("normal", "sensitive", "secret")
    MAX_TEXT_CHARS = 2000
    MemoryEngineError = host.MemoryEngineError
    _iso = staticmethod(_iso)

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self.items: Dict[str, Dict[str, Any]] = {}
        self.tombstones: List[Dict[str, Any]] = []
        self.DATA_DIR = ""

    # -- vocabulary ----------------------------------------------------------
    def _choice(self, key: str, value: Any, choices, default: Any = None) -> Any:
        if value in (None, "") and default is not None:
            return default
        text = str(value).strip().lower()
        if text not in choices:
            raise self.MemoryEngineError(f"{key} must be one of {', '.join(choices)}")
        return text

    # -- writes ----------------------------------------------------------------
    def add_item(self, text: Any, *, owner: str = "", project: str = "", level: Any = "semantic",
                 category: Any = "", trust_class: Any = "agent_assertion", confidence: Optional[float] = None,
                 evidence: Any = None, status: Any = "active", maturity: Any = "candidate", type: Any = None,
                 session_id: Any = "", valid_from: Any = None, valid_until: Any = None, provenance: Any = None,
                 sensitivity: Any = "normal", respect_tombstones: bool = True,
                 now: Optional[datetime] = None) -> Dict[str, Any]:
        clean = " ".join(str(text or "").split())
        if not clean:
            raise self.MemoryEngineError("text must not be empty")
        if len(clean) > self.MAX_TEXT_CHARS:
            raise self.MemoryEngineError("text too long")
        with self._lock:
            if respect_tombstones and trust_class != "human_explicit" and self.is_tombstoned(clean, owner=owner):
                raise self.MemoryEngineError("this text was forgotten in this scope")
            stamp = _iso(now)
            trust = self._choice("trust_class", trust_class, tuple(self.TRUST_CLASSES), "agent_assertion")
            if confidence is None:
                confidence = self.TRUST_CLASSES[trust]
            item = {
                "id": uuid.uuid4().hex[:16], "text": clean, "owner": str(owner or ""),
                "project": str(project or ""),
                "level": self._choice("level", level, self.LEVELS, "semantic"),
                "category": str(category or ""),
                "trust_class": trust,
                "confidence": confidence, "evidence": list(evidence or []),
                "status": self._choice("status", status, self.STATUSES, "active"),
                "maturity": str(maturity or "candidate"),
                "type": self._choice("type", type, self.TYPES, "fact"),
                "session_id": str(session_id or ""), "valid_from": valid_from, "valid_until": valid_until,
                "provenance": dict(provenance or {}),
                "sensitivity": self._choice("sensitivity", sensitivity, self.SENSITIVITIES, "normal"),
                "pinned": False, "suppressed": False, "created_at": stamp, "updated_at": stamp,
            }
            self.items[item["id"]] = item
            return dict(item)

    def save_item(self, item: Dict[str, Any]) -> Dict[str, Any]:
        with self._lock:
            row = dict(item)
            row.setdefault("id", uuid.uuid4().hex[:16])
            self.items[row["id"]] = row
            return dict(row)

    def forget(self, item_id: Any, *, reason: str = "", now: Optional[datetime] = None,
               **_: Any) -> Optional[Dict[str, Any]]:
        with self._lock:
            item = self.items.pop(str(item_id), None)
            if item is None:
                return None
            stone = {"id": uuid.uuid4().hex[:12], "item_id": item["id"], "owner": item["owner"],
                     "project": item["project"], "text": item["text"], "reason": reason, "at": _iso(now)}
            self.tombstones.append(stone)
            return dict(stone)

    def correct(self, item_id: Any, new_text: Any, *, reason: str = "", now: Optional[datetime] = None,
                **fields: Any) -> Optional[Dict[str, Any]]:
        with self._lock:
            old = self.items.get(str(item_id))
            if not old:
                return None
            if not isinstance(new_text, str) or not new_text.strip():
                raise self.MemoryEngineError("correct(): new_text must be a non-empty string")
            provenance = dict(old.get("provenance") or {})
            provenance["corrected_from"] = str(item_id)
            kwargs: Dict[str, Any] = {
                "owner": old["owner"], "project": old["project"], "level": old["level"],
                "category": old["category"], "trust_class": old["trust_class"], "confidence": old["confidence"],
                "evidence": old["evidence"], "type": old["type"], "session_id": old["session_id"],
                "sensitivity": old["sensitivity"], "provenance": provenance,
                "valid_from": old.get("valid_from"), "valid_until": old.get("valid_until"),
            }
            pinned = bool(fields.pop("pinned", old.get("pinned")))
            suppressed = bool(fields.pop("suppressed", old.get("suppressed")))
            kwargs.update(fields)
            # validate before forgetting, so a bad correction never loses the original
            self._choice("level", kwargs.get("level"), self.LEVELS, "semantic")
            self._choice("type", kwargs.get("type"), self.TYPES, "fact")
            self.forget(item_id, reason=reason or "corrected", now=now)
            new = self.add_item(new_text, respect_tombstones=False, now=now, **kwargs)
            self.items[new["id"]].update(pinned=pinned, suppressed=suppressed)
            return dict(self.items[new["id"]])

    def set_pinned(self, item_id: Any, pinned: bool, now: Optional[datetime] = None) -> Optional[Dict[str, Any]]:
        return self._flag(item_id, "pinned", pinned, now)

    def set_suppressed(self, item_id: Any, suppressed: bool,
                       now: Optional[datetime] = None) -> Optional[Dict[str, Any]]:
        return self._flag(item_id, "suppressed", suppressed, now)

    def _flag(self, item_id: Any, key: str, value: bool, now: Optional[datetime]) -> Optional[Dict[str, Any]]:
        with self._lock:
            item = self.items.get(str(item_id))
            if not item:
                return None
            item[key] = bool(value)
            item["updated_at"] = _iso(now)
            return dict(item)

    # -- reads -----------------------------------------------------------------
    def get_item(self, item_id: Any) -> Optional[Dict[str, Any]]:
        item = self.items.get(str(item_id or ""))
        return dict(item) if item else None

    def list_items(self, *, owner: Optional[str] = None, project: Optional[str] = None,
                   status: Optional[str] = None, limit: int = 200, **_: Any) -> List[Dict[str, Any]]:
        with self._lock:
            rows = [dict(i) for i in self.items.values()
                    if (owner is None or i["owner"] == owner)
                    and (project is None or i["project"] == project)
                    and (status is None or i["status"] == status)]
        rows.sort(key=lambda i: (i["created_at"], i["id"]), reverse=True)
        return rows[:limit]

    def is_tombstoned(self, text: Any, *, owner: str = "", project: str = "") -> bool:
        clean = " ".join(str(text or "").split()).lower()
        return any(t["text"].lower() == clean and t["owner"] == str(owner or "") for t in self.tombstones)

    # -- test helpers kept from the original call sites -----------------------
    def clear_injected(self) -> None:
        return None

    def set_vector_store(self, store: Any) -> None:
        return None

    def reset_vector_store(self) -> None:
        return None


class FakePersonalMemory:
    """Personal memories as a JSON list in ``<dir>/memory.json``."""

    def __init__(self, base_dir: Any = None) -> None:
        # the engine asks for host.data_dir(); the tests patch constants.DATA_DIR — one file either way
        self.path = os.path.join(str(constants.DATA_DIR or base_dir), "memory.json")

    def load_all(self) -> List[Dict[str, Any]]:
        try:
            with open(self.path, "r", encoding="utf-8") as fh:
                data = json.load(fh)
        except FileNotFoundError:
            return []
        except ValueError as exc:
            raise host.MemoryStoreUnreadable(str(exc))
        return data if isinstance(data, list) else []

    def load_all_for_update(self) -> List[Dict[str, Any]]:
        return self.load_all()

    def load(self, owner: Optional[str] = None) -> List[Dict[str, Any]]:
        entries = self.load_all()
        return entries if owner is None else [e for e in entries if e.get("owner") == owner]

    def save(self, entries: List[Dict[str, Any]]) -> None:
        for entry in entries:
            entry.setdefault("id", str(uuid.uuid4()))
            entry.setdefault("timestamp", _iso())
        os.makedirs(os.path.dirname(self.path), exist_ok=True)
        with open(self.path, "w", encoding="utf-8") as fh:
            json.dump(entries, fh, ensure_ascii=False)

    def add_entry(self, text: str, source: str = "user", category: str = "fact", owner: Optional[str] = None,
                  **_: Any) -> Dict[str, Any]:
        return {"id": str(uuid.uuid4()), "text": text, "source": source, "category": category,
                "owner": owner, "timestamp": _iso()}


def MemoryManager(base_dir: Any = None) -> FakePersonalMemory:  # noqa: N802
    return FakePersonalMemory(base_dir)


memmod = SimpleNamespace(MemoryManager=MemoryManager, MemoryStoreUnreadable=host.MemoryStoreUnreadable)
engine = FakeMemoryEngine()


def reset(data_dir: str) -> None:
    """Fresh, empty memory sources plugged into the host (conftest calls this per test)."""
    engine.items.clear()
    engine.tombstones.clear()
    engine.DATA_DIR = data_dir
    constants.DATA_DIR = data_dir
    host.set_memory(engine, personal=MemoryManager)
