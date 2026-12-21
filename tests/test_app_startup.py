"""Exercise the production launcher, TCP API and MCP stdio bridge."""

import asyncio
import json
import os
import socket
import subprocess
import sys
import time
from contextlib import contextmanager
from pathlib import Path

import httpx
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from mopple_hoard import DEFAULT_PORT

ROOT = Path(__file__).resolve().parents[1]
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
PROCESS_START_TIMEOUT = 120


def isolated_env(data_dir, port):
    env = {key: value for key, value in os.environ.items() if not key.startswith(("MOPPLE_", "HOARD_"))}
    return {
        **env,
        "MOPPLE_DATA_DIR": str(data_dir),
        "MOPPLE_PORT": str(port),
        "HOARD_EVENTS": "0",
        "HOARD_NO_BROWSER": "1",
        "HOARD_SKILLS": "0",
        "PORT_STRICT": "1",
    }


@contextmanager
def running_app(root, profile, *, use_flags=False):
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    command = [sys.executable, "-m", "mopple_hoard", "--no-browser"]
    env_dir = root / "overridden-profile" if use_flags else profile
    env = isolated_env(env_dir, DEFAULT_PORT if use_flags else port)
    if use_flags:
        command += ["--data-dir", str(profile), "--port", str(port)]
    log_path = root / f"{profile.name}-startup.log"
    with log_path.open("w+", encoding="utf-8") as log:
        process = subprocess.Popen(
            command, cwd=ROOT, env=env, stdout=log, stderr=subprocess.STDOUT, creationflags=NO_WINDOW,
        )
        try:
            with httpx.Client(base_url=f"http://127.0.0.1:{port}", trust_env=False, timeout=5) as client:
                deadline = time.monotonic() + PROCESS_START_TIMEOUT
                while time.monotonic() < deadline and process.poll() is None:
                    try:
                        response = client.get("/api/health", timeout=1)
                    except httpx.TransportError:
                        time.sleep(0.1)
                        continue
                    assert response.status_code == 200
                    assert response.json()["service"] == "mopple-hoard"
                    break
                else:
                    log.seek(0)
                    raise AssertionError(f"Mopple failed to start (exit={process.poll()}): {log.read()}")
                yield port, client
        finally:
            if process.poll() is None:
                process.terminate()
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=5)


def test_cli_startup_http_agent_and_stdio_isolate_two_data_dirs(tmp_path):
    profile_a = tmp_path / "profile-a"
    profile_b = tmp_path / "profile-b"
    with running_app(tmp_path, profile_a) as (port_a, http_a):
        with running_app(tmp_path, profile_b, use_flags=True) as (_, http_b):
            assert not (tmp_path / "overridden-profile").exists()
            token_a = (profile_a / "mcp-token").read_text(encoding="utf-8").strip()
            token_b = (profile_b / "mcp-token").read_text(encoding="utf-8").strip()
            assert token_a and token_b and token_a != token_b

            body = {"name": "mopple_status", "arguments": {}}
            for client, token, foreign_token in ((http_a, token_a, token_b), (http_b, token_b, token_a)):
                assert client.post("/api/agent/call", json=body).status_code == 401
                assert client.post(
                    "/api/agent/call", json=body, headers={"Authorization": f"Bearer {foreign_token}"},
                ).status_code == 401
                call = client.post("/api/agent/call", json=body, headers={"Authorization": f"Bearer {token}"})
                assert call.status_code == 200
                assert call.json() == client.get("/api/health").json()

            catalogue = http_a.get("/api/agent/tools").json()["tools"]
            health = http_a.get("/api/health").json()
            assert set(health["modules"]) == {"store", "brain", "embed", "tools", "catalog", "skillbank", "ontology", "known"}
            assert all(isinstance(value, bool) for value in health["modules"].values())
            asyncio.run(asyncio.wait_for(check_stdio(profile_a, port_a, catalogue, health), timeout=PROCESS_START_TIMEOUT))


async def check_stdio(profile, port, catalogue, expected_health):
    params = StdioServerParameters(
        command=sys.executable, args=[str(ROOT / "mcp_server.py")], cwd=ROOT, env=isolated_env(profile, port),
    )
    async with stdio_client(params) as (reader, writer):
        async with ClientSession(reader, writer) as session:
            await session.initialize()
            tools = (await session.list_tools()).tools
            assert [(tool.name, tool.inputSchema) for tool in tools] == [
                (entry["name"], entry["inputSchema"]) for entry in catalogue
            ]
            result = await session.call_tool("mopple_status", {})
            assert not result.isError
            assert json.loads(result.content[0].text) == expected_health


def test_stdio_without_running_app_leaves_profile_untouched(tmp_path):
    profile = tmp_path / "stopped-profile"
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    env = isolated_env(profile, port)
    env["MOPPLE_BRIDGE_AUTOSTART"] = "1"
    result = subprocess.run(
        [sys.executable, str(ROOT / "mcp_server.py")], cwd=ROOT, env=env,
        capture_output=True, text=True, timeout=PROCESS_START_TIMEOUT, creationflags=NO_WINDOW,
    )
    assert result.returncode != 0
    assert "Open Mopple's Hoard" in result.stderr
    assert not profile.exists()


def test_manifest_matches_cli_and_bridge():
    manifest = json.loads((ROOT / "faustus-plugin.json").read_text(encoding="utf-8"))
    assert manifest["id"] == "mopple"
    assert manifest["app"]["url_default"] == f"http://127.0.0.1:{DEFAULT_PORT}"
    assert manifest["app"]["health"] == {"path": "/api/health", "expect": {"service": "mopple-hoard"}}
    assert manifest["app"]["launch_hint"]["argv"] == ["-m", "mopple_hoard", "--no-browser"]
    assert manifest["x-family"]["isolated_instance"] == {"data_env": "MOPPLE_DATA_DIR", "port_env": "MOPPLE_PORT"}
    assert manifest["mcp"]["args"] == ["{MOPPLE_DIR}/mcp_server.py"]
