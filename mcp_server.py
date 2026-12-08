"""
Meeting Notes MCP Server - Step 1 (minimal version)

Started by mcp_client.py as a subprocess. The two talk through stdin / stdout,
one JSON-RPC message per line.

Only one tool for now: save_meeting
  - Saves one meeting (outline, start time, end time, location, members) to meetings.json
  - Any field that isn't mentioned is stored as "nothing"
  - Returns the saved record as an envelope (structured data + a small table for display)
"""
import json
import sys
from pathlib import Path

from common import error_envelope, make_envelope, normalize_meeting, to_mcp_result  # common.py 要跟這個檔放同一層
from write_guard import scan_object_for_injection

DATA_FILE = Path(__file__).with_name("meetings.json")  # meetings.json next to this file
NOTHING = "nothing"

# Field name -> label shown in the table (this also decides the order)
FIELDS = {
    "outline": "Outline",
    "start_time": "Start time",
    "end_time": "End time",
    "location": "Location",
    "members": "Members",
}


# ===== 1. Tool definition =====
# tools/list sends this to the client as-is. The LLM reads these descriptions
# to decide WHEN to call the tool and HOW to fill in each argument.
TOOLS = [
    {
        "name": "save_meeting",
        "description": "Save a meeting record. Use this only when the user describes a meeting "
                       'that should be recorded. If a field is not mentioned, use "nothing".',
        "inputSchema": {
            "type": "object",
            "properties": {
                "outline": {
                    "type": "string",
                    "description": "What the meeting is about or what they will do, in the user's own language",
                },
                "start_time": {"type": "string", "description": "Start time in YYYY-MM-DD HH:MM format"},
                "end_time": {"type": "string", "description": "End time in YYYY-MM-DD HH:MM format"},
                "location": {
                    "type": "string",
                    "description": "Where the meeting takes place, copied exactly as the user wrote it",
                },
                "members": {
                    "type": "string",
                    "description": "Names of the people attending, copied exactly as written, separated by commas",
                },
            },
            "required": list(FIELDS),
        },
    },
]


# ===== 2. Tool implementation =====
def clean(value) -> str:
    """Turn whatever the LLM sent into a tidy string; empty or "none"-like values become "nothing"."""
    if isinstance(value, list):  # The LLM sometimes sends ["Chen", "Lin"] instead of "Chen, Lin"
        value = ", ".join(str(v) for v in value)
    text = str(value or "").strip()
    if text.lower() in {"", "none", "null", "n/a", "nothing", "not mentioned"}:
        return NOTHING
    return text


def load_meetings() -> list:
    if not DATA_FILE.exists():
        return []
    # utf-8-sig also accepts files saved with a BOM (e.g. created in Windows Notepad)
    text = DATA_FILE.read_text(encoding="utf-8-sig").strip()
    if not text:  # An empty file just means "no meetings yet"
        return []
    data = json.loads(text)
    if not isinstance(data, list):
        raise ValueError("meetings.json must contain a JSON array")
    return data


def save_meetings(meetings: list):
    # ensure_ascii=False keeps Chinese readable in the file; indent=2 makes it easy to read
    DATA_FILE.write_text(json.dumps(meetings, ensure_ascii=False, indent=2), encoding="utf-8")


def format_table(meeting: dict) -> str:
    lines = [f"Meeting #{meeting['id']} saved", "-" * 40]
    for field, label in FIELDS.items():
        lines.append(f"{label:<10} | {meeting[field]}")
    lines.append("-" * 40)
    return "\n".join(lines)


def save_meeting(args: dict) -> dict:  # 改成回傳 meeting dict，表格交給 handle_request 去做
    meetings = load_meetings()
    next_id = max((m.get("id", 0) for m in meetings if isinstance(m, dict) and isinstance(m.get("id"), int)), default=0) + 1
    meeting = {"id": next_id}
    for field in FIELDS:
        meeting[field] = clean(args.get(field))
    meetings.append(meeting)
    save_meetings(meetings)
    return meeting


# ===== 3. JSON-RPC handling =====
def handle_request(req: dict):
    if not isinstance(req, dict):
        return {"jsonrpc": "2.0", "id": None, "error": {"code": -32600, "message": "Invalid Request"}}
    if "id" not in req:  # A notification (e.g. notifications/initialized): never reply
        return None

    req_id = req["id"]
    method = req.get("method")
    params = req.get("params") or {}

    if method == "initialize":  # Handshake: tell the client who we are and that we have tools
        result = {
            "protocolVersion": params.get("protocolVersion", "2025-06-18"),
            "capabilities": {"tools": {}},
            "serverInfo": {"name": "meeting-notes", "version": "0.1.0"},
        }
    elif method == "tools/list":  # The client asks which tools exist
        result = {"tools": TOOLS}
    elif method == "tools/call" and params.get("name") == "save_meeting":
        args = params.get("arguments") or {}
        injection_hits = scan_object_for_injection(args)
        if injection_hits:
            env = error_envelope(
                "meeting",
                "save_meeting",
                "偵測到疑似提示注入指令，已拒絕寫入：" + "；".join(injection_hits),
                args,
            )
            result = to_mcp_result(env)
            return {"jsonrpc": "2.0", "id": req_id, "result": result}
        try:
            meeting = save_meeting(args)
            env = make_envelope("meeting", "save_meeting",
                                data={"meeting": normalize_meeting(meeting)},
                                display=format_table(meeting),
                                input_summary=f"會議 #{meeting['id']}",
                                arguments=args)
        except (json.JSONDecodeError, ValueError, OSError) as e:
            env = error_envelope("meeting", "save_meeting", f"無法讀取或寫入 meetings.json：{e}", args)
        result = to_mcp_result(env)
    else:
        message = f"Unknown method or tool: {method} {params.get('name') or ''}".strip()
        return {"jsonrpc": "2.0", "id": req_id, "error": {"code": -32601, "message": message}}

    return {"jsonrpc": "2.0", "id": req_id, "result": result}


def main():
    sys.stdin.reconfigure(encoding="utf-8")
    # stdout is reserved for JSON-RPC messages; print debug output to stderr instead
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        req = None
        try:
            req = json.loads(line)
            res = handle_request(req)
        except json.JSONDecodeError:
            res = {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "Parse error"}}
        except Exception as e:  # Report the error instead of crashing, so the client isn't left waiting
            print(f"[server error] {e!r}", file=sys.stderr)
            req_id = req.get("id") if isinstance(req, dict) else None
            res = {"jsonrpc": "2.0", "id": req_id, "error": {"code": -32603, "message": str(e)}}
        if res:
            # json.dumps escapes non-ASCII as \uXXXX by default, so every line is pure ASCII
            # and won't get garbled on Windows if the two processes use different encodings
            print(json.dumps(res), flush=True)


if __name__ == "__main__":
    main()