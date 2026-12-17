"""Campus library resources and tools for Chapter 12 (Student Lab - Pure JSON-RPC 2.0)."""

import asyncio
import json
import sys
from typing import Any

# ---------------------------------------------------------------------------
# 1. Domain Data: Resources & Room Schedule
# ---------------------------------------------------------------------------
RESOURCES = {
    "library://rules/loans": {
        "name": "Library loan rules",
        "mimeType": "text/plain",
        "text": "Students can borrow a book for 14 days.",
    },
    # -----------------------------------------------------------------------
    # TODO 1 (Lesson 1): Add the study room rules resource to `RESOURCES`.
    # Clue 1: Check `ROOM_RULES_URI` at the top of `chapter12_client_student.py`.
    # Clue 2: Follow the exact dictionary structure of "library://rules/loans" above
    #         with text: "Students can use a study room for up to two hours."
    # -----------------------------------------------------------------------
    "library://rules/rooms": {
        "name": "Study room rules",
        "mimeType": "text/plain",
        "text": "Students can use a study room for up to two hours.",
    },
    "library://info/hours": {
        "name": "Library opening hours",
        "mimeType": "text/plain",
        "text": "The library opens at 9 a.m. on weekdays.",
    },
}

TOOLS = [
    {
        "name": "check_room",
        "description": "Check a study room at the start of the given hour, using a 24-hour clock.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "room": {"type": "string", "enum": ["A", "B"]},
                "hour": {"type": "integer", "minimum": 9, "maximum": 17},
            },
            "required": ["room", "hour"],
        },
    },
    {
        "name": "count_seats",
        "description": "Count seats in a study room.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "room": {"type": "string", "enum": ["A", "B"]},
            },
            "required": ["room"],
        },
    },
]

ROOM_STATUS = {("A", 14): "free", ("B", 14): "busy"}
ROOM_SEATS = {"A": 4, "B": 6}


def send_jsonrpc(payload: dict[str, Any]) -> None:
    """Write one UTF-8 JSON-RPC line to stdout and flush immediately."""
    sys.stdout.write(json.dumps(payload, ensure_ascii=False) + "\n")
    sys.stdout.flush()


# ---------------------------------------------------------------------------
# 2. Tool Execution & Schema Validation (No Decorators!)
# ---------------------------------------------------------------------------
async def execute_tool(name: str, arguments: dict[str, Any]) -> str:
    if name == "check_room":
        room = arguments.get("room")
        hour = arguments.get("hour")
        if room not in ("A", "B"):
            raise ValueError(f"Invalid room '{room}': must be 'A' or 'B'.")

        # -------------------------------------------------------------------
        # TODO 3 (Lesson 2): Validate `hour` so invalid strings like "two"
        #       or out-of-range numbers are rejected with a ValueError.
        # Clue 1: Check `TOOLS[0]["inputSchema"]` above (integer from 9 to 17).
        # Clue 2: In Python, `isinstance(True, int)` is True, so exclude `bool`!
        #         Raise `ValueError(...)` if invalid.
        # -------------------------------------------------------------------
        if isinstance(hour, bool) or not isinstance(hour, int) or not 9 <= hour <= 17:
            raise ValueError(f"Invalid hour {hour!r}: must be an integer from 9 to 17.")

        status = ROOM_STATUS.get((room, hour))
        if status is None:
            return f"No sample data for Room {room} at {hour:02}:00."
        return f"Room {room} is {status} at {hour:02}:00."

    elif name == "count_seats":
        room = arguments.get("room")
        if room not in ("A", "B"):
            raise ValueError(f"Invalid room '{room}': must be 'A' or 'B'.")
        return str(ROOM_SEATS[room])

    else:
        raise ValueError(f"Unknown tool: {name}")


# ---------------------------------------------------------------------------
# 3. JSON-RPC 2.0 Request Dispatcher
# ---------------------------------------------------------------------------
async def handle_request(request: dict[str, Any]) -> None:
    req_id = request.get("id")
    method = request.get("method")
    params = request.get("params") or {}

    try:
        if method == "initialize":
            result = {
                "protocolVersion": "2026-07-28",
                "serverInfo": {"name": "Campus Library", "version": "1.0.0"},
                "capabilities": {"resources": {}, "tools": {}},
            }
            send_jsonrpc({"jsonrpc": "2.0", "id": req_id, "result": result})

        elif method == "resources/list":
            res_list = [
                {
                    "uri": uri,
                    "name": info["name"],
                    "mimeType": info["mimeType"],
                }
                for uri, info in RESOURCES.items()
            ]
            send_jsonrpc({"jsonrpc": "2.0", "id": req_id, "result": {"resources": res_list}})

        elif method == "resources/read":
            uri = params.get("uri")
            if uri not in RESOURCES:
                send_jsonrpc({
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "error": {"code": -32602, "message": f"Unknown resource URI: {uri}"},
                })
                return
            info = RESOURCES[uri]
            contents = [{"uri": uri, "mimeType": info["mimeType"], "text": info["text"]}]
            send_jsonrpc({"jsonrpc": "2.0", "id": req_id, "result": {"contents": contents}})

        elif method == "tools/list":
            send_jsonrpc({"jsonrpc": "2.0", "id": req_id, "result": {"tools": TOOLS}})

        elif method == "tools/call":
            tool_name = params.get("name", "")
            arguments = params.get("arguments") or {}
            text = await execute_tool(tool_name, arguments)
            result = {"content": [{"type": "text", "text": text}], "isError": False}
            send_jsonrpc({"jsonrpc": "2.0", "id": req_id, "result": result})

        else:
            if req_id is not None:
                send_jsonrpc({
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "error": {"code": -32601, "message": f"Method not found: {method}"},
                })

    except ValueError as err:
        send_jsonrpc({
            "jsonrpc": "2.0",
            "id": req_id,
            "error": {"code": -32602, "message": str(err)},
        })
    except Exception as err:
        send_jsonrpc({
            "jsonrpc": "2.0",
            "id": req_id,
            "error": {"code": -32000, "message": str(err)},
        })


async def main() -> None:
    while True:
        line = await asyncio.to_thread(sys.stdin.readline)
        if not line:
            break
        raw = line.strip()
        if not raw:
            continue
        req = json.loads(raw)
        asyncio.create_task(handle_request(req))


if __name__ == "__main__":
    if sys.platform == "win32":
        sys.stdin.reconfigure(encoding="utf-8")
        sys.stdout.reconfigure(encoding="utf-8")
    asyncio.run(main())