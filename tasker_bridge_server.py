#!/usr/bin/env python3
"""Tasker AI Helper Custom Provider <-> MCP Bridge Server.

Acts simultaneously as:
1. An OpenAI-compatible Custom Provider endpoint (/v1/models, /v1/chat/completions)
   for Tasker 6.8.0-beta+ AI Helper.
2. A local bridge control API (/bridge/*) used by tasker_mcp_stdio.py.
3. A Streamable HTTP MCP endpoint (/mcp) for IDEs that connect over HTTP.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import threading
import time
import urllib.parse
import uuid
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
TOOLS_CACHE_PATH = HERE / "tasker_tools_cache.json"
DEFAULT_PORT = int(os.environ.get("TASKER_BRIDGE_PORT", "8765"))
MODEL_ID = "tasker-mcp-bridge"


@dataclass
class PendingCall:
    call_id: str
    name: str
    arguments: dict[str, Any]
    event: threading.Event = field(default_factory=threading.Event)
    result: Any = None
    error: str | None = None


class BridgeState:
    def __init__(self) -> None:
        self.lock = threading.RLock()
        self.tools: list[dict[str, Any]] = self._load_cached_tools()
        self.last_messages: list[dict[str, Any]] = []
        self.last_user_message: str | None = None
        self.last_seen_at: float | None = None
        self.connected_turns: int = 0

        # Active phone HTTP turn state
        self.active_turn_id: int = 0
        self.phone_waiting: bool = False
        self.turn_event: threading.Event | None = None
        self.turn_action: dict[str, Any] | None = None  # {"type": "tool_calls"|"finish", ...}

        # Tool calls queued / awaiting result from Tasker
        self.inflight_calls: dict[str, PendingCall] = {}
        self.phone_connected_cv = threading.Condition(self.lock)

    def _load_cached_tools(self) -> list[dict[str, Any]]:
        if TOOLS_CACHE_PATH.exists():
            try:
                data = json.loads(TOOLS_CACHE_PATH.read_text(encoding="utf-8"))
                if isinstance(data, list):
                    return data
            except Exception:
                pass
        return []

    def save_tools(self, tools: list[dict[str, Any]]) -> None:
        if not tools:
            return
        with self.lock:
            self.tools = tools
            try:
                TOOLS_CACHE_PATH.write_text(
                    json.dumps(tools, indent=2, ensure_ascii=False),
                    encoding="utf-8",
                )
            except Exception as exc:
                print(f"[bridge] Warning: failed to cache tools: {exc}", file=sys.stderr, flush=True)

    def handle_incoming_chat(self, body: dict[str, Any]) -> tuple[int, threading.Event]:
        """Register a new Tasker /chat/completions request and resolve any tool outputs."""
        tools = body.get("tools") or []
        if isinstance(tools, list) and tools:
            self.save_tools(tools)

        messages = body.get("messages") or []
        with self.lock:
            self.last_messages = messages
            self.last_seen_at = time.time()
            self.connected_turns += 1

            # Extract any trailing tool results from Tasker
            trailing_tools: list[dict[str, Any]] = []
            for msg in reversed(messages):
                if isinstance(msg, dict) and msg.get("role") == "tool":
                    trailing_tools.append(msg)
                else:
                    break
            trailing_tools.reverse()

            for tmsg in trailing_tools:
                tc_id = tmsg.get("tool_call_id")
                content = tmsg.get("content")
                matched: PendingCall | None = None
                if tc_id and tc_id in self.inflight_calls:
                    matched = self.inflight_calls.pop(tc_id)
                elif len(self.inflight_calls) == 1:
                    only_key = next(iter(self.inflight_calls))
                    matched = self.inflight_calls.pop(only_key)
                if matched is not None:
                    matched.result = content
                    matched.event.set()

            # Track last user message
            for msg in reversed(messages):
                if isinstance(msg, dict) and msg.get("role") == "user":
                    raw_content = msg.get("content")
                    if isinstance(raw_content, str):
                        self.last_user_message = raw_content
                    elif isinstance(raw_content, list):
                        parts = [
                            p.get("text", "")
                            for p in raw_content
                            if isinstance(p, dict) and p.get("type") == "text"
                        ]
                        self.last_user_message = "\n".join(parts)
                    break

            # Supersede any older waiting turn so it exits cleanly
            if self.turn_event is not None and self.turn_action is None:
                self.turn_action = {"type": "superseded"}
                self.turn_event.set()

            self.active_turn_id += 1
            turn_id = self.active_turn_id
            ev = threading.Event()
            self.turn_event = ev
            self.turn_action = None
            self.phone_waiting = True
            self.phone_connected_cv.notify_all()
            return turn_id, ev

    def mark_turn_closed(self, turn_id: int) -> None:
        with self.lock:
            if self.active_turn_id == turn_id:
                self.phone_waiting = False
                self.turn_event = None
                self.turn_action = None
                # Fail any inflight calls? Keep inflight if Tasker is about to execute them;
                # only clear if superseded/error handled externally.

    def wait_for_phone(self, timeout: float = 30.0) -> bool:
        deadline = time.time() + timeout
        with self.lock:
            while not self.phone_waiting:
                remaining = deadline - time.time()
                if remaining <= 0:
                    return False
                self.phone_connected_cv.wait(timeout=remaining)
            return True

    def dispatch_tool_call(
        self, name: str, arguments: dict[str, Any], timeout: float = 45.0
    ) -> dict[str, Any]:
        call_id = f"call_{uuid.uuid4().hex[:16]}"
        pending = PendingCall(call_id=call_id, name=name, arguments=arguments)

        with self.lock:
            if not self.phone_waiting or self.turn_event is None:
                # Wait briefly in case Tasker is mid-roundtrip from previous tool call
                if not self.wait_for_phone(timeout=min(10.0, timeout)):
                    return {
                        "ok": False,
                        "error": (
                            "Tasker is not currently waiting on an active AI Helper turn. "
                            "Open the AI Helper bubble in Tasker on your phone and send a message "
                            "(e.g. 'connect') to start a bridge session."
                        ),
                    }

            self.inflight_calls[call_id] = pending
            self.turn_action = {
                "type": "tool_calls",
                "calls": [
                    {
                        "id": call_id,
                        "name": name,
                        "arguments_json": json.dumps(arguments, ensure_ascii=False),
                    }
                ],
            }
            self.phone_waiting = False
            ev = self.turn_event
            assert ev is not None
            ev.set()

        finished = pending.event.wait(timeout=timeout)
        if not finished:
            with self.lock:
                self.inflight_calls.pop(call_id, None)
            return {
                "ok": False,
                "error": f"Timed out after {timeout}s waiting for Tasker to return result for '{name}'.",
            }
        if pending.error:
            return {"ok": False, "error": pending.error}
        return {"ok": True, "tool_call_id": call_id, "result": pending.result}

    def finish_turn(self, message: str = "Done.") -> dict[str, Any]:
        with self.lock:
            if not self.phone_waiting or self.turn_event is None:
                return {"ok": False, "error": "No active Tasker turn is waiting."}
            self.turn_action = {"type": "finish", "message": message}
            self.phone_waiting = False
            self.turn_event.set()
            return {"ok": True, "message": message}

    def status_dict(self) -> dict[str, Any]:
        with self.lock:
            return {
                "phone_waiting": self.phone_waiting,
                "active_turn_id": self.active_turn_id,
                "connected_turns": self.connected_turns,
                "tool_count": len(self.tools),
                "tool_names": [
                    t.get("function", {}).get("name")
                    for t in self.tools
                    if isinstance(t, dict) and isinstance(t.get("function"), dict)
                ],
                "last_user_message": self.last_user_message,
                "last_seen_seconds_ago": (
                    round(time.time() - self.last_seen_at, 2)
                    if self.last_seen_at is not None
                    else None
                ),
                "inflight_call_ids": list(self.inflight_calls.keys()),
            }


STATE = BridgeState()


def build_mcp_tools_list() -> list[dict[str, Any]]:
    """Build MCP tools/list entries combining bridge controls + cached Tasker tools."""
    mcp_tools: list[dict[str, Any]] = [
        {
            "name": "tasker_status",
            "description": (
                "Check whether Tasker on the Android device is connected and waiting on an active "
                "AI Helper turn, along with available tool count and last user prompt."
            ),
            "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
        },
        {
            "name": "tasker_wait_for_phone",
            "description": (
                "Wait for Tasker's AI Helper on the phone to connect and open a turn "
                "(after the user sends a message in the AI Helper bubble)."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "timeout_seconds": {
                        "type": "number",
                        "description": "Max seconds to wait (default 30).",
                        "default": 30,
                    }
                },
            },
        },
        {
            "name": "tasker_call_tool",
            "description": (
                "Invoke any Tasker AI Helper tool by exact name and JSON arguments dictionary. "
                "Use this or the individual Tasker tools directly."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "name": {"type": "string", "description": "Exact Tasker tool name."},
                    "arguments": {
                        "type": "object",
                        "description": "JSON arguments object for the tool.",
                        "default": {},
                    },
                },
                "required": ["name"],
            },
        },
        {
            "name": "tasker_get_messages",
            "description": "Return the latest conversation messages sent by Tasker.",
            "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
        },
        {
            "name": "tasker_finish_turn",
            "description": (
                "Send a final text message back to Tasker's AI Helper bubble and end the active turn."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "message": {
                        "type": "string",
                        "description": "Message to display in Tasker's AI Helper chat.",
                    }
                },
                "required": ["message"],
            },
        },
    ]

    seen_names = {t["name"] for t in mcp_tools}
    with STATE.lock:
        raw_tools = list(STATE.tools)

    for entry in raw_tools:
        if not isinstance(entry, dict):
            continue
        fn = entry.get("function") if entry.get("type") == "function" else entry
        if not isinstance(fn, dict):
            continue
        name = fn.get("name")
        if not name or name in seen_names:
            continue
        seen_names.add(name)
        params = fn.get("parameters")
        if not isinstance(params, dict):
            params = {"type": "object", "properties": {}}
        if "type" not in params:
            params = {**params, "type": "object"}
        if params.get("type") == "object" and "properties" not in params:
            params = {**params, "properties": {}}
        mcp_tools.append(
            {
                "name": name,
                "description": fn.get("description") or f"Tasker AI Helper tool: {name}",
                "inputSchema": params,
            }
        )
    return mcp_tools


def execute_mcp_tool_call(name: str, arguments: dict[str, Any]) -> dict[str, Any]:
    """Execute an MCP tools/call request against BridgeState."""
    if name == "tasker_status":
        return {"content": [{"type": "text", "text": json.dumps(STATE.status_dict(), indent=2)}]}

    if name == "tasker_wait_for_phone":
        timeout = float(arguments.get("timeout_seconds", 30))
        ok = STATE.wait_for_phone(timeout=max(1.0, min(timeout, 120.0)))
        payload = {"connected": ok, **STATE.status_dict()}
        return {"content": [{"type": "text", "text": json.dumps(payload, indent=2)}], "isError": not ok}

    if name == "tasker_get_messages":
        with STATE.lock:
            msgs = list(STATE.last_messages)
        return {"content": [{"type": "text", "text": json.dumps(msgs, indent=2, ensure_ascii=False)}]}

    if name == "tasker_finish_turn":
        msg = str(arguments.get("message", "Done."))
        res = STATE.finish_turn(msg)
        return {"content": [{"type": "text", "text": json.dumps(res, indent=2)}], "isError": not res.get("ok")}

    if name == "tasker_call_tool":
        target_name = str(arguments.get("name", ""))
        target_args = arguments.get("arguments") or {}
        if not isinstance(target_args, dict):
            target_args = {}
        res = STATE.dispatch_tool_call(target_name, target_args)
        text = res["result"] if res.get("ok") else json.dumps(res, indent=2)
        if not isinstance(text, str):
            text = json.dumps(text, indent=2, ensure_ascii=False)
        return {"content": [{"type": "text", "text": text}], "isError": not res.get("ok")}

    # Direct Tasker tool call
    res = STATE.dispatch_tool_call(name, arguments or {})
    text = res["result"] if res.get("ok") else json.dumps(res, indent=2)
    if not isinstance(text, str):
        text = json.dumps(text, indent=2, ensure_ascii=False)
    return {"content": [{"type": "text", "text": text}], "isError": not res.get("ok")}


def handle_mcp_jsonrpc(req: dict[str, Any]) -> dict[str, Any] | None:
    req_id = req.get("id")
    method = req.get("method")
    params = req.get("params") or {}

    if method == "notifications/initialized" or (req_id is None and str(method).startswith("notifications/")):
        return None

    if method == "initialize":
        proto = params.get("protocolVersion") or "2024-11-05"
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {
                "protocolVersion": proto,
                "capabilities": {"tools": {"listChanged": True}},
                "serverInfo": {"name": "tasker-mcp-bridge", "version": "0.1.0"},
            },
        }

    if method == "ping":
        return {"jsonrpc": "2.0", "id": req_id, "result": {}}

    if method == "tools/list":
        return {"jsonrpc": "2.0", "id": req_id, "result": {"tools": build_mcp_tools_list()}}

    if method == "tools/call":
        name = params.get("name", "")
        args = params.get("arguments") or {}
        if not isinstance(args, dict):
            args = {}
        result = execute_mcp_tool_call(name, args)
        return {"jsonrpc": "2.0", "id": req_id, "result": result}

    if req_id is None:
        return None
    return {
        "jsonrpc": "2.0",
        "id": req_id,
        "error": {"code": -32601, "message": f"Method not found: {method}"},
    }


def sse_line(payload: dict[str, Any]) -> bytes:
    return f"data: {json.dumps(payload, ensure_ascii=False)}\n\n".encode("utf-8")


class BridgeRequestHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt: str, *args: Any) -> None:
        print(f"[http] {self.address_string()} - {fmt % args}", file=sys.stderr, flush=True)

    def _read_json(self) -> dict[str, Any]:
        length = int(self.headers.get("Content-Length", "0") or "0")
        raw = self.rfile.read(length) if length > 0 else b"{}"
        if not raw:
            return {}
        return json.loads(raw.decode("utf-8"))

    def _send_json(self, code: int, payload: Any) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Connection", "close")
        self.end_headers()
        self.wfile.write(body)
        self.wfile.flush()

    def _norm_path(self) -> str:
        path = urllib.parse.urlparse(self.path).path
        return path.rstrip("/") or "/"

    def do_GET(self) -> None:
        path = self._norm_path()
        if path in ("/models", "/v1/models"):
            self._send_json(
                200,
                {
                    "object": "list",
                    "data": [
                        {
                            "id": MODEL_ID,
                            "object": "model",
                            "created": 1700000000,
                            "owned_by": "tasker-mcp-bridge",
                        }
                    ],
                },
            )
            return

        if path == "/bridge/status":
            self._send_json(200, STATE.status_dict())
            return

        if path == "/bridge/tools":
            self._send_json(200, {"tools": build_mcp_tools_list()})
            return

        if path == "/bridge/messages":
            with STATE.lock:
                msgs = list(STATE.last_messages)
            self._send_json(200, {"messages": msgs})
            return

        if path in ("/", "/health"):
            self._send_json(200, {"ok": True, "service": "tasker-mcp-bridge", **STATE.status_dict()})
            return

        self._send_json(404, {"error": f"Unknown GET path: {path}"})

    def do_POST(self) -> None:
        path = self._norm_path()
        try:
            body = self._read_json()
        except Exception as exc:
            self._send_json(400, {"error": f"Invalid JSON: {exc}"})
            return

        if path in ("/chat/completions", "/v1/chat/completions"):
            self._handle_chat_completions(body)
            return

        if path == "/bridge/call":
            name = str(body.get("name", ""))
            args = body.get("arguments") or {}
            timeout = float(body.get("timeout", 45.0))
            if not name:
                self._send_json(400, {"ok": False, "error": "Missing tool 'name'."})
                return
            self._send_json(200, STATE.dispatch_tool_call(name, args, timeout=timeout))
            return

        if path == "/bridge/finish":
            msg = str(body.get("message", "Done."))
            self._send_json(200, STATE.finish_turn(msg))
            return

        if path == "/bridge/wait":
            timeout = float(body.get("timeout", 30.0))
            ok = STATE.wait_for_phone(timeout=timeout)
            self._send_json(200, {"connected": ok, **STATE.status_dict()})
            return

        if path == "/mcp":
            resp = handle_mcp_jsonrpc(body)
            if resp is None:
                self.send_response(202)
                self.send_header("Content-Length", "0")
                self.send_header("Connection", "close")
                self.end_headers()
                return
            self._send_json(200, resp)
            return

        self._send_json(404, {"error": f"Unknown POST path: {path}"})

    def _handle_chat_completions(self, body: dict[str, Any]) -> None:
        stream = bool(body.get("stream", False))
        model = str(body.get("model") or MODEL_ID)
        chat_id = f"chatcmpl-{uuid.uuid4().hex[:16]}"
        created = int(time.time())

        turn_id, turn_event = STATE.handle_incoming_chat(body)
        print(
            f"[tasker] Turn #{turn_id} opened (stream={stream}, tools={len(STATE.tools)}, "
            f"msgs={len(body.get('messages') or [])})",
            file=sys.stderr,
            flush=True,
        )

        if stream:
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream; charset=utf-8")
            self.send_header("Cache-Control", "no-cache")
            self.send_header("Connection", "close")
            self.end_headers()

            try:
                # Initial empty role delta so OkHttp receives response headers & first chunk immediately
                self.wfile.write(
                    sse_line(
                        {
                            "id": chat_id,
                            "object": "chat.completion.chunk",
                            "created": created,
                            "model": model,
                            "choices": [
                                {"index": 0, "delta": {"role": "assistant", "content": ""}, "finish_reason": None}
                            ],
                        }
                    )
                )
                self.wfile.flush()

                # Wait for next command from IDE (MCP), sending harmless empty-delta keepalives every 10s
                while not turn_event.wait(timeout=10.0):
                    self.wfile.write(
                        sse_line(
                            {
                                "id": chat_id,
                                "object": "chat.completion.chunk",
                                "created": created,
                                "model": model,
                                "choices": [{"index": 0, "delta": {"content": ""}, "finish_reason": None}],
                            }
                        )
                    )
                    self.wfile.flush()

                with STATE.lock:
                    action = STATE.turn_action

                if not action or action.get("type") == "superseded":
                    return

                if action.get("type") == "tool_calls":
                    calls = action["calls"]
                    delta_calls = [
                        {
                            "index": idx,
                            "id": c["id"],
                            "type": "function",
                            "function": {"name": c["name"], "arguments": c["arguments_json"]},
                        }
                        for idx, c in enumerate(calls)
                    ]
                    self.wfile.write(
                        sse_line(
                            {
                                "id": chat_id,
                                "object": "chat.completion.chunk",
                                "created": created,
                                "model": model,
                                "choices": [
                                    {"index": 0, "delta": {"tool_calls": delta_calls}, "finish_reason": None}
                                ],
                            }
                        )
                    )
                    self.wfile.write(
                        sse_line(
                            {
                                "id": chat_id,
                                "object": "chat.completion.chunk",
                                "created": created,
                                "model": model,
                                "choices": [{"index": 0, "delta": {}, "finish_reason": "tool_calls"}],
                            }
                        )
                    )
                else:
                    text = action.get("message", "Done.")
                    self.wfile.write(
                        sse_line(
                            {
                                "id": chat_id,
                                "object": "chat.completion.chunk",
                                "created": created,
                                "model": model,
                                "choices": [
                                    {"index": 0, "delta": {"content": text}, "finish_reason": None}
                                ],
                            }
                        )
                    )
                    self.wfile.write(
                        sse_line(
                            {
                                "id": chat_id,
                                "object": "chat.completion.chunk",
                                "created": created,
                                "model": model,
                                "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}],
                            }
                        )
                    )

                self.wfile.write(b"data: [DONE]\n\n")
                self.wfile.flush()
            except (BrokenPipeError, ConnectionResetError, OSError) as exc:
                print(f"[tasker] Turn #{turn_id} socket closed: {exc}", file=sys.stderr, flush=True)
            finally:
                STATE.mark_turn_closed(turn_id)
            return

        # Non-streaming fallback
        try:
            turn_event.wait(timeout=55.0)
            with STATE.lock:
                action = STATE.turn_action
            if not action or action.get("type") == "superseded":
                self._send_json(
                    200,
                    {
                        "id": chat_id,
                        "object": "chat.completion",
                        "created": created,
                        "model": model,
                        "choices": [
                            {
                                "index": 0,
                                "message": {"role": "assistant", "content": "Bridge standby timed out; send another message to reconnect."},
                                "finish_reason": "stop",
                            }
                        ],
                    },
                )
                return

            if action.get("type") == "tool_calls":
                tool_calls = [
                    {
                        "id": c["id"],
                        "type": "function",
                        "function": {"name": c["name"], "arguments": c["arguments_json"]},
                    }
                    for c in action["calls"]
                ]
                self._send_json(
                    200,
                    {
                        "id": chat_id,
                        "object": "chat.completion",
                        "created": created,
                        "model": model,
                        "choices": [
                            {
                                "index": 0,
                                "message": {"role": "assistant", "content": None, "tool_calls": tool_calls},
                                "finish_reason": "tool_calls",
                            }
                        ],
                    },
                )
            else:
                self._send_json(
                    200,
                    {
                        "id": chat_id,
                        "object": "chat.completion",
                        "created": created,
                        "model": model,
                        "choices": [
                            {
                                "index": 0,
                                "message": {"role": "assistant", "content": action.get("message", "Done.")},
                                "finish_reason": "stop",
                            }
                        ],
                    },
                )
        finally:
            STATE.mark_turn_closed(turn_id)


def main() -> None:
    parser = argparse.ArgumentParser(description="Tasker Custom Provider <-> MCP Bridge Server")
    parser.add_argument("--host", default="0.0.0.0", help="Bind address (default 0.0.0.0)")
    parser.add_argument("--port", type=int, default=DEFAULT_PORT, help=f"Port (default {DEFAULT_PORT})")
    args = parser.parse_args()

    server = ThreadingHTTPServer((args.host, args.port), BridgeRequestHandler)
    print(
        f"[bridge] Listening on http://{args.host}:{args.port} "
        f"(OpenAI Custom Provider: /v1, HTTP MCP: /mcp)",
        file=sys.stderr,
        flush=True,
    )
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\n[bridge] Shutting down.", file=sys.stderr, flush=True)
        server.server_close()


if __name__ == "__main__":
    main()
