"""
Progress Tracking MCP Server - System 1 (進度追蹤 Agent)

由 progress_client.py 以 subprocess 啟動，透過 stdin / stdout 溝通，每行一個 JSON-RPC 訊息。
任務資料存在 project_state.json (與其他 Agent 共用，members 欄位原樣保留)。

三個 tool：
  add_task             新增任務
  update_task_status   組員回報進度，更新任務狀態
  get_progress_report  計算整體進度與每個任務的剩餘天數

所有 tool 都回傳 common.py 定義的共通信封。
System 1 刻意不加驗證層：風險判斷交給 Client 端的 LLM，之後在 System 2 改成規則加驗證 Agent。

測試時可設定環境變數 PROGRESS_TODAY=2026-11-02 固定「今天」，讓結果可以重現。
"""
import json
import os
import re
import sys
from datetime import date
from pathlib import Path

from common import (
    TASK_STATUSES,
    check_task,
    error_envelope,
    make_envelope,
    none_if_missing,
    parse_date,
    to_mcp_result,
)
from write_guard import scan_object_for_injection

import state_store  # 改：讀寫資料改由 state_store.py 處理 (透過 database 的 API)
import reports  # 改 (reports.py)：新增會議後回報成果、批准、貢獻度三個工具

AGENT = "progress"
STATE_FILE = Path(__file__).with_name("project_state.json")
STATUS_LABEL = {"todo": "未開始", "in_progress": "進行中", "done": "已完成", "blocked": "受阻"}


# ===== 1. Tool 定義 =====
# tools/list 會原樣傳給 Client，LLM 依照這些描述決定「何時呼叫」與「參數怎麼填」
TOOLS = [
    {
        "name": "add_task",
        "description": "Add a new task to the project. Use this when the user mentions a new task "
                       'that needs to be done. If a field is not mentioned, use "nothing".',
        "inputSchema": {
            "type": "object",
            "properties": {
                "title": {"type": "string",
                          "description": "Short task name, copied exactly as the user wrote it"},
                "owner": {"type": "string",
                          "description": "Name of the person responsible, copied exactly as written"},
                "due": {"type": "string", "description": "Deadline in YYYY-MM-DD format"},
                "priority": {"type": "string", "enum": ["high", "medium", "low", "nothing"],
                             "description": "Task priority"},
                "evidence": {"type": "string",
                             "description": "The user's sentence that describes this task, copied exactly"},
            },
            "required": ["title", "owner", "due", "priority", "evidence"],
        },
    },
    {
        "name": "update_task_status",
        "description": "Update the status of an existing task. Use this when a team member reports "
                       "progress on a task (started, finished, blocked, and so on).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "task": {"type": "string",
                         "description": "The task id such as t3, or the task title as the user wrote it"},
                "status": {"type": "string", "enum": list(TASK_STATUSES),
                           "description": "todo = not started, in_progress = being worked on, "
                                          "done = finished, blocked = stuck"},
                "evidence": {"type": "string",
                             "description": "The member's report sentence, copied exactly as written"},
            },
            "required": ["task", "status", "evidence"],
        },
    },
    {
        "name": "get_progress_report",
        "description": "Get the current progress of the project: overall completion, each task's "
                       "status and days left. Use this when the user asks how the project is going, "
                       "about deadlines, delays or risks.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "owner": {"type": "string",
                          "description": 'Only show this person\'s tasks, or "nothing" for the whole team'},
            },
            "required": ["owner"],
        },
    },
]


# ===== 2. 資料存取 =====
def today() -> date:
    override = os.getenv("PROGRESS_TODAY")
    return date.fromisoformat(override) if override else date.today()


def load_state() -> dict:
    # 改 (state_store.py)：資料透過 database 的 API 讀，不再用 project_state.json；格式跟原本一樣
    return state_store.load_state()


def save_state(state: dict):
    # 改 (state_store.py)：透過 database 的 API 存
    state_store.save_state(state)


def next_task_id(tasks: list) -> str:
    nums = [
        int(str(t["id"])[1:])
        for t in tasks
        if isinstance(t, dict) and str(t.get("id", "")).startswith("t") and str(t["id"])[1:].isdigit()
    ]
    return f"t{max(nums, default=0) + 1}"


def find_tasks(tasks: list, key: str) -> list:
    """用任務編號 (t3 或 3) 或標題 (完整相符，其次互相包含) 找任務"""
    key = key.strip()
    m = re.fullmatch(r"[tT]?(\d+)", key)
    if m:
        target = f"t{int(m.group(1))}"
        return [t for t in tasks if isinstance(t, dict) and str(t.get("id", "")).lower() == target]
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


# ===== 3. 顯示用的格式化 =====
def days_text(days):
    if days is None:
        return "無期限"
    if days < 0:
        return f"逾期 {-days} 天"
    if days == 0:
        return "今天到期"
    return f"剩 {days} 天"


def task_line(t: dict) -> str:
    status = t.get("status", "todo")
    return " | ".join([
        str(t.get("id") or "unknown"), str(t.get("title") or "untitled"), t.get("owner") or "未指派",
        t.get("due") or "無期限", STATUS_LABEL.get(status, str(status)),
    ])


def candidates_text(tasks: list) -> str:
    return "\n".join(task_line(t) for t in tasks) or "(目前沒有任務)"


# ===== 4. Tool 實作 =====
def add_task(args: dict) -> dict:
    injection_hits = scan_object_for_injection(args)
    if injection_hits:
        return error_envelope(
            AGENT, "add_task", "偵測到疑似提示注入指令，已拒絕寫入：" + "；".join(injection_hits), args
        )
    title = none_if_missing(args.get("title"))
    if title is None:
        return error_envelope(AGENT, "add_task", "缺少任務名稱 (title)", args)

    try:
        state = load_state()
    except (json.JSONDecodeError, ValueError, OSError) as e:
        return error_envelope(AGENT, "add_task", f"無法讀取 project_state.json：{e}", args)
    task = {
        "id": next_task_id(state["tasks"]),
        "title": title,
        "owner": none_if_missing(args.get("owner")),
        "due": none_if_missing(args.get("due")),
        "status": "todo",
        "priority": none_if_missing(args.get("priority")),
        "meeting_id": None,
        "evidence": none_if_missing(args.get("evidence")),
        "updated_at": today().isoformat(),
    }
    state["tasks"].append(task)
    save_state(state)

    display = "\n".join([f"任務 {task['id']} 已新增", "-" * 40, task_line(task), "-" * 40])
    return make_envelope(AGENT, "add_task", data={"task": task}, display=display,
                         input_summary=f"新增任務 {task['id']} {title}",
                         warnings=check_task(task), arguments=args)


def update_task_status(args: dict) -> dict:
    injection_hits = scan_object_for_injection(args)
    if injection_hits:
        return error_envelope(
            AGENT, "update_task_status", "偵測到疑似提示注入指令，已拒絕寫入：" + "；".join(injection_hits), args
        )
    key = none_if_missing(args.get("task"))
    status = none_if_missing(args.get("status"))
    evidence = none_if_missing(args.get("evidence"))

    if key is None:
        return error_envelope(AGENT, "update_task_status", "沒有指定要更新哪一個任務", args)
    if status not in TASK_STATUSES:
        return error_envelope(AGENT, "update_task_status",
                              f"狀態 {status!r} 不合法，必須是 {' / '.join(TASK_STATUSES)}", args)

    try:
        state = load_state()
    except (json.JSONDecodeError, ValueError, OSError) as e:
        return error_envelope(AGENT, "update_task_status", f"無法讀取 project_state.json：{e}", args)
    matches = find_tasks(state["tasks"], key)
    if not matches:
        return error_envelope(AGENT, "update_task_status",
                              f"找不到任務「{key}」。目前的任務：\n{candidates_text(state['tasks'])}", args)
    if len(matches) > 1:
        return make_envelope(AGENT, "update_task_status", status="needs_clarification",
                             data={"candidates": [t.get("id") for t in matches]},
                             display=f"「{key}」符合多個任務，請指定任務編號：\n{candidates_text(matches)}",
                             input_summary=f"更新「{key}」但有多個符合", arguments=args)

    task = matches[0]
    previous = task.get("status", "todo")
    warnings = []
    if previous == "done" and status != "done":
        warnings.append(f"任務 {task.get('id')} 原本已完成，被改回 {status}")
    if previous == status:
        warnings.append(f"任務 {task.get('id')} 的狀態沒有變化 ({status})")
    if evidence is None:
        warnings.append("沒有附上回報原句，無法追溯依據")

    task["status"] = status
    if evidence is not None:
        task["evidence"] = evidence
    task["updated_at"] = today().isoformat()
    save_state(state)

    prev_label = STATUS_LABEL.get(previous, str(previous))
    display = "\n".join([
        f"任務 {task.get('id')} 已更新：{prev_label} -> {STATUS_LABEL[status]}",
        "-" * 40, task_line(task), f"回報原句: {evidence or '無'}", "-" * 40,
    ])
    return make_envelope(AGENT, "update_task_status",
                         data={"task": task, "previous_status": previous}, display=display,
                         input_summary=f"{task.get('id') or 'unknown'} {task.get('title') or 'untitled'} -> {status}",
                         warnings=warnings, arguments=args)


def get_progress_report(args: dict) -> dict:
    owner = none_if_missing(args.get("owner"))
    ref = today()
    try:
        raw_tasks = load_state()["tasks"]
    except (json.JSONDecodeError, ValueError, OSError) as e:
        return error_envelope(AGENT, "get_progress_report", f"無法讀取 project_state.json：{e}", args)
    tasks = [t for t in raw_tasks if isinstance(t, dict)]
    if owner is not None:
        tasks = [t for t in tasks if (t.get("owner") or "").lower() == owner.lower()]

    updates = []
    for t in tasks:
        due, upd = parse_date(t.get("due")), parse_date(t.get("updated_at"))
        updates.append({
            "task_id": t.get("id") or "unknown",
            "title": t.get("title") or "untitled",
            "owner": t.get("owner"),
            "due": t.get("due"),
            "status": t.get("status") or "todo",
            "days_to_due": (due - ref).days if due else None,
            "days_since_update": (ref - upd).days if upd else None,
            "evidence": t.get("evidence"),
        })

    total = len(updates)
    counts = {s: sum(1 for u in updates if u["status"] == s) for s in TASK_STATUSES}
    pct = round(100 * counts["done"] / total) if total else 0

    scope = owner or "全組"
    lines = [f"進度報告 ({ref}) 範圍: {scope}",
             f"整體完成度 {pct}% ({counts['done']}/{total})",
             "-" * 50]
    for u in updates:
        lines.append(" | ".join([
            u["task_id"], u["title"], u["owner"] or "未指派",
            STATUS_LABEL.get(u["status"], str(u["status"])), days_text(u["days_to_due"]),
            f"{u['days_since_update']} 天未更新" if u["days_since_update"] is not None else "無更新紀錄",
        ]))
    if not updates:
        lines.append("(目前沒有任務)")
    lines.append("-" * 50)

    data = {"today": ref.isoformat(), "scope": scope, "overall_progress_pct": pct,
            "counts": counts, "task_updates": updates}
    return make_envelope(AGENT, "get_progress_report", data=data, display="\n".join(lines),
                         input_summary=f"查詢進度 ({scope})",
                         warnings=[] if total else ["沒有任務可供追蹤"], arguments=args)


HANDLERS = {
    "add_task": add_task,
    "update_task_status": update_task_status,
    "get_progress_report": get_progress_report,
}
# 改 (reports.py)：加上 report_done、review_report、get_contribution，原本的工具不變
TOOLS += reports.TOOLS
HANDLERS.update(reports.HANDLERS)


# ===== 5. JSON-RPC 處理 =====
def handle_request(req: dict):
    if not isinstance(req, dict):
        return {"jsonrpc": "2.0", "id": None, "error": {"code": -32600, "message": "Invalid Request"}}
    if "id" not in req:  # notification (例如 notifications/initialized) 不回覆
        return None

    req_id = req["id"]
    method = req.get("method")
    params = req.get("params") or {}

    if method == "initialize":
        result = {
            "protocolVersion": params.get("protocolVersion", "2025-06-18"),
            "capabilities": {"tools": {}},
            "serverInfo": {"name": "progress-tracker", "version": "0.1.0"},
        }
    elif method == "tools/list":
        result = {"tools": TOOLS}
    elif method == "tools/call" and params.get("name") in HANDLERS:
        args = params.get("arguments") or {}
        state_store.begin(args, params)  # 改 (state_store.py)：拿出 chat_service 加的 _group_id、_actor，記住進度通知的 progressToken
        # 改 (account.py 的 TOOL_RULES)：先檢查這個人能不能用這個工具 (add_task 只有組長、教授)
        envelope = state_store.denied(AGENT, params["name"], args) or HANDLERS[params["name"]](args)
        result = to_mcp_result(envelope)
    else:
        message = f"Unknown method or tool: {method} {params.get('name') or ''}".strip()
        return {"jsonrpc": "2.0", "id": req_id, "error": {"code": -32601, "message": message}}

    return {"jsonrpc": "2.0", "id": req_id, "result": result}


def main():
    sys.stdin.reconfigure(encoding="utf-8")
    # stdout 只放 JSON-RPC 訊息，除錯輸出請印到 stderr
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
        except Exception as e:  # 回報錯誤而不是崩潰，避免 Client 一直等待
            print(f"[server error] {e!r}", file=sys.stderr)
            req_id = req.get("id") if isinstance(req, dict) else None
            res = {"jsonrpc": "2.0", "id": req_id, "error": {"code": -32603, "message": str(e)}}
        if res:
            # 預設 ensure_ascii=True，每行都是純 ASCII，不會因 Windows 編碼不同而亂碼
            print(json.dumps(res), flush=True)


if __name__ == "__main__":
    main()