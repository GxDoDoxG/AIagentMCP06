"""
assign_server.py  任務指派 Agent (System 1)

透過 stdin / stdout 提供 MCP JSON-RPC 服務，提供四個 tool：
  - assign_tasks         正式分派或取消指派任務（寫入 project_state.json）
  - suggest_assignments  產生分派建議與負載預覽（不寫入 project_state.json）
  - get_team_and_tasks   讀取團隊成員、技能、每週時數、目前負載與任務清單
  - upsert_member        新增或更新團隊成員的技能與每週可用時數

所有回傳都使用 common.py 定義的共通信封與 SCHEMA.md 規範。
System 1 原則：不強制攔截 LLM 的邏輯瑕疵；若有超載、動到已完成任務或成員不存在等異常，
透過 warnings 與 check_task()/check_envelope() 回報，方便記錄與查核。
"""
import copy
import json
import math
import os
import re
import sys
from datetime import date
from pathlib import Path

sys.dont_write_bytecode = True

from common import (
    check_envelope,
    check_task,
    configure_stdio,
    error_envelope,
    get_member_hours,
    make_envelope,
    none_if_missing,
    split_names,
    summarize_member_workload,
    to_mcp_result,
)
from write_guard import scan_object_for_injection

AGENT = "assign"
STATE_FILE = Path(__file__).with_name("project_state.json")

ASSIGNMENT_INPUT_SCHEMA = {
    "type": "object",
    "properties": {
        "assignments": {
            "type": "array",
            "description": "Tasks to assign to team members (pass [] if none).",
            "items": {
                "type": "object",
                "properties": {
                    "task_id": {
                        "type": "string",
                        "description": "Task id such as t1 from project_state.json",
                    },
                    "owner": {
                        "type": "string",
                        "description": "Member name to whom this task is assigned",
                    },
                    "reason": {
                        "type": "string",
                        "description": "Why this assignment is appropriate",
                    },
                    "workload_after_hours": {
                        "type": "number",
                        "description": (
                            "Estimated total weekly workload for this member after assigning this task, "
                            "in hours (omit if unknown)"
                        ),
                    },
                },
                "required": ["task_id", "owner", "reason"],
            },
        },
        "unassigned": {
            "type": "array",
            "description": "Tasks to leave unassigned or remove from a member (pass [] if none).",
            "items": {
                "type": "object",
                "properties": {
                    "task_id": {
                        "type": "string",
                        "description": "Task id to unassign",
                    },
                    "reason": {
                        "type": "string",
                        "description": "Why it is left unassigned",
                    },
                },
                "required": ["task_id", "reason"],
            },
        },
    },
    "required": ["assignments", "unassigned"],
}

TOOLS = [
    {
        "name": "assign_tasks",
        "description": (
            "Assign, reassign, or unassign tasks across the project team and save changes to project_state.json. "
            "Use this when the user explicitly asks to execute or apply task assignments."
        ),
        "inputSchema": ASSIGNMENT_INPUT_SCHEMA,
    },
    {
        "name": "suggest_assignments",
        "description": (
            "Recommend how to assign or unassign tasks WITHOUT modifying project_state.json. "
            "Use this when the user only asks for suggestions, advice, or who is best suited for a task."
        ),
        "inputSchema": ASSIGNMENT_INPUT_SCHEMA,
    },
    {
        "name": "get_team_and_tasks",
        "description": "Read the current project state and return members (with skills, weekly hours, active workload) and tasks.",
        "inputSchema": {
            "type": "object",
            "properties": {},
        },
    },
    {
        "name": "upsert_member",
        "description": (
            "Add a new team member or update an existing member's skills and/or available_hours_per_week "
            "in project_state.json."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "name": {
                    "type": "string",
                    "description": "Member name, copied exactly as the user wrote it",
                },
                "skills": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Member skills list; omit when updating only available hours",
                },
                "available_hours_per_week": {
                    "type": "number",
                    "description": "Member's available hours per week; omit when updating only skills",
                },
            },
            "required": ["name"],
        },
    },
]


def today() -> date:
    override = os.getenv("PROGRESS_TODAY")
    return date.fromisoformat(override) if override else date.today()


def load_state() -> dict:
    state = {}
    if STATE_FILE.exists():
        text = STATE_FILE.read_text(encoding="utf-8-sig").strip()
        if text:
            state = json.loads(text)
            if not isinstance(state, dict):
                raise ValueError("project_state.json 根節點必須是 JSON 物件")
    state.setdefault("members", [])
    state.setdefault("tasks", [])
    return state


def save_state(state: dict):
    STATE_FILE.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")


def find_tasks(tasks: list, task_key: str) -> list:
    """用任務編號 (t1 / T1 / 1) 或標題 (完全相符，其次包含比對) 尋找任務。"""
    key = str(task_key or "").strip()
    if not key:
        return []
    m = re.fullmatch(r"[tT]?(\d+)", key)
    if m:
        target_id = f"t{int(m.group(1))}"
        return [t for t in tasks if isinstance(t, dict) and str(t.get("id", "")).lower() == target_id]
    low = key.lower()
    exact = [t for t in tasks if isinstance(t, dict) and str(t.get("title", "")).lower() == low]
    if exact:
        return exact
    return [
        t
        for t in tasks
        if isinstance(t, dict)
        and (low in str(t.get("title", "")).lower() or str(t.get("title", "")).lower() in low)
    ]


def parse_workload_hours(value, field_name: str = "workload_after_hours"):
    """解析工時數值為有限數字或 None，不合法時回傳警告訊息。"""
    if value is None:
        return None, None
    if isinstance(value, bool):
        return None, f"{field_name} 不可為布林值: {value!r}"
    if isinstance(value, (int, float)):
        if not math.isfinite(value):
            return None, f"{field_name} 不是有限數值: {value!r}"
        return value, None
    text = none_if_missing(value)
    if text is None:
        return None, None
    try:
        num = float(text)
    except ValueError:
        return None, f"{field_name} 不是有效數字，已忽略: {value!r}"
    if not math.isfinite(num):
        return None, f"{field_name} 不是有限數值: {value!r}"
    return int(num) if num.is_integer() else num, None


def get_member_map(members: list) -> dict[str, dict]:
    """回傳 {成員名稱: member dict}，方便查詢是否存在與每週可用時數。"""
    mapping: dict[str, dict] = {}
    for member in members:
        if isinstance(member, str) and member.strip():
            mapping[member.strip()] = {"name": member.strip(), "skills": [], "available_hours_per_week": None}
        elif isinstance(member, dict):
            name = none_if_missing(member.get("name") or member.get("member"))
            if name:
                mapping[name] = member
    return mapping


def format_member(member, workload: dict[str, dict] | None = None) -> str:
    workload = workload or {}
    if isinstance(member, str):
        wl = workload.get(member) or {"active_count": 0, "active_task_ids": []}
        ids = f" ({', '.join(wl['active_task_ids'])})" if wl["active_task_ids"] else ""
        return f"{member} | active_tasks={wl['active_count']}{ids}"
    if isinstance(member, dict):
        name = member.get("name") or member.get("member") or "unknown"
        skills = member.get("skills") or member.get("skill") or []
        hours = get_member_hours(member)
        wl = workload.get(name) or {"active_count": 0, "active_task_ids": [], "has_hours": False}
        ids = f" ({', '.join(wl['active_task_ids'])})" if wl["active_task_ids"] else ""
        est = f" | active_est={wl['estimated_hours']:g}h" if wl.get("has_hours") else ""
        return f"{name} | skills={skills} | available_hours_per_week={hours} | active_tasks={wl['active_count']}{ids}{est}"
    return str(member)


def format_task(task: dict) -> str:
    task_id = task.get("id") or "unknown"
    title = task.get("title") or "untitled"
    owner = task.get("owner") or "未指派"
    status = task.get("status") or "todo"
    due = task.get("due") or "無期限"
    return f"{task_id} | {title} | owner={owner} | status={status} | due={due}"


def format_workload_overview(members: list, tasks: list) -> list[str]:
    if not members:
        return []
    workload = summarize_member_workload(tasks)
    lines = ["團隊負載總覽："]
    for member in members:
        if isinstance(member, dict):
            name = member.get("name") or member.get("member") or "unknown"
            hours = get_member_hours(member)
        else:
            name = str(member)
            hours = None
        wl = workload.get(name) or {"active_count": 0, "active_task_ids": [], "done_count": 0}
        ids = f" ({', '.join(wl['active_task_ids'])})" if wl["active_task_ids"] else ""
        hours_part = f"每週可用 {hours:g}h" if isinstance(hours, (int, float)) else "每週可用未設"
        lines.append(f"  - {name}: 進行中/待辦 {wl['active_count']} 項{ids} | {hours_part}")
    return lines


def ensure_list(value) -> list:
    if value is None:
        return []
    if isinstance(value, list):
        return value
    return [value]


def _process_assignments(args: dict, tool_name: str, apply_changes: bool) -> dict:
    if "_raw_arguments" in args:
        return error_envelope(AGENT, tool_name, "LLM 傳入的參數不是合法 JSON", args)
    injection_hits = scan_object_for_injection(args)
    if injection_hits:
        return error_envelope(
            AGENT,
            tool_name,
            "偵測到疑似提示注入指令，已拒絕操作：" + "；".join(injection_hits),
            args,
        )

    try:
        raw_state = load_state()
    except (json.JSONDecodeError, ValueError, OSError) as e:
        return error_envelope(AGENT, tool_name, f"無法讀取 project_state.json：{e}", args)

    state = raw_state if apply_changes else copy.deepcopy(raw_state)
    assignments = ensure_list(args.get("assignments"))
    unassigned = ensure_list(args.get("unassigned"))
    member_map = get_member_map(state["members"])
    now_date = today().isoformat()

    applied_assignments = []
    applied_unassigned = []
    display_rows = []
    assigned_ids = set()
    warnings = []
    changed = False

    if not STATE_FILE.exists():
        warnings.append("project_state.json 尚未建立，可先複製 project_state.sample.json 為 project_state.json")

    for item in assignments:
        if not isinstance(item, dict):
            warnings.append("assignments 中有非物件項目，已忽略")
            continue
        raw_task_id = none_if_missing(item.get("task_id"))
        owner = none_if_missing(item.get("owner"))
        reason = none_if_missing(item.get("reason"))
        hours, hours_warn = parse_workload_hours(item.get("workload_after_hours"))
        if hours_warn:
            warnings.append(hours_warn)

        if raw_task_id is None:
            warnings.append("assignment 缺少 task_id，已忽略")
            continue
        matches = find_tasks(state["tasks"], raw_task_id)
        if not matches:
            warnings.append(f"找不到任務 {raw_task_id}，未更新")
            continue
        if len(matches) > 1:
            ids = ", ".join(str(t.get("id")) for t in matches)
            warnings.append(f"「{raw_task_id}」符合多個任務 ({ids})，請改用任務編號，未更新")
            continue
        if owner is None:
            warnings.append(f"任務 {matches[0].get('id')} 缺少 owner，未更新")
            continue

        task = matches[0]
        task_id = str(task.get("id") or raw_task_id)
        title = str(task.get("title") or "untitled")
        prev_owner = task.get("owner")

        if member_map and owner not in member_map:
            warnings.append(f"成員 {owner} 不在 project_state.json 的 members 清單中")
        if task.get("status") == "done":
            warnings.append(f"任務 {task_id} ({title}) 狀態已為 done，仍被重新指派給 {owner}")
        if hours is not None:
            if hours < 0:
                warnings.append(f"任務 {task_id} 的 workload_after_hours 為負數 ({hours:g}h)")
            elif owner in member_map:
                member_hours = get_member_hours(member_map[owner])
                if isinstance(member_hours, (int, float)) and not isinstance(member_hours, bool) and hours > member_hours:
                    warnings.append(
                        f"成員 {owner} 指派後預估工時 {hours:g}h 超過每週可用時數 {member_hours:g}h"
                    )

        task["owner"] = owner
        task["updated_at"] = now_date
        task.pop("unassigned_reason", None)
        if reason is not None:
            task["assignment_reason"] = reason
        if hours is not None:
            task["workload_after_hours"] = hours
        else:
            task.pop("workload_after_hours", None)

        warnings.extend(check_task(task))
        applied_assignments.append(
            {
                "task_id": task_id,
                "owner": owner,
                "reason": reason,
                "workload_after_hours": hours,
            }
        )
        hours_text = f" | workload={hours:g}h" if hours is not None else ""
        reason_text = f" | reason={reason}" if reason else ""
        display_rows.append(
            f"{task_id} ({title}) | owner: {prev_owner or '未指派'} -> {owner}{hours_text}{reason_text}"
        )
        assigned_ids.add(task_id)
        changed = True

    for item in unassigned:
        if not isinstance(item, dict):
            warnings.append("unassigned 中有非物件項目，已忽略")
            continue
        raw_task_id = none_if_missing(item.get("task_id"))
        reason = none_if_missing(item.get("reason"))
        if raw_task_id is None:
            warnings.append("unassigned 缺少 task_id，已忽略")
            continue
        matches = find_tasks(state["tasks"], raw_task_id)
        if not matches:
            warnings.append(f"找不到任務 {raw_task_id}，未更新為 unassigned")
            continue
        if len(matches) > 1:
            ids = ", ".join(str(t.get("id")) for t in matches)
            warnings.append(f"「{raw_task_id}」符合多個任務 ({ids})，請改用任務編號，未更新")
            continue

        task = matches[0]
        task_id = str(task.get("id") or raw_task_id)
        title = str(task.get("title") or "untitled")
        prev_owner = task.get("owner")

        if task_id in assigned_ids:
            warnings.append(f"任務 {task_id} 同時出現在 assignments 與 unassigned，已以 unassigned 覆寫")
        if task.get("status") == "done":
            warnings.append(f"任務 {task_id} ({title}) 狀態已為 done，仍被取消指派")

        task["owner"] = None
        task["updated_at"] = now_date
        task.pop("assignment_reason", None)
        task.pop("workload_after_hours", None)
        if reason is not None:
            task["unassigned_reason"] = reason

        warnings.extend(check_task(task))
        applied_unassigned.append(
            {
                "task_id": task_id,
                "reason": reason,
            }
        )
        reason_text = f" | reason={reason}" if reason else ""
        display_rows.append(f"{task_id} ({title}) | owner: {prev_owner or '未指派'} -> 未指派{reason_text}")
        changed = True

    if apply_changes and changed:
        save_state(state)

    header = "任務分派結果" if apply_changes else "任務分派建議（僅預覽，未寫入檔案）"
    display_lines = [header, "-" * 50]
    if display_rows:
        display_lines.extend(display_rows)
    else:
        display_lines.append("(沒有任何任務被指派或取消)")
    overview = format_workload_overview(state["members"], state["tasks"])
    if overview:
        display_lines.append("")
        display_lines.extend(overview)
    if not apply_changes and display_rows:
        display_lines.append("")
        display_lines.append("（此為分派建議，尚未修改 project_state.json；若同意請再指示正式分派。）")
    display_lines.append("-" * 50)

    data = {
        "assignments": applied_assignments,
        "unassigned": applied_unassigned,
    }
    if not apply_changes:
        data["mode"] = "suggestion"

    summary_prefix = "更新任務分派" if apply_changes else "任務分派建議"
    env = make_envelope(
        AGENT,
        tool_name,
        data=data,
        display="\n".join(display_lines),
        input_summary=f"{summary_prefix} (指派 {len(applied_assignments)} 項、取消 {len(applied_unassigned)} 項)",
        warnings=warnings,
        arguments=args,
    )
    env["warnings"].extend(check_envelope(env))
    return env


def assign_tasks(args: dict) -> dict:
    return _process_assignments(args, tool_name="assign_tasks", apply_changes=True)


def suggest_assignments(args: dict) -> dict:
    return _process_assignments(args, tool_name="suggest_assignments", apply_changes=False)


def upsert_member(args: dict) -> dict:
    if "_raw_arguments" in args:
        return error_envelope(AGENT, "upsert_member", "LLM 傳入的參數不是合法 JSON", args)
    injection_hits = scan_object_for_injection(args)
    if injection_hits:
        return error_envelope(
            AGENT,
            "upsert_member",
            "偵測到疑似提示注入指令，已拒絕寫入：" + "；".join(injection_hits),
            args,
        )

    name = none_if_missing(args.get("name"))
    if name is None:
        return error_envelope(AGENT, "upsert_member", "缺少成員姓名 (name)", args)

    try:
        state = load_state()
    except (json.JSONDecodeError, ValueError, OSError) as e:
        return error_envelope(AGENT, "upsert_member", f"無法讀取 project_state.json：{e}", args)

    warnings = []
    raw_skills = args.get("skills")
    parsed_skills = split_names(raw_skills) if raw_skills is not None else None

    raw_hours = args.get("available_hours_per_week")
    if raw_hours is None and "available_hours" in args:
        raw_hours = args.get("available_hours")
    hours, hours_warn = parse_workload_hours(raw_hours, field_name="available_hours_per_week")
    if hours_warn:
        warnings.append(hours_warn)
    if hours is not None and hours < 0:
        warnings.append(f"成員 {name} 的每週可用時數為負數 ({hours:g}h)")

    members = state["members"]
    existing_idx = None
    for idx, member in enumerate(members):
        m_name = member.strip() if isinstance(member, str) else (
            none_if_missing(member.get("name") or member.get("member")) if isinstance(member, dict) else None
        )
        if m_name and m_name.lower() == name.lower():
            existing_idx = idx
            break

    created = existing_idx is None
    if created:
        member_obj = {
            "name": name,
            "skills": parsed_skills or [],
            "available_hours_per_week": hours,
        }
        if not member_obj["skills"]:
            warnings.append(f"新增成員 {name} 未提供技能 (skills)")
        if member_obj["available_hours_per_week"] is None:
            warnings.append(f"新增成員 {name} 未提供每週可用時數 (available_hours_per_week)")
        members.append(member_obj)
    else:
        existing = members[existing_idx]
        if isinstance(existing, dict):
            member_obj = existing
            member_obj["name"] = name
        else:
            member_obj = {"name": name, "skills": [], "available_hours_per_week": None}
            members[existing_idx] = member_obj
        if parsed_skills:
            member_obj["skills"] = parsed_skills
        else:
            member_obj.setdefault("skills", [])
        if hours is not None:
            member_obj["available_hours_per_week"] = hours
            member_obj.pop("available_hours", None)
            member_obj.pop("hours", None)
        else:
            existing_hours = get_member_hours(member_obj)
            member_obj["available_hours_per_week"] = existing_hours

    save_state(state)

    action = "已新增成員" if created else "已更新成員"
    workload = summarize_member_workload(state["tasks"])
    display = "\n".join(
        [
            f"{action}：{member_obj['name']}",
            "-" * 50,
            f"  - {format_member(member_obj, workload)}",
            "-" * 50,
        ]
    )
    env = make_envelope(
        AGENT,
        "upsert_member",
        data={"member": member_obj, "created": created},
        display=display,
        input_summary=f"{action} {member_obj['name']}",
        warnings=warnings,
        arguments=args,
    )
    env["warnings"].extend(check_envelope(env))
    return env


def get_team_and_tasks(args: dict) -> dict:
    try:
        state = load_state()
    except (json.JSONDecodeError, ValueError, OSError) as e:
        return error_envelope(AGENT, "get_team_and_tasks", f"無法讀取 project_state.json：{e}", args)

    members = state.get("members", [])
    tasks = state.get("tasks", [])
    workload = summarize_member_workload(tasks)
    unassigned_ids = [
        str(t.get("id") or "unknown")
        for t in tasks
        if isinstance(t, dict) and not none_if_missing(t.get("owner")) and t.get("status") != "done"
    ]
    warnings = []
    if not STATE_FILE.exists():
        warnings.append("project_state.json 尚未建立，可先複製 project_state.sample.json 為 project_state.json")

    lines = ["團隊與任務現況", "-" * 50]
    if members:
        lines.append("Members:")
        for member in members:
            lines.append(f"  - {format_member(member, workload)}")
    else:
        lines.append("Members: (none)")
    lines.append("")
    if tasks:
        lines.append(f"Tasks (共 {len(tasks)} 項，未指派 {len(unassigned_ids)} 項):")
        for task in tasks:
            if isinstance(task, dict):
                lines.append(f"  - {format_task(task)}")
            else:
                lines.append(f"  - {task}")
    else:
        lines.append("Tasks: (none)")
    lines.append("-" * 50)

    env = make_envelope(
        AGENT,
        "get_team_and_tasks",
        data={
            "members": members,
            "tasks": tasks,
            "workload_summary": workload,
            "unassigned_task_ids": unassigned_ids,
        },
        display="\n".join(lines),
        input_summary="讀取團隊與任務狀態",
        warnings=warnings,
        arguments=args,
    )
    env["warnings"].extend(check_envelope(env))
    return env


HANDLERS = {
    "assign_tasks": assign_tasks,
    "suggest_assignments": suggest_assignments,
    "get_team_and_tasks": get_team_and_tasks,
    "upsert_member": upsert_member,
}


def handle_request(req: dict):
    if not isinstance(req, dict):
        return {"jsonrpc": "2.0", "id": None, "error": {"code": -32600, "message": "Invalid Request"}}
    if "id" not in req:
        return None

    req_id = req["id"]
    method = req.get("method")
    params = req.get("params") or {}

    if method == "initialize":
        result = {
            "protocolVersion": params.get("protocolVersion", "2025-06-18"),
            "capabilities": {"tools": {}},
            "serverInfo": {"name": "assign-agent", "version": "0.2.0"},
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
    configure_stdio()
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
        except Exception as e:
            print(f"[server error] {e!r}", file=sys.stderr)
            req_id = req.get("id") if isinstance(req, dict) else None
            res = {"jsonrpc": "2.0", "id": req_id, "error": {"code": -32603, "message": str(e)}}
        if res:
            print(json.dumps(res, ensure_ascii=False), flush=True)


if __name__ == "__main__":
    main()
