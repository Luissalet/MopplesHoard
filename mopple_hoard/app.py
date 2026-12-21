"""Assemble the HTTP app and any available feature routers."""

from contextlib import asynccontextmanager
from importlib import import_module
from pathlib import Path
from threading import Thread
from types import ModuleType

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from . import APP_ID, NAME, SERVICE, __version__
from .brain_index import BrainIndex, TouchMiddleware
from .hoard_link import fam_proposals, family
from .hoard_link.service import install_spa
from .hoard_link.tokens import check_bearer, read_or_create_token, read_token
from .settings import get_settings

MODULES = ("store", "brain", "known", "embed", "tools", "catalog", "skillbank", "ontology")
STATIC_DIR = Path(__file__).resolve().parent / "static"


def _optional_module(module_name: str) -> ModuleType | None:
    try:
        return import_module(module_name)
    except ModuleNotFoundError as error:
        if error.name not in (module_name, module_name.rsplit(".", 1)[0]):
            raise
        return None


@asynccontextmanager
async def _lifespan(app: FastAPI):
    """Run the skill bank's background growth cycle while the app is up."""
    embed = _optional_module(f"{__package__}.embed")
    provider = getattr(embed, "provider", None)
    backend = getattr(provider(), "_backend", None) if provider is not None else None
    if hasattr(backend, "warm"):
        backend.warm()
    bank_routes = _optional_module(f"{__package__}.skillbank.routes")
    if bank_routes is not None:
        bank_routes.start_keeper(app)
    _warm_memory(bank_routes, app)
    filler = _start_filler(app, bank_routes)
    refresher = _start_refresher(app)
    index = app.state.brain_index = BrainIndex(lambda: _store_of(app), app.state.settings.data_dir)
    index.start()
    yield
    index.stop()
    if filler is not None:
        filler.stop()
    if refresher is not None:
        refresher.stop()
    keeper = getattr(app.state, "skill_keeper", None)
    if keeper is not None:
        keeper.stop()


def _store_of(app: FastAPI):
    from .skillbank.routes import bank_of
    return bank_of(app).store


def _warm_memory(bank_routes, app: FastAPI) -> None:
    """Read the model and the matrix of vectors in the background, so the first search does not wait for them."""
    store = bank_routes.bank_of(app).store if bank_routes is not None else None
    if getattr(store, "pace", None) is None:
        return

    def run():
        store.pace.warm = {"state": "warming"}
        try:
            store.pace.warm = {"state": "done", **store.warm()}
        except Exception as exc:  # noqa: BLE001 - the searches go on by words and the next one tries again
            store.pace.warm = {"state": "failed", "error": f"{type(exc).__name__}: {exc}"[:200]}

    Thread(target=run, name="mopple-warm", daemon=True).start()


def _start_filler(app: FastAPI, bank_routes):
    """Give vectors, in the background, to what was saved without one."""
    module = _optional_module(f"{__package__}.store._filler")
    if module is None or bank_routes is None or not module.enabled():
        return None
    filler = app.state.vector_filler = module.Filler(lambda: bank_routes.bank_of(app).store)
    filler.start()
    return filler


def _start_refresher(app: FastAPI):
    """Refresh, in the background, the imported copy of the apps' databases that the plan file names."""
    module = _optional_module(f"{__package__}.migrate.refresh")
    if module is None or not module.enabled():
        return None
    refresher = app.state.sources_refresher = module.Refresher(app.state.settings.data_dir)
    refresher.start()
    return refresher


def create_app(data_dir: Path | str | None = None, *, port: int | None = None) -> FastAPI:
    settings = get_settings(data_dir, port)
    if (host := _optional_module(f"{__package__}.brain.host")) is not None:
        host.bind_data_dir(settings.data_dir)
    app = FastAPI(title=NAME, version=__version__, lifespan=_lifespan)
    app.state.settings = settings

    modules = {}
    for name in MODULES:
        routes = _optional_module(f"{__package__}.{name}.routes")
        modules[name] = routes is not None
        if routes is not None:
            app.include_router(routes.router)

    # Embeddings can also be exposed as agent tools with no separate router.
    modules["embed"] = modules["embed"] or _optional_module(f"{__package__}.embed") is not None
    tools = _optional_module(f"{__package__}.tools")
    if install_agent_routes := getattr(tools, "install_agent_routes", None):
        install_agent_routes(app, data_dir=settings.data_dir)
        from .tools._caller import CallerMiddleware
        app.add_middleware(CallerMiddleware)
        modules["tools"] = True
        more = _optional_module(f"{__package__}.tools._more")
        if more is not None:
            more.install_more(app)          # the recall quality bench and skill drafts from saved sources

    app.add_middleware(TouchMiddleware, index=lambda: getattr(app.state, "brain_index", None))

    def health() -> dict:
        store = getattr(getattr(app.state, "skillbank", None), "store", None)
        return {
            "service": SERVICE,
            "version": __version__,
            "modules": modules,
            **({"memory": store.pace_pulse()} if hasattr(store, "pace_pulse") else {}),
            "hoard_link": family.health_block(),
        }

    def mopple_status() -> dict:
        """Check service health and loaded modules / Estado del servicio y módulos cargados."""
        return health()

    app.add_api_route("/api/health", health, methods=["GET"])

    def vectors() -> dict:
        """How much of the store can be found by meaning, and what the background filler is doing."""
        filler = getattr(app.state, "vector_filler", None)
        bank_routes = _optional_module(f"{__package__}.skillbank.routes")
        store = bank_routes.bank_of(app).store if bank_routes is not None else None
        return {"coverage": store.vector_coverage() if store is not None else {},
                "filler": dict(filler.state) if filler is not None else None}

    app.add_api_route("/api/store/vectors", vectors, methods=["GET"])
    refresh = _optional_module(f"{__package__}.migrate.refresh")
    if refresh is not None:
        refresh.install_routes(app)
    app.add_api_route("/api/agent/mopple_status", mopple_status, methods=["POST"])
    token_file = settings.data_dir / "mcp-token"
    read_or_create_token(token_file, min_len=16)

    @app.middleware("http")
    async def require_agent_token(request: Request, call_next):
        path = request.scope["path"].rstrip("/")
        if request.method == "POST" and path.startswith("/api/agent/") and path != "/api/agent/tools":
            token = read_token(token_file, min_len=16)
            if not check_bearer(request.headers.get("authorization"), token):
                return JSONResponse({"ok": False, "error": "Invalid MCP token."}, status_code=401)
        return await call_next(request)

    from . import family_materials, family_proposals
    app.state.proposals = family_proposals.build(app, lambda: _store_of(app))
    # The middleware authenticates against this app's profile.
    family.install_fastapi(
        app, APP_ID, str(settings.data_dir), token=False, proposals=app.state.proposals,
        instructions="Use the available Mopple tools for this instance. "
        "mopple_status reports which modules are loaded. "
        "Before a kind of work you have no procedure for, ask mopple_skills_recommend with the work to do, "
        "read your pick with mopple_skill_read, follow it, and report how it went with mopple_skill_feedback.",
    )
    # Family links: the shared routes that resolve, describe and open a hoard:// URI and serve the page script. They come
    # with the vendored package's fam_open.py; a copy without it leaves them out and the pages open a URI through this
    # app's own GET /api/store/open instead.
    fam_open = _optional_module(f"{__package__}.hoard_link.fam_open")
    if fam_open is not None:
        fam_open.install_fastapi(app)
    from .known.routes import install_family
    install_family(app, lambda: _store_of(app))
    from .known.keep_routes import router as keep_router
    app.include_router(keep_router)
    family_materials.install(app, lambda: _store_of(app))
    fam_proposals.install_fastapi(app, app.state.proposals)
    install_spa(app, STATIC_DIR, copilot=False)
    return app
