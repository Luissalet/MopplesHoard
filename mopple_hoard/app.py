"""Assemble the HTTP app and any available feature routers."""

from importlib import import_module
from pathlib import Path
from types import ModuleType

from fastapi import FastAPI

from . import APP_ID, NAME, SERVICE, __version__
from .hoard_link import family
from .hoard_link.service import install_spa
from .settings import get_settings

MODULES = ("store", "brain", "embed", "tools", "catalog")
STATIC_DIR = Path(__file__).resolve().parent / "static"


def _optional_module(module_name: str) -> ModuleType | None:
    try:
        return import_module(module_name)
    except ModuleNotFoundError as error:
        if error.name not in (module_name, module_name.rsplit(".", 1)[0]):
            raise
        return None


def create_app(data_dir: Path | str | None = None, *, port: int | None = None) -> FastAPI:
    settings = get_settings(data_dir, port)
    app = FastAPI(title=NAME, version=__version__)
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
    # The installer calls family.configure with this instance's token file.
    family.install_fastapi(
        app, APP_ID, str(settings.data_dir), protect_tool_routes=True,
        instructions="Use the available Mopple tools for this instance. "
        "mopple_status reports which modules are loaded.",
    )
    install_spa(app, STATIC_DIR, copilot=False)
    return app
