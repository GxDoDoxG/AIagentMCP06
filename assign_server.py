"""
assign_server.py  任務指派 Agent (System 1)

透過 stdin / stdout 提供 MCP JSON-RPC 服務，只有兩個 tool：
  - assign_tasks
  - get_team_and_tasks

所有回傳都使用 common.py 定義的共通信封，System 1 原則：
  不主動攔截或修正 LLM 的邏輯瑕疵；若有異常，僅透過 check_envelope() 回報警告與記錄。
"""
import json
import sys
from datetime import datetime
from pathlib import Path

sys.dont_write_bytecode = True

from common import (
    check_envelope,
    error_envelope,
    make_envelope,
    none_if_missing,
    to_mcp_result,
)

AGENT = "assign"
STATE_FILE = Path(__file__).with_name("project_state.json")

TOOLS = [
    {
        "name": "assign_tasks",
        "description": "Assign or unassign tasks across the project team based on the user's instruction. "
                       "Use this whenever the user wants to distribute work among members or clarify who is responsible.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "assignments": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": {
                            "task_id": {"type": "string", "description": "Task id such as t1 or another task identifier from project_state.json"},
                            "owner": {"type": "string", "description": "Member name to whom this task is assigned"},
                            "reason": {"type": "string", "description": "Why this assignment is appropriate"},
                            "workload_after_hours": {"type": "number", "description": "Estimated workload after regular hours, in hours"},
                        },
                        "required": ["task_id", "owner", "reason", "workload_after_hours"],
                    },
                },
                "unassigned": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": {
                            "task_id": {"type": "string", "description": "Task id to remove from a member"},
                            "reason": {"type": "string", "description": "Why it is left unassigned"},
                        },
                        "required": ["task_id", "reason"],
                    },
                },
            },
            "required": ["assignments", "unassigned"],
        },
    },
    {
        "name": "get_team_and_tasks",
        "description": "Read the current project state and return the members list and tasks list.",
        "inputSchema": {
            "type": "object",
            "properties": {},
        },
    },
]


def load_state() -> dict:
    state = {}
    if STATE_FILE.exists():
        text = STATE_FILE.read_text(encoding="utf-8-sig").strip()
        if text:
            state = json.loads(text)
    state.setdefault("members", [])
    state.setdefault("tasks", [])
    return state


def save_state(state: dict):
    STATE_FILE.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")


def find_task(tasks: list, task_id: str):
    task_id = str(task_id or "").strip()
    if not task_id:
        return None
    for task in tasks:
        if str(task.get("id")) == task_id:
            return task
    for task in tasks:
        if str(task.get("title", "")).lower() == task_id.lower():
            return task
    return None


def format_member(member) -> str:
    if isinstance(member, str):
        return member
    if isinstance(member, dict):
        name = member.get("name") or member.get("member") or "unknown"
        skills = member.get("skills") or member.get("skill") or []
        hours = member.get("available_hours")
        if hours is None:
            hours = member.get("hours")
        detail = f" | skills={skills} | available_hours={hours}"
        return f"{name}{detail}"
    return str(member)


def format_task(task: dict) -> str:
    task_id = task.get("id") or "unknown"
    title = task.get("title") or "untitled"
    owner = task.get("owner") or "未指派"
    status = task.get("status") or "todo"
    return f"{task_id} | {title} | owner={owner} | status={status}"


def ensure_list(value):
    if value is None:
        return []
    if isinstance(value, list):
        return value
    return [value]


def assign_tasks(args: dict) -> dict:
    assignments = ensure_list(args.get("assignments"))
    unassigned = ensure_list(args.get("unassigned"))
    state = load_state()
    updated = []
    warnings = []
    now = datetime.now().strftime("%Y-%m-%dT%H:%M:%S")

    for item in assignments:
        if not isinstance(item, dict):
            warnings.append("assignments 中有非物件項目，已忽略")
            continue
        task_id = none_if_missing(item.get("task_id"))
        owner = none_if_missing(item.get("owner"))
        reason = none_if_missing(item.get("reason"))
        workload_after_hours = item.get("workload_after_hours")

        if task_id is None:
            warnings.append("assignment 缺少 task_id")
            continue
        task = find_task(state["tasks"], task_id)
        if task is None:
            warnings.append(f"找不到任務 {task_id}，未更新")
            continue
        if owner is None:
            warnings.append(f"任務 {task_id} 的 owner 缺失，將保留原值")
        else:
            task["owner"] = owner
        task["updated_at"] = now
        if reason is not None:
            task["assignment_reason"] = reason
        if workload_after_hours is not None:
            task["workload_after_hours"] = workload_after_hours
        updated.append({
            "task_id": task_id,
            "owner": task.get("owner"),
            "updated_at": task["updated_at"],
            "reason": reason,
            "workload_after_hours": workload_after_hours,
        })

    for item in unassigned:
        if not isinstance(item, dict):
            warnings.append("unassigned 中有非物件項目，已忽略")
            continue
        task_id = none_if_missing(item.get("task_id"))
        reason = none_if_missing(item.get("reason"))
        if task_id is None:
            warnings.append("unassigned 缺少 task_id")
            continue
        task = find_task(state["tasks"], task_id)
        if task is None:
            warnings.append(f"找不到任務 {task_id}，未更新為 unassigned")
            continue
        task["owner"] = None
        task["updated_at"] = now
        if reason is not None:
            task["unassigned_reason"] = reason
        updated.append({
            "task_id": task_id,
            "owner": None,
            "updated_at": task["updated_at"],
            "reason": reason,
            "workload_after_hours": None,
        })

    save_state(state)

    display_lines = [
        "任務分派結果",
        "-" * 40,
    ]
    if updated:
        for row in updated:
            display_lines.append(
                f"{row['task_id']} | owner={row['owner'] or '未指派'} | updated_at={row['updated_at']}"
            )
    else:
        display_lines.append("(沒有任何任務被更新)")
    display_lines.append("-" * 40)
    display = "\n".join(display_lines)

    env = make_envelope(
        AGENT,
        "assign_tasks",
        data={
            "updated_tasks": updated,
            "members": state.get("members", []),
            "tasks": state.get("tasks", []),
        },
        display=display,
        input_summary="更新任務分派",
        warnings=warnings,
        arguments=args,
    )
    env["warnings"].extend(check_envelope(env))
    return env


def get_team_and_tasks(args: dict) -> dict:
    state = load_state()
    members = state.get("members", [])
    tasks = state.get("tasks", [])

    lines = ["團隊與任務現況", "-" * 40]
    if members:
        lines.append("Members:")
        for member in members:
            lines.append(f"  - {format_member(member)}")
    else:
        lines.append("Members: (none)")
    lines.append("")
    if tasks:
        lines.append("Tasks:")
        for task in tasks:
            lines.append(f"  - {format_task(task)}")
    else:
        lines.append("Tasks: (none)")
    lines.append("-" * 40)

    env = make_envelope(
        AGENT,
        "get_team_and_tasks",
        data={"members": members, "tasks": tasks},
        display="\n".join(lines),
        input_summary="讀取團隊與任務狀態",
        arguments=args,
    )
    env["warnings"].extend(check_envelope(env))
    return env


HANDLERS = {
    "assign_tasks": assign_tasks,
    "get_team_and_tasks": get_team_and_tasks,
}


def handle_request(req: dict):
    if "id" not in req:
        return None

    req_id = req["id"]
    method = req.get("method")
    params = req.get("params") or {}

    if method == "initialize":
        result = {
            "protocolVersion": params.get("protocolVersion", "2025-06-18"),
            "capabilities": {"tools": {}},
            "serverInfo": {"name": "assign-agent", "version": "0.1.0"},
        }
    elif method == "tools/list":
        result = {"tools": TOOLS}
    elif method == "tools/call" and params.get("name") in HANDLERS:
        envelope = HANDLERS[params["name"]](params.get("arguments") or {})
        result = to_mcp_result(envelope)
    else:
        message = f"Unknown method or tool: {method} {params.get('name') or ''}".strip()
        return {"jsonrpc": "2.0", "id": req_id, "error": {"code": -32601, "message": message}}

    return {"jsonrpc": "2.0", "id": req_id, "result": result}


def main():
    sys.stdin.reconfigure(encoding="utf-8")
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        req = {}
        try:
            req = json.loads(line)
            res = handle_request(req)
        except Exception as e:
            print(f"[server error] {e!r}", file=sys.stderr)
            res = {"jsonrpc": "2.0", "id": req.get("id"), "error": {"code": -32603, "message": str(e)}}
        if res:
            print(json.dumps(res, ensure_ascii=False), flush=True)


if __name__ == "__main__":
    main()
