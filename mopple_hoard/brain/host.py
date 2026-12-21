"""
brain/host.py — everything the brain needs from the app that hosts it.

The engine was written inside another app and reached into that app for
settings, the model, the caller's identity, the memory stores and the
projects. In Mopple's Hoard each of those is one name here, so the rest of
the package imports from this module only:

- **data dir**: the dir the app was created with (bound per request by the
  routes), else ``mopple_hoard.settings`` / ``MOPPLE_DATA_DIR``, else ``<repo>/data``.
- **settings**: brain defaults below, overridden by ``<data>/brain-settings.json``.
- **model**: :func:`resolve_endpoint` / :func:`llm_call_async` keep the call
  shape the engine already uses and go through ``hoard_link`` (``Link.chat``).
  Tests (or the app) replace the call with :func:`set_llm`.
- **owner**: Mopple's Hoard has one local owner. :func:`effective_user` reads
  the configured owner (setting ``owner``, default ``""``).
- **memory and projects**: interfaces. Nothing is plugged in this round, so
  the brain sees no memories and no projects, and every listing says it is
  incomplete (a sync never retires a note because a source is absent).
  :func:`set_memory` and :func:`set_projects` plug a source in.
"""

from __future__ import annotations

import contextlib
import json
import logging
import os
import re
import threading
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable, Dict, List, Optional, Sequence, Tuple

logger = logging.getLogger(__name__)

_LOCK = threading.RLock()

# ── data dir ──────────────────────────────────────────────────────────────

_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


_BOUND_DIR: Dict[str, Optional[str]] = {"dir": None}


@contextlib.contextmanager
def use_data_dir(path: Any):
    """Run a block on this instance's data. One process serves one instance, so the binding stays afterwards."""
    bind_data_dir(path)
    yield


def bind_data_dir(path: Any) -> None:
    """Pin the data dir the app was created with (``create_app(data_dir=...)``).
    The brain routes call this from ``request.app.state.settings``."""
    value = str(path) if path else None
    if value != _BOUND_DIR["dir"]:
        _BOUND_DIR["dir"] = value
        reset_settings_cache()


def data_dir() -> str:
    """Mopple's data dir: the one the app was created with, else the app settings
    (``MOPPLE_DATA_DIR``), else ``<repo>/data``."""
    if _BOUND_DIR["dir"]:
        return _BOUND_DIR["dir"]
    try:
        from mopple_hoard.settings import get_settings  # the app skeleton's resolver
        return str(get_settings().data_dir)
    except Exception:  # noqa: BLE001 - the brain runs without the app around it (tests, MCP)
        pass
    env = os.environ.get("MOPPLE_DATA_DIR", "").strip()
    return env or os.path.join(_REPO_ROOT, "data")


# ── settings ──────────────────────────────────────────────────────────────

DEFAULT_SETTINGS: Dict[str, Any] = {
    "owner": "",
    "owner_display_name": "",
    "brain_enabled": True,
    "brain_vault_dir": "",
    "brain_vault_sync_seconds": 300,
    "brain_vault_delete_guard_ratio": 0.3,
    "brain_entity_extraction": True,
    "brain_llm_extraction": True,
    "brain_llm_extraction_batch": 12,
    "brain_wiki_summaries": True,
    "brain_context_source": False,
    "memory_temporal_parse": True,
    "memory_temporal_supersede": True,
    "background_jobs_may_load_models": False,
    "typed_decision_entity_types": True,
}

_OVERRIDES: Dict[str, Any] = {}
_LOADED_FROM: Optional[str] = None


class SettingsError(ValueError):
    """A settings patch this brain refuses (unknown key or wrong type)."""


def _settings_file() -> str:
    return os.path.join(data_dir(), "brain-settings.json")


def _load_overrides() -> Dict[str, Any]:
    global _OVERRIDES, _LOADED_FROM
    path = _settings_file()
    with _LOCK:
        if _LOADED_FROM == path:
            return _OVERRIDES
        data: Dict[str, Any] = {}
        try:
            with open(path, "r", encoding="utf-8") as fh:
                raw = json.load(fh)
            if isinstance(raw, dict):
                data = {k: v for k, v in raw.items() if k in DEFAULT_SETTINGS}
        except FileNotFoundError:
            pass
        except Exception:  # noqa: BLE001 - a broken file falls back to defaults
            logger.warning("brain settings file unreadable: %s", path, exc_info=True)
        _OVERRIDES, _LOADED_FROM = data, path
        return _OVERRIDES


def get_setting(key: str, default: Any = None) -> Any:
    overrides = _load_overrides()
    if key in overrides:
        return overrides[key]
    if key in DEFAULT_SETTINGS:
        value = DEFAULT_SETTINGS[key]
        return default if value in ("", None) and default is not None else value
    return default


def update_settings(patch: Dict[str, Any]) -> Dict[str, Any]:
    """Validate and persist a patch of brain settings."""
    clean: Dict[str, Any] = {}
    for key, value in dict(patch or {}).items():
        if key not in DEFAULT_SETTINGS:
            raise SettingsError(f"unknown setting: {key}")
        expected = DEFAULT_SETTINGS[key]
        if isinstance(expected, bool):
            if not isinstance(value, bool):
                raise SettingsError(f"{key} must be true or false")
        elif isinstance(expected, (int, float)):
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                raise SettingsError(f"{key} must be a number")
        elif not isinstance(value, str):
            raise SettingsError(f"{key} must be text")
        clean[key] = value
    with _LOCK:
        merged = dict(_load_overrides())
        merged.update(clean)
        path = _settings_file()
        os.makedirs(os.path.dirname(path), exist_ok=True)
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(merged, fh, ensure_ascii=False, indent=2)
        os.replace(tmp, path)
        global _OVERRIDES, _LOADED_FROM
        _OVERRIDES, _LOADED_FROM = merged, path
    return dict(merged)


def reset_settings_cache() -> None:
    """Forget the cached settings file (tests that switch data dirs)."""
    global _OVERRIDES, _LOADED_FROM
    with _LOCK:
        _OVERRIDES, _LOADED_FROM = {}, None


# ── owner ─────────────────────────────────────────────────────────────────

def owner_id() -> str:
    return str(get_setting("owner", "") or "").strip()


def effective_user(request: Any = None) -> str:
    """The owner a request acts for. Mopple's Hoard is a single-owner app."""
    return owner_id()


async def require_user() -> str:
    """Route dependency: every caller of this local app acts as its owner."""
    return owner_id()


async def require_admin() -> None:
    """Route dependency for install-wide changes; the local owner is the admin."""
    return None


# ── the model (hoard_link) ────────────────────────────────────────────────

LlmCall = Callable[..., Awaitable[Any]]
_LLM_OVERRIDE: Optional[LlmCall] = None
_LINK: Dict[str, Any] = {}
LINK_URL = "hoard-link"


def set_llm(fn: Optional[LlmCall]) -> None:
    """Replace the model call: ``async fn(messages=..., temperature=..., max_tokens=..., **kw) -> str``.
    ``None`` goes back to ``hoard_link``."""
    global _LLM_OVERRIDE
    _LLM_OVERRIDE = fn


def _link_available() -> bool:
    try:
        import hoard_link  # noqa: F401
        from hoard_link.link import Link  # noqa: F401
        return True
    except Exception:  # noqa: BLE001
        return False


def resolve_endpoint(purpose: str = "utility", owner: str = "") -> Tuple[Optional[str], Optional[str], Dict[str, str]]:
    """(url, model, headers) for a purpose, in the shape the engine expects.

    With a model call plugged in (``set_llm``) or ``hoard_link`` importable the
    answer is ``("hoard-link", <model hint>, {})``; otherwise ``(None, None, {})``
    and every model pass degrades the way it does with no endpoint."""
    model = str(get_setting(f"brain_model_{purpose}", "") or "").strip() or "auto"
    if _LLM_OVERRIDE is not None or _link_available():
        return LINK_URL, model, {}
    return None, None, {}


def _get_link() -> Any:
    with _LOCK:
        link = _LINK.get("link")
        if link is None:
            from hoard_link.config import LinkConfig
            from hoard_link.link import Link
            link = _LINK["link"] = Link(LinkConfig.load(None, app="mopple"))
        return link


async def llm_call_async(*, url: Any = None, model: Any = None, messages: Sequence[Dict[str, Any]],
                         headers: Any = None, temperature: Optional[float] = None,
                         max_tokens: Optional[int] = None, timeout: Optional[float] = None,
                         max_retries: int = 0, workload: str = "foreground", **_: Any) -> str:
    """One chat call. Returns the answer text."""
    if _LLM_OVERRIDE is not None:
        raw = await _LLM_OVERRIDE(messages=list(messages), model=model, temperature=temperature,
                                  max_tokens=max_tokens, timeout=timeout, workload=workload)
        return raw[0] if isinstance(raw, tuple) else str(raw or "")
    link = _get_link()
    kwargs: Dict[str, Any] = {"max_tokens": max_tokens, "temperature": temperature, "timeout": timeout}
    if model and model != "auto":
        kwargs["model"] = model
    result = await link.chat(list(messages), **kwargs)
    return str(getattr(result, "text", result) or "")


def same_model_identity(a: Any, b: Any) -> bool:
    def norm(x: Any) -> str:
        return re.sub(r"[^a-z0-9]+", "", str(x or "").lower().split("/")[-1])
    return bool(norm(a)) and norm(a) == norm(b)


def workload_for(owner: Any = "", default: str = "foreground") -> str:
    return default


class _Maintenance:
    """Whether an interactive turn is running that background work should yield to."""

    should_yield_fn: Callable[[], bool] = staticmethod(lambda: False)

    def should_yield(self) -> bool:
        return bool(self.should_yield_fn())


maintenance = _Maintenance()


class _BackgroundJobGuard:
    """Residency of the model a background job would call. Unknown by default, so
    a background model pass is skipped unless ``background_jobs_may_load_models``."""

    def _resident_model_names(self, url: str) -> Optional[List[str]]:
        return None

    def model_busy(self, url: str) -> bool:
        return False


background_job_guard = _BackgroundJobGuard()


@dataclass
class Field:
    """A closed-choice question for a typed decision."""
    name: str
    question: str
    choices: List[str]
    descriptions: Dict[str, str] = field(default_factory=dict)


class _TypedDecision:
    """Log-probability typed decisions are not available here; the engine skips them."""

    Field = Field

    def enabled(self) -> bool:
        return False

    def default_timeout_s(self) -> float:
        return 0.0

    async def decide(self, *args: Any, **kwargs: Any) -> Dict[str, Any]:
        return {}


typed_decision = _TypedDecision()


# ── memory sources (interfaces; nothing plugged in this round) ────────────

class MemoryUnavailable(RuntimeError):
    """No memory source is plugged into the brain."""


class MemoryStoreUnreadable(RuntimeError):
    """The personal memory store cannot be read (or none is plugged in)."""


class MemoryEngineError(ValueError):
    """Invalid input for the memory source."""


_MEMORY: Dict[str, Any] = {"engine": None, "personal": None, "journal": None}


def set_memory(engine: Any = None, personal: Any = None, journal: Any = None) -> None:
    """Plug memory sources in.

    ``engine``: the learned-memory store (``list_items``, ``get_item``, ``add_item``,
    ``save_item``, ``correct``, ``set_pinned``, ``set_suppressed`` and the constants
    ``TYPES``/``LEVELS``/``STATUSES``/``MAX_TEXT_CHARS``).
    ``personal``: a factory ``personal(data_dir) -> manager`` with ``load(owner)``,
    ``load_all_for_update()`` and ``save(entries)``.
    ``journal``: an object with ``record(store, op, item_id, **kw)``."""
    _MEMORY.update(engine=engine, personal=personal, journal=journal)


def has_memory() -> bool:
    return _MEMORY["engine"] is not None


def has_personal_memory() -> bool:
    return _MEMORY["personal"] is not None


class _MemoryEngineProxy:
    TYPES: Tuple[str, ...] = ("preference", "fact", "procedure", "decision", "anti_pattern")
    LEVELS: Tuple[str, ...] = ("working", "episodic", "semantic", "procedural")
    STATUSES: Tuple[str, ...] = ("active", "deprecated", "anti_pattern")
    MAX_TEXT_CHARS = 2000
    MemoryEngineError = MemoryEngineError

    def __getattribute__(self, name: str) -> Any:
        engine = _MEMORY["engine"]
        if engine is not None and not name.startswith("__") and hasattr(engine, name):
            return getattr(engine, name)
        return object.__getattribute__(self, name)

    def __getattr__(self, name: str) -> Any:
        if name.startswith("__"):
            raise AttributeError(name)

        def unavailable(*args: Any, **kwargs: Any) -> Any:
            raise MemoryUnavailable(f"no memory source is plugged into the brain ({name})")
        return unavailable


memory_engine = _MemoryEngineProxy()


class _NullPersonal:
    def __init__(self, base_dir: Any = None) -> None:
        self.base_dir = base_dir

    def load(self, owner: Any = "") -> List[Dict[str, Any]]:
        raise MemoryStoreUnreadable("no personal memory source is plugged into the brain")

    def load_all_for_update(self) -> List[Dict[str, Any]]:
        raise MemoryStoreUnreadable("no personal memory source is plugged into the brain")

    def save(self, entries: Any) -> None:
        raise MemoryStoreUnreadable("no personal memory source is plugged into the brain")


def MemoryManager(base_dir: Any = None) -> Any:  # noqa: N802 - keeps the engine's call shape
    factory = _MEMORY["personal"]
    return factory(base_dir) if factory is not None else _NullPersonal(base_dir)


class _PersonalMemoryModule:
    MemoryStoreUnreadable = MemoryStoreUnreadable

    @staticmethod
    def MemoryManager(base_dir: Any = None) -> Any:  # noqa: N802
        return MemoryManager(base_dir)


personal_memory = _PersonalMemoryModule()


class _Journal:
    def record(self, *args: Any, **kwargs: Any) -> Optional[str]:
        journal = _MEMORY["journal"]
        if journal is None:
            return None
        return journal.record(*args, **kwargs)


memory_journal = _Journal()


_PROPER_NOUN = re.compile(r"\b([A-ZÁÉÍÓÚÑÜ][\wáéíóúñü'’-]+(?:\s+(?:de|del|la|las|los|of|the|y|&)?\s*[A-ZÁÉÍÓÚÑÜ][\wáéíóúñü'’-]+)+)")


def extract_specifics(text: Any) -> List[Dict[str, Any]]:
    """Multi-word capitalised names in ``text`` as ``proper_noun`` specifics.

    A smaller stand-in for the host's grounding linter: only the kind the
    entity discovery pass reads."""
    out: List[Dict[str, Any]] = []
    seen = set()
    for match in _PROPER_NOUN.finditer(str(text or "")):
        value = " ".join(match.group(1).split())
        key = value.lower()
        if key in seen:
            continue
        seen.add(key)
        out.append({"type": "proper_noun", "value": value, "norm": key})
    return out


# ── projects (interface; nothing plugged in this round) ──────────────────

class ProjectsSource:
    """What the brain reads about projects. The default has none."""

    def list(self, owner: str) -> List[Dict[str, Any]]:
        return []

    def objectives(self, project: Dict[str, Any]) -> Tuple[List[Dict[str, Any]], bool]:
        return [], False

    def concepts(self, project: Dict[str, Any]) -> Tuple[List[Dict[str, Any]], bool]:
        return [], False

    def sessions(self, owner: str, limit: int) -> List[Dict[str, Any]]:
        return []

    def agents(self, owner: str, limit: int) -> List[Dict[str, Any]]:
        return []

    def outputs(self, owner: str, limit: int) -> List[Dict[str, Any]]:
        return []


_PROJECTS: Dict[str, ProjectsSource] = {"source": ProjectsSource()}


def set_projects(source: Optional[ProjectsSource]) -> None:
    _PROJECTS["source"] = source or ProjectsSource()


def projects() -> ProjectsSource:
    return _PROJECTS["source"]


def reset() -> None:
    """Unplug every injected source and forget cached settings (tests)."""
    set_llm(None)
    set_memory(None, None, None)
    set_projects(None)
    bind_data_dir(None)
    maintenance.should_yield_fn = staticmethod(lambda: False)
    reset_settings_cache()


__all__ = [
    "DEFAULT_SETTINGS", "Field", "bind_data_dir", "MemoryEngineError", "MemoryManager", "MemoryStoreUnreadable",
    "MemoryUnavailable", "ProjectsSource", "SettingsError", "background_job_guard", "data_dir",
    "effective_user", "extract_specifics", "get_setting", "has_memory", "has_personal_memory",
    "llm_call_async", "maintenance", "memory_engine", "memory_journal", "owner_id", "personal_memory",
    "projects", "require_admin", "require_user", "reset", "resolve_endpoint", "same_model_identity",
    "set_llm", "set_memory", "set_projects", "typed_decision", "update_settings", "workload_for",
]
