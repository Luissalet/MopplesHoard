"""Proxy MCP over stdio to a running Mopple HTTP service."""

from mopple_hoard import APP_ID, DEFAULT_PORT, NAME, SERVICE
from mopple_hoard.hoard_link.bridge import BridgeResult, CatalogBridge
from mopple_hoard.settings import DATA_DIR_ENV


class MoppleBridge(CatalogBridge):
    async def call(self, name, arguments=None, progress=None) -> BridgeResult:
        result = await super().call(name, arguments, progress)
        if isinstance(result.body, dict) and result.body.get("ok") is False:
            result.is_error = True
        return result


def main() -> None:
    MoppleBridge(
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
