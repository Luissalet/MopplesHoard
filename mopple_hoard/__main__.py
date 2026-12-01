"""Run Mopple on loopback with the shared service launcher."""

from . import DEFAULT_PORT, NAME, SERVICE
from .hoard_link.service import run_main
from .settings import DATA_DIR_ENV, PORT_ENV


def main() -> int:
    return run_main(
        service=SERVICE,
        package="mopple_hoard",
        default_port=DEFAULT_PORT,
        app_factory="mopple_hoard.app:create_app",
        data_dir_env=DATA_DIR_ENV,
        port_env=PORT_ENV,
        open_browser_default=False,
        title=NAME,
    )


if __name__ == "__main__":
    raise SystemExit(main())
