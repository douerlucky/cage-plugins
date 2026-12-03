"""Read local session snapshots for the Cage plugin view over MCP stdio."""

import json
import os
from pathlib import Path
import re
import sqlite3
import stat
import sys
from datetime import datetime, timezone
from turn_records import SESSION_ID, TurnRecorder, instant, public_event, recent_turns

runtime = None  # Only the Cage MCP entry point owns the overlay.


SNAPSHOT_NAME = re.compile(r"([0-9a-f]{32})\.[01]\.json")
STATE_DIR = Path.home() / ".local" / "state" / "cage-xiaoke"
PROTOCOLS = ("2025-11-25", "2025-06-18", "2025-03-26", "2024-11-05")


def quota(window, now):
    if not isinstance(window, dict):
        return None
    percent = window.get("remainingPercent")
    if type(percent) not in (float, int) or not 0 <= percent <= 100:
        return None
    reset = window.get("resetsAt")
    if reset is not None:
        boundary = instant(reset)
        if boundary is None or boundary <= now:
            return None
    return {"remainingPercent": percent, "resetsAt": reset}


def load_slot(session, slot):
    path = STATE_DIR / f"{session}.{slot}.json"
    # Refuse pipes, symlinks and oversized input. Only fields defined by our
    # protocol are ever copied into a tool response.
    try:
        if path.is_symlink() or not path.is_file():
            return None
        flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
        with os.fdopen(os.open(path, flags), "rb") as handle:
            info = os.fstat(handle.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_size > 8192:
                return None
            data = json.loads(handle.read(8193))
    except (OSError, ValueError, UnicodeError, RecursionError):
        return None
    if not isinstance(data, dict) or data.get("sessionId") != session:
        return None
    if type(data.get("revision")) is not int or data["revision"] < 1 or not instant(data.get("updatedAt")):
        return None
    return data


def get_status(session):
    if not isinstance(session, str) or not SESSION_ID.fullmatch(session):
        raise ValueError("会话编号无效。")
    slots = (load_slot(session, slot) for slot in (0, 1))
    snapshot = max((s for s in slots if s is not None), key=lambda s: s["revision"], default=None)
    if snapshot is None:
        raise ValueError("找不到此会话的可读记录。请在目标 Code 会话输入 /xiaoke-session。")
    now = datetime.now(timezone.utc)
    measured = snapshot.get("quotaAt") if instant(snapshot.get("quotaAt")) else None
    return {
        "sessionId": session, "updatedAt": snapshot["updatedAt"], "quotaAt": measured,
        "fiveHour": quota(snapshot.get("fiveHour"), now) if measured else None,
        "sevenDay": quota(snapshot.get("sevenDay"), now) if measured else None,
        "lastEvent": public_event(snapshot.get("lastEvent")),
    }


def list_sessions():
    try:
        entries = STATE_DIR.iterdir()
        identifiers = {m[1] for path in entries if (m := SNAPSHOT_NAME.fullmatch(path.name))}
    except FileNotFoundError:
        return {"sessions": []}
    sessions = []
    for session in identifiers:
        try:
            status = get_status(session)
        except ValueError:
            continue
        sessions.append({"id": session, "updatedAt": status["updatedAt"]})
    sessions.sort(key=lambda row: instant(row["updatedAt"]), reverse=True)
    return {"sessions": sessions}


def tool(name, description, properties, required):
    return {
        "name": name, "description": description,
        "inputSchema": {"type": "object", "properties": properties, "required": required,
                        "additionalProperties": False},
        "annotations": {"readOnlyHint": True, "openWorldHint": False},
        "_meta": {"ui": {"visibility": ["app"]}},
    }


TOOLS = [
    tool("xiaoke_list_sessions", "列出本机的小克配对编号和更新时间", {}, []),
    tool("xiaoke_get_status", "读取所选会话的额度及最近一次主回复的结果",
         {"sessionId": {"type": "string", "pattern": "^[0-9a-f]{32}$"}}, ["sessionId"]),
    tool("xiaoke_recent_turns", "查询最近回合的窗口额度变化、Token 数及 API 等价费用估算",
         {"limit": {"type": "integer", "minimum": 1, "maximum": 100},
          "sessionId": {"type": "string", "pattern": "^[0-9a-f]{32}$"}}, []),
    tool("xiaoke_overlay_status", "查看默认 Claude Desktop 挂件的启动状态", {}, []),
    tool("xiaoke_overlay_visible", "在默认 Claude Desktop 显示或隐藏小克",
         {"enabled": {"type": "boolean"}}, ["enabled"]),
]
TOOLS[-1]["annotations"]["readOnlyHint"] = False


def call_tool(params):
    name = params.get("name")
    args = params.get("arguments", {})
    try:
        if name == "xiaoke_list_sessions" and args == {}:
            payload = list_sessions()
        elif name == "xiaoke_get_status" and isinstance(args, dict) and set(args) == {"sessionId"}:
            payload = get_status(args["sessionId"])
        elif name == "xiaoke_recent_turns" and isinstance(args, dict) and not (set(args) - {"limit", "sessionId"}):
            payload = {"turns": recent_turns(STATE_DIR, args.get("limit", 12), args.get("sessionId"))}
        elif name == "xiaoke_overlay_status" and args == {} and runtime:
            payload = runtime.status()
        elif (name == "xiaoke_overlay_visible" and isinstance(args, dict) and set(args) == {"enabled"}
              and type(args["enabled"]) is bool and runtime):
            runtime.set_enabled(args["enabled"])
            payload = runtime.status()
        else:
            raise ValueError("工具名或参数无效。")
    except (OSError, ValueError, sqlite3.Error) as error:
        message = str(error) if isinstance(error, ValueError) else "无法读取本地小克状态目录。"
        return {"isError": True, "content": [{"type": "text", "text": message}]}
    return {"structuredContent": payload, "content": [{"type": "text", "text": json.dumps(payload)}]}


def dispatch(request):
    if not isinstance(request, dict) or request.get("jsonrpc") != "2.0":
        return {"jsonrpc": "2.0", "id": None, "error": {"code": -32600, "message": "Invalid request"}}
    if "id" not in request:
        return None
    response = {"jsonrpc": "2.0", "id": request["id"]}
    method = request.get("method")
    params = request.get("params", {})
    if not isinstance(params, dict):
        response["error"] = {"code": -32602, "message": "Invalid params"}
    elif method == "initialize":
        version = params.get("protocolVersion")
        response["result"] = {
            "protocolVersion": version if version in PROTOCOLS else PROTOCOLS[0],
            "capabilities": {"tools": {}}, "serverInfo": {"name": "cage-xiaoke", "version": "0.1.0"},
        }
    elif method == "ping":
        response["result"] = {}
    elif method == "tools/list":
        response["result"] = {"tools": TOOLS}
    elif method == "tools/call":
        response["result"] = call_tool(params)
    else:
        response["error"] = {"code": -32601, "message": "Method not found"}
    return response


if __name__ == "__main__":
    from overlay_runtime import OverlayRuntime
    from bridge_marketplace import prepare_marketplace
    try:
        prepare_marketplace()
    except (OSError, ValueError):
        print("Xiaoke: could not prepare the optional local bridge marketplace.", file=sys.stderr, flush=True)
    runtime = OverlayRuntime()
    recorder = TurnRecorder(STATE_DIR)
    try:
        for line in sys.stdin.buffer:
            try:
                response = dispatch(json.loads(line))
            except (UnicodeError, ValueError, RecursionError):
                response = {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "Parse error"}}
            if response is not None:
                print(json.dumps(response, separators=(",", ":")), flush=True)
    finally:
        recorder.close()
        runtime.close()
