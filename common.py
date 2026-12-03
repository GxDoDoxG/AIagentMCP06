"""
common.py  共通輸出格式 v1.0

四個 Agent 的 MCP Server 都用這支檔案產生回傳內容，Client 都用它解析回傳內容。

放置方式：與 mcp_server.py、mcp_client.py 放在同一個資料夾即可 (import common)。

流程：
  Server: make_envelope(...) -> to_mcp_result(...)        回傳給 Client
  Client: parse_envelope(result) -> print(env["display"])  給人看
          log_run(env, user_input, model)                  AGENT_RUNS_LOG=1 時寫入 agent_runs.jsonl
                                                           (寫入前由 privacy.py 移除原話、遮蔽姓名與金鑰)
"""
import os
import json
import re
import uuid
from datetime import datetime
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
    text = result["content"][0]["text"]
    try:
        env = json.loads(text)
        if isinstance(env, dict) and "schema_version" in env:
            return env
    except json.JSONDecodeError:
        pass
    env = make_envelope("unknown", "unknown", display=text,
                        warnings=["server 未回傳共通信封，已自動包裝"])
    return env


def log_run(envelope: dict, user_input: str = "", model: str = ""):
    """
    只有 AGENT_RUNS_LOG=1 時才追加執行紀錄。
    寫入前一律經過 privacy.sanitize_run()：不保存使用者原話，只留字數；
    組員姓名換成「成員1、成員2…」，金鑰換成 [REDACTED]。
    """
    if os.getenv("AGENT_RUNS_LOG", "").strip().lower() not in {"1", "true", "yes"}:
        return

    from privacy import sanitize_run  # 放在這裡，只有要寫紀錄時才載入

    row = {"logged_at": datetime.now().isoformat(timespec="seconds")}
    row.update(sanitize_run(envelope, user_input=user_input, model=model))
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
    if due is not None and not re.fullmatch(r"\d{4}-\d{2}-\d{2}", str(due)):
        problems.append(f"due 格式應為 YYYY-MM-DD: {due!r}")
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