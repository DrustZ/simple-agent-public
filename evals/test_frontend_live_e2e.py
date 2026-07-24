"""Live HTTP citation click-through smoke with uvicorn + the React DOM.

Unlike the fast mocked frontend suite, this test keeps the real FastAPI route,
serialization, CorpusStore, markdown projection, and React highlight logic.
It is skipped only when the local Node workspace has not been installed.
"""

from __future__ import annotations

import os
import shutil
import socket
import subprocess
import threading
import time
from pathlib import Path
from urllib.request import urlopen

import pytest
import uvicorn

from agent.server import app


ROOT = Path(__file__).resolve().parents[1]
FRONTEND = ROOT / "frontend"
MIN_NODE_MAJOR = 18  # jsdom's dependency chain is ESM-only below this


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _node_major(node: str) -> int:
    try:
        out = subprocess.run([node, "--version"], text=True, capture_output=True,
                             timeout=10, check=False).stdout.strip()
        return int(out.lstrip("v").split(".")[0])
    except (OSError, ValueError, subprocess.SubprocessError):
        return -1


def _modern_node_bin() -> str | None:
    """Directory holding a Node >= MIN_NODE_MAJOR, or None.

    The system `node` is often an old default (this machine ships v16), so fall
    back to well-known modern installs before skipping.
    """
    on_path = shutil.which("node")
    if on_path and _node_major(on_path) >= MIN_NODE_MAJOR:
        return str(Path(on_path).parent)
    for candidate in ("/opt/homebrew/opt/node@22/bin", "/opt/homebrew/opt/node@20/bin",
                      "/usr/local/opt/node@22/bin", "/usr/local/opt/node@20/bin",
                      "/opt/homebrew/bin", "/usr/local/bin"):
        node = Path(candidate) / "node"
        if node.is_file() and _node_major(str(node)) >= MIN_NODE_MAJOR:
            return candidate
    return None


def test_live_citation_click_reaches_real_corpus_and_highlights_gold():
    if not (FRONTEND / "node_modules").is_dir():
        pytest.skip("frontend dependencies are not installed (npm install)")
    node_bin = _modern_node_bin()
    if node_bin is None:
        pytest.skip(f"no Node >= {MIN_NODE_MAJOR} found; jsdom cannot run "
                    "(install node@22 or put a modern node on PATH)")

    try:
        port = _free_port()
    except PermissionError:
        pytest.skip("sandbox forbids binding an ephemeral localhost port")
    server = uvicorn.Server(uvicorn.Config(
        app, host="127.0.0.1", port=port, log_level="error", access_log=False,
    ))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    base = f"http://127.0.0.1:{port}"
    try:
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            try:
                with urlopen(f"{base}/health", timeout=0.5) as response:
                    if response.status == 200:
                        break
            except OSError:
                time.sleep(0.05)
        else:
            pytest.fail("ephemeral uvicorn server did not become ready")

        env = os.environ.copy()
        env["MEDAI_E2E_API_URL"] = base
        env["PATH"] = node_bin + os.pathsep + env.get("PATH", "")
        result = subprocess.run(
            ["npm", "run", "test:live-citation"],
            cwd=FRONTEND,
            env=env,
            text=True,
            capture_output=True,
            timeout=90,
            check=False,
        )
        assert result.returncode == 0, result.stdout + "\n" + result.stderr
        assert "PASS evidence_supports_claim" in result.stdout
    finally:
        server.should_exit = True
        thread.join(timeout=5)
