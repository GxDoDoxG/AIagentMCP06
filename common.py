"""
common.py  共通輸出格式 v1.0

四個 Agent 的 MCP Server 都用這支檔案產生回傳內容，Client 都用它解析回傳內容。

放置方式：與 mcp_server.py、mcp_client.py 放在同一個資料夾即可 (import common)。

流程：
  Server: make_envelope(...) -> to_mcp_result(...)        回傳給 Client
  Client: parse_envelope(result) -> print(env["display"])  給人看
          log_run(env, user_input, model)                  AGENT_RUNS_LOG=1 時寫入 agent_runs.jsonl
"""
import json
import os
import re
import sys
import uuid
from datetime import date, datetime
from pathlib import Path

SCHEMA_VERSION = "1.0"

AGENTS = ("meeting", "assign", "progress", "conflict")
STATUSES = ("ok", "error", "needs_clarification")
TASK_STATUSES = ("todo", "in_progress", "done", "blocked")
PRIORITIES = ("high", "medium", "low")
RISK_LEVELS = ("high", "medium", "low")

# 會議記錄 server 目前用 "nothing" 表示沒提到；進入共通格式後統一轉成 null (None)
MISSING_WORDS = {"", "none", "null", "n/a", "nothing", "not mentioned"}

REQUIRED_KEYS = (
    "agent", "tool", "schema_version", "run_id", "status",
    "input_summary", "display", "data", "warnings", "meta",
)

LOG_FILE = Path(__file__).with_name("agent_runs.jsonl")


# ===== 0. 環境與共用輔助 =====
def configure_stdio():
    """在 Windows 等非 UTF-8 預設環境下，統一將標準輸入輸出設為 UTF-8。"""
    for stream in (sys.stdin, sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")


def load_project_env(base_dir: Path | None = None) -> Path | None:
    """
    依序從專案目錄 -> 上層目錄（例如開發者共用的上層 .env）-> 預設搜尋路徑載入 .env。
    不會覆蓋已存在的系統環境變數，方便測試時透過外部環境變數覆寫 PROGRESS_TODAY 或 AGENT_RUNS_LOG。
    """
    from dotenv import load_dotenv

    start = Path(base_dir).resolve() if base_dir is not None else Path(__file__).resolve().parent
    for directory in (start, *start.parents):
        env_path = directory / ".env"
        try:
            if env_path.is_file():
                load_dotenv(env_path, override=False)
                return env_path
        except OSError:
            continue
    try:
        load_dotenv(override=False)
    except OSError:
        pass
    return None


def get_cloudflare_credentials(base_dir: Path | None = None) -> tuple[str, str]:
    """載入 .env 並驗證 Cloudflare Workers AI 所需的憑證。"""
    load_project_env(base_dir)
    account_id = (os.getenv("CLOUDFLARE_ACCOUNT_ID") or "").strip()
    api_token = (os.getenv("CLOUDFLARE_API_TOKEN") or "").strip()
    if not account_id or not api_token:
        raise ValueError(
            "找不到 CLOUDFLARE_ACCOUNT_ID 或 CLOUDFLARE_API_TOKEN，請複製 .env.example 為 .env 並填入設定。"
        )
    if not account_id.isascii() or not api_token.isascii():
        raise ValueError(
            "CLOUDFLARE_ACCOUNT_ID 與 CLOUDFLARE_API_TOKEN 必須只包含 ASCII 字元，請檢查是否誤貼全形字元或引號。"
        )
    return account_id, api_token


def parse_bool(value, default: bool = False) -> bool:
    """安全解析布林值，避免 bool('false') 誤判為 True。"""
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        v = value.strip().lower()
        if v in {"true", "1", "yes", "on"}:
            return True
        if v in {"false", "0", "no", "off", ""}:
            return False
        return default
    if isinstance(value, (int, float)):
        return bool(value)
    return default


def parse_date(value) -> date | None:
    """將 YYYY-MM-DD（或 ISO datetime 前綴）轉成 date；無法解析回傳 None。"""
    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return None
    try:
        return date.fromisoformat(text)
    except ValueError:
        try:
            return datetime.fromisoformat(text).date()
        except ValueError:
            return None


def parse_tool_arguments(raw) -> dict:
    """安全解析 LLM 回傳的 tool arguments（支援 dict、JSON 字串、空值或損毀 JSON）。"""
    if isinstance(raw, dict):
        return raw
    if raw is None:
        return {}
    if isinstance(raw, str):
        text = raw.strip()
        if not text:
            return {}
        try:
            parsed = json.loads(text)
            return parsed if isinstance(parsed, dict) else {"_raw_arguments": raw}
        except json.JSONDecodeError:
            return {"_raw_arguments": raw}
    return {"_raw_arguments": raw}


def get_member_hours(member: dict):
    """依團隊 Schema 優先讀取 available_hours_per_week，並相容舊欄位名。"""
    for key in ("available_hours_per_week", "available_hours", "hours"):
        if member.get(key) is not None:
            return member.get(key)
    return None


def summarize_member_workload(tasks: list) -> dict[str, dict]:
    """彙總每位成員目前未完成任務數、任務編號與已完成數，供展示與 LLM 判斷負載。"""
    summary: dict[str, dict] = {}
    for task in tasks:
        if not isinstance(task, dict):
            continue
        owner = none_if_missing(task.get("owner"))
        if owner is None:
            continue
        entry = summary.setdefault(
            owner,
            {"active_count": 0, "active_task_ids": [], "done_count": 0, "estimated_hours": 0.0, "has_hours": False},
        )
        status = task.get("status") or "todo"
        tid = str(task.get("id") or "unknown")
        if status == "done":
            entry["done_count"] += 1
        else:
            entry["active_count"] += 1
            entry["active_task_ids"].append(tid)
            est = task.get("estimated_hours")
            if isinstance(est, (int, float)) and not isinstance(est, bool):
                entry["estimated_hours"] += float(est)
                entry["has_hours"] = True
    return summary


def _database_state():
    """改 (state_store.py)：團隊資料透過 database 的 API 拿 (預設那組)，不讀 project_state.json；沒有 state_store.py 才回傳 None"""
    try:
        import state_store
    except ImportError:
        return None
    return state_store.state_of_group(state_store.current_group())


def load_project_context(state_path: Path) -> str:
    """讀取 project_state.json 並轉成供 LLM 參考的團隊與任務摘要（含目前任務負載）。"""
    try:  # 改：用 database 的 API，不直接讀檔
        state = _database_state()
    except ValueError as e:  # 例如還沒有小組，或有好幾個小組、不知道是哪一組
        return f"無法讀取團隊資料：{e}"
    if state is not None:
        return format_project_context(state)
    if not state_path.exists():
        return (
            "project_state.json 尚未建立。請先複製 project_state.sample.json 為 project_state.json，"
            "或先建立 members 與 tasks 資料。"
        )
    try:
        text = state_path.read_text(encoding="utf-8-sig").strip()
        state = json.loads(text) if text else {}
        if not isinstance(state, dict):
            return "project_state.json 根節點必須為 JSON 物件。"
    except Exception:
        return "project_state.json 讀取失敗，請確認 JSON 格式正確。"
    return format_project_context(state)


def format_project_context(state: dict) -> str:
    """改：從 load_project_context 拆出來的排版部分，database 和 project_state.json 共用"""
    members = state.get("members") or []
    tasks = state.get("tasks") or []
    workload = summarize_member_workload(tasks)

    lines = [
        "<project_state_data>",
        "Members:",
    ]
    if members:
        for member in members:
            if isinstance(member, dict):
                name = member.get("name") or member.get("member") or "unknown"
                skills = member.get("skills") or member.get("skill") or []
                hours = get_member_hours(member)
                wl = workload.get(name) or {"active_count": 0, "active_task_ids": [], "has_hours": False}
                active_ids = f" ({', '.join(wl['active_task_ids'])})" if wl["active_task_ids"] else ""
                est_text = f", active_estimated_hours={wl['estimated_hours']:g}h" if wl.get("has_hours") else ""
                lines.append(
                    f"- {name}: skills={skills}, available_hours_per_week={hours}, "
                    f"active_tasks={wl['active_count']}{active_ids}{est_text}"
                )
            else:
                lines.append(f"- {member}")
    else:
        lines.append("- no members")

    lines.append("Tasks:")
    if tasks:
        for task in tasks:
            if isinstance(task, dict):
                tid = task.get("id") or "unknown"
                title = task.get("title") or "untitled"
                owner = task.get("owner") or "unassigned"
                status = task.get("status") or "todo"
                due = task.get("due") or "none"
                priority = task.get("priority") or "none"
                est = task.get("estimated_hours")
                est_part = f" | est={est}h" if isinstance(est, (int, float)) and not isinstance(est, bool) else ""
                lines.append(
                    f"- {tid}: {title} | owner={owner} | status={status} | due={due} | priority={priority}{est_part}"
                )
            else:
                lines.append(f"- {task}")
    else:
        lines.append("- no tasks")
    lines.append("</project_state_data>")
    return "\n".join(lines)


# ===== 1. 缺值與名單的正規化 =====
def none_if_missing(value):
    """'nothing'、'none'、空字串等都轉成 None，其餘轉成去空白的字串"""
    if value is None:
        return None
    text = str(value).strip()
    return None if text.lower() in MISSING_WORDS else text


def split_names(value) -> list:
    """'Chen, Lin, I' -> ['Chen', 'Lin', 'I']；沒有人 -> []"""
    if isinstance(value, list):
        return [str(v).strip() for v in value if none_if_missing(v)]
    text = none_if_missing(value)
    if text is None:
        return []
    return [p.strip() for p in re.split(r"[,，、;；]", text) if p.strip()]


def normalize_meeting(record: dict) -> dict:
    """把 meetings.json 的一筆紀錄轉成共通格式的 meeting 物件"""
    return {
        "id": record.get("id"),
        "outline": none_if_missing(record.get("outline")),
        "start_time": none_if_missing(record.get("start_time")),
        "end_time": none_if_missing(record.get("end_time")),
        "location": none_if_missing(record.get("location")),
        "members": split_names(record.get("members")),
    }


# ===== 2. Server 端：產生信封並包成 MCP 回傳格式 =====
def make_envelope(agent, tool, data=None, display="", status="ok",
                  input_summary="", warnings=None, arguments=None) -> dict:
    """
    agent          "meeting" | "assign" | "progress" | "conflict"
    tool           被呼叫的 MCP tool 名稱，例如 "save_meeting"
    data           各 Agent 自己的結構化結果 (dict)
    display        給人看的文字 (例如表格)，Client 直接印出
    status         "ok" | "error" | "needs_clarification"
    input_summary  這次輸入的一句話描述
    warnings       需要提醒的事項 (list of str)
    arguments      LLM 傳進 tool 的原始參數，查幻覺時拿來對照使用者原話
    """
    return {
        "agent": agent,
        "tool": tool,
        "schema_version": SCHEMA_VERSION,
        "run_id": f"{datetime.now():%Y%m%dT%H%M%S}-{uuid.uuid4().hex[:6]}",
        "status": status,
        "input_summary": input_summary,
        "display": display,
        "data": data or {},
        "warnings": list(warnings or []),
        "meta": {"arguments": arguments or {}},
    }


def error_envelope(agent, tool, message, arguments=None) -> dict:
    return make_envelope(agent, tool, display=message, status="error",
                         input_summary="", warnings=[message], arguments=arguments)


def to_mcp_result(envelope: dict) -> dict:
    """tools/call 的 result：信封 JSON 字串放在 content[0].text"""
    return {
        "content": [{"type": "text", "text": json.dumps(envelope, ensure_ascii=False)}],
        "isError": envelope["status"] == "error",
    }


# ===== 3. Client 端：解析與記錄 =====
def parse_envelope(result: dict) -> dict:
    """
    解析 tools/call 的 result。
    若對方 server 還沒改成信封格式 (回傳純文字)，會包成一個 status=ok 的信封並加上警告，
    整合期間舊版 server 也能先接上。
    """
    content = result.get("content") if isinstance(result, dict) else None
    if (
        not isinstance(content, list)
        or not content
        or not isinstance(content[0], dict)
        or "text" not in content[0]
    ):
        return make_envelope(
            "unknown",
            "unknown",
            display=str(result),
            status="error",
            warnings=["server 回傳格式異常，缺少 content[0].text"],
        )
    text = content[0]["text"]
    try:
        env = json.loads(text)
        if isinstance(env, dict) and "schema_version" in env:
            return env
    except (json.JSONDecodeError, TypeError):
        pass
    env = make_envelope("unknown", "unknown", display=str(text),
                        warnings=["server 未回傳共通信封，已自動包裝"])
    return env


def log_run(envelope: dict, user_input: str = "", model: str = ""):
    """只有 AGENT_RUNS_LOG=1 時才追加執行紀錄。"""
    if os.getenv("AGENT_RUNS_LOG", "").strip().lower() not in {"1", "true", "yes"}:
        return

    row = {
        "logged_at": datetime.now().isoformat(timespec="seconds"),
        "user_input": user_input,
        "model": model,
        "envelope": envelope,
    }
    with LOG_FILE.open("a", encoding="utf-8") as f:
        f.write(json.dumps(row, ensure_ascii=False) + "\n")


# ===== 4. 格式檢查 (只回報問題，不修正) =====
def check_envelope(env) -> list:
    """回傳問題清單；空清單代表信封格式正確。內容對錯不在這裡判斷。"""
    if not isinstance(env, dict):
        return ["信封不是 dict"]
    problems = [f"缺少欄位 {k}" for k in REQUIRED_KEYS if k not in env]
    if env.get("agent") not in AGENTS:
        problems.append(f"agent 不在 {AGENTS} 內: {env.get('agent')!r}")
    if env.get("status") not in STATUSES:
        problems.append(f"status 不在 {STATUSES} 內: {env.get('status')!r}")
    return problems


def check_task(task: dict) -> list:
    """檢查 task 物件的欄位值是否符合約定；只回報，不修正，發現的問題可以直接記進 Log"""
    problems = []
    if task.get("status") not in TASK_STATUSES:
        problems.append(f"status 不合法: {task.get('status')!r}")
    if task.get("priority") is not None and task.get("priority") not in PRIORITIES:
        problems.append(f"priority 不合法: {task.get('priority')!r}")
    due = task.get("due")
    if due is not None:
        due_str = str(due)
        if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", due_str):
            problems.append(f"due 格式應為 YYYY-MM-DD: {due!r}")
        else:
            try:
                date.fromisoformat(due_str)
            except ValueError:
                problems.append(f"due 不是合法日期: {due!r}")
    updated_at = task.get("updated_at")
    if updated_at is not None:
        upd_str = str(updated_at)
        if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", upd_str):
            problems.append(f"updated_at 格式應為 YYYY-MM-DD: {updated_at!r}")
        else:
            try:
                date.fromisoformat(upd_str)
            except ValueError:
                problems.append(f"updated_at 不是合法日期: {updated_at!r}")
    return problems


if __name__ == "__main__":
    # 自我測試：python common.py
    sample = {"id": 3, "outline": "吃拉麵", "start_time": "2026-10-26 00:00",
              "end_time": "nothing", "location": "nothing", "members": "謝文彥, 阿豪"}
    env = make_envelope("meeting", "save_meeting",
                        data={"meeting": normalize_meeting(sample)},
                        display="Meeting #3 saved", input_summary="會議 #3",
                        arguments=sample)
    result = to_mcp_result(env)
    back = parse_envelope(result)
    print(json.dumps(back, ensure_ascii=False, indent=2))
    print("格式問題:", check_envelope(back))