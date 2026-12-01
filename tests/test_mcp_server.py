"""The bridge preserves application-level failures from the agent endpoint."""

import asyncio

from mcp_server import MoppleBridge
from mopple_hoard.hoard_link.bridge import BridgeResult, CatalogBridge


def test_bridge_marks_application_failure_as_mcp_error(monkeypatch):
    async def upstream_call(self, name, arguments, progress):
        return BridgeResult(
            content=[{"type": "text", "text": name}],
            body={"ok": name == "mopple_status", "kind": "not_available"},
        )

    monkeypatch.setattr(CatalogBridge, "call", upstream_call)
    bridge = MoppleBridge(
        app="mopple", service="mopple-hoard", package="mopple_hoard",
        default_port=5255, data_dir_env="MOPPLE_DATA_DIR", autostart=False,
    )
    failed = asyncio.run(bridge.call("mopple_recommend"))
    assert failed.is_error
    assert failed.body == {"ok": False, "kind": "not_available"}
    assert failed.content == [{"type": "text", "text": "mopple_recommend"}]
    assert not asyncio.run(bridge.call("mopple_status")).is_error
