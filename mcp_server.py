"""Proxy MCP over stdio to a running Mopple HTTP service."""

from mopple_hoard import APP_ID, DEFAULT_PORT, NAME, SERVICE
from mopple_hoard.hoard_link.bridge import CatalogBridge
from mopple_hoard.settings import DATA_DIR_ENV


def main() -> None:
    CatalogBridge(
        app=APP_ID,
        service=SERVICE,
        package="mopple_hoard",
        default_port=DEFAULT_PORT,
        data_dir_env=DATA_DIR_ENV,
        title=NAME,
        root=__file__,
        autostart=False,
    ).run_bridge()


if __name__ == "__main__":
    main()
