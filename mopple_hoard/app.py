"""Assemble the HTTP app and any available feature routers."""

from contextlib import asynccontextmanager
from importlib import import_module
from pathlib import Path
from types import ModuleType

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from . import APP_ID, NAME, SERVICE, __version__
from .hoard_link import family
from .hoard_link.service import install_spa
from .hoard_link.tokens import check_bearer, read_or_create_token, read_token
from .settings import get_settings

MODULES = ("store", "brain", "embed", "tools", "catalog", "skillbank", "ontology")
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
    yield
    keeper = getattr(app.state, "skill_keeper", None)
    if keeper is not None:
        keeper.stop()


def create_app(data_dir: Path | str | None = None, *, port: int | None = None) -> FastAPI:
    settings = get_settings(data_dir, port)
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

    def health() -> dict:
        return {
            "service": SERVICE,
            "version": __version__,
            "modules": modules,
            "hoard_link": family.health_block(),
        }

    def mopple_status() -> dict:
        """Check service health and loaded modules / Estado del servicio y módulos cargados."""
        return health()

    app.add_api_route("/api/health", health, methods=["GET"])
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

    # The middleware authenticates against this app's profile.
    family.install_fastapi(
        app, APP_ID, str(settings.data_dir), token=False,
        instructions="Use the available Mopple tools for this instance. "
        "mopple_status reports which modules are loaded. "
        "Before a kind of work you have no procedure for, ask mopple_skills_recommend with the work to do, "
        "read your pick with mopple_skill_read, follow it, and report how it went with mopple_skill_feedback.",
    )
    install_spa(app, STATIC_DIR, copilot=False)
    return app
