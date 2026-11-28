#!/usr/bin/env python3
"""Stdio MCP client wrapper that connects any IDE (VS Code, Cursor, Antigravity, etc.)
to the running Tasker Custom Provider <-> MCP Bridge daemon.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
SERVER_SCRIPT = HERE / "tasker_bridge_server.py"
BRIDGE_URL = os.environ.get("TASKER_BRIDGE_URL", "http://127.0.0.1:8765").rstrip("/")


def _http_json(method: str, path: str, payload: dict[str, Any] | None = None, timeout: float = 60.0) -> Any:
    url = f"{BRIDGE_URL}{path}"
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    headers = {"Content-Type": "application/json"} if payload is not None else {}
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        raw = resp.read().decode("utf-8")
        return json.loads(raw) if raw else {}


def ensure_daemon_running() -> None:
    try:
        _http_json("GET", "/health", timeout=1.5)
        return
    except Exception:
        pass

    # Auto-launch daemon in background if not already running
    kwargs: dict[str, Any] = {
        "stdin": subprocess.DEVNULL,
        "stdout": subprocess.DEVNULL,
        "stderr": subprocess.DEVNULL,
    }
    if os.name == "nt":
        kwargs["creationflags"] = subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP
    else:
        kwargs["start_new_session"] = True

    subprocess.Popen([sys.executable, str(SERVER_SCRIPT)], **kwargs)
    for _ in range(20):
        time.sleep(0.2)
        try:
            _http_json("GET", "/health", timeout=1.0)
            return
        except Exception:
            continue


def write_message(msg: dict[str, Any]) -> None:
    sys.stdout.write(json.dumps(msg, ensure_ascii=False) + "\n")
    sys.stdout.flush()


def main() -> None:
    if hasattr(sys.stdin, "reconfigure"):
        sys.stdin.reconfigure(encoding="utf-8")
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", newline="\n")

    ensure_daemon_running()

    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            req = json.loads(line)
        except Exception as exc:
            write_message(
                {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": f"Parse error: {exc}"}}
            )
            continue

        try:
            resp = _http_json("POST", "/mcp", req, timeout=125.0)
        except urllib.error.URLError as exc:
            req_id = req.get("id")
            if req_id is None:
                continue
            resp = {
                "jsonrpc": "2.0",
                "id": req_id,
                "error": {"code": -32000, "message": f"Bridge daemon unreachable at {BRIDGE_URL}: {exc}"},
            }
        except Exception as exc:
            req_id = req.get("id")
            if req_id is None:
                continue
            resp = {
                "jsonrpc": "2.0",
                "id": req_id,
                "error": {"code": -32603, "message": str(exc)},
            }

        # /mcp returns 202 empty dict for notifications (no id)
        if req.get("id") is not None and isinstance(resp, dict) and resp:
            write_message(resp)


if __name__ == "__main__":
    main()
