"""
common.py - server 與 client 共用的 envelope（統一回傳格式）

每次工具呼叫的結果都包成同一種格式：
    {
      "version": "1.0",
      "run_id": "a1b2c3d4e5f6",          # 這次呼叫的編號
      "timestamp": "2026-11-02T18:30:00",
      "agent": "meeting",                # 哪個 Agent（會議記錄、任務分派…）
      "tool": "save_meeting",
      "status": "ok",                    # ok / error
      "input_summary": "會議 #3",
      "arguments": {...},                # LLM 傳進來的原始參數
      "data": {...},                     # 給程式／其他 Agent 用的結構化資料
      "display": "..."                   # 給人看的文字（表格）
    }

注意：mcp_server.py 的 stdout 是 JSON-RPC 專用通道，
這個檔在 import 時不能 print 任何東西，否則 client 會讀到壞掉的 JSON。
"""
import json
import re
import uuid
from datetime import datetime
from pathlib import Path

ENVELOPE_VERSION = "1.0"
LOG_FILE = Path(__file__).with_name("runs.jsonl")  # 跟這個檔放同一層，每次呼叫一行
NOTHING = "nothing"  # 要跟 mcp_server.py 的 NOTHING 一樣


# ===== Server 端用 =====
def make_envelope(agent: str, tool: str, data: dict, display: str,
                  input_summary: str = "", arguments: dict = None, status: str = "ok") -> dict:
    return {
        "version": ENVELOPE_VERSION,
        "run_id": uuid.uuid4().hex[:12],
        "timestamp": datetime.now().isoformat(timespec="seconds"),
        "agent": agent,
        "tool": tool,
        "status": status,
        "input_summary": input_summary,
        "arguments": arguments or {},
        "data": data,
        "display": display,
    }


def to_mcp_result(env: dict) -> dict:
    """envelope -> MCP tools/call 的 result

    - structuredContent：完整的 envelope（MCP 2025-06-18 規格的結構化結果欄位）
    - content：同一份 JSON 的文字版，給不認得 structuredContent 的 client（規格建議兩個都給）
    """
    return {
        "content": [{"type": "text", "text": json.dumps(env, ensure_ascii=False)}],
        "structuredContent": env,
        "isError": env["status"] != "ok",
    }


def normalize_meeting(meeting: dict) -> dict:
    """存檔用的 meeting（沒提到的欄位是 "nothing"）-> 乾淨的結構化資料

    - "nothing" 變成 None，程式判斷「有沒有填」比較直接
    - members 從 "陳, 林" 變成 ["陳", "林"]（逗號、全形逗號、頓號都會切）
    """
    def value(key):
        v = meeting.get(key)
        return None if v in (None, "", NOTHING) else v

    members = value("members")
    return {
        "id": meeting.get("id"),
        "outline": value("outline"),
        "start_time": value("start_time"),
        "end_time": value("end_time"),
        "location": value("location"),
        "members": [m.strip() for m in re.split(r"[,，、]", members) if m.strip()] if members else [],
    }


# ===== Client 端用 =====
def parse_envelope(result: dict) -> dict:
    """MCP tools/call 的 result -> envelope

    依序嘗試：structuredContent -> content 文字裡的 JSON -> 純文字（還沒改版的 server）
    """
    env = result.get("structuredContent")
    if isinstance(env, dict) and "display" in env:
        return env

    text = "\n".join(c.get("text", "") for c in result.get("content", []) if c.get("type") == "text")
    try:
        env = json.loads(text)
        if isinstance(env, dict) and "display" in env:
            return env
    except json.JSONDecodeError:
        pass

    # 舊格式（只回一段文字）：把文字當 display 包起來，client 照樣印得出來
    return make_envelope("unknown", "unknown", data={}, display=text,
                         status="error" if result.get("isError") else "ok")


def log_run(env: dict, user_input: str = "", model: str = "") -> None:
    """把一次呼叫追加到 runs.jsonl（一行一筆 JSON，之後好統計、好除錯）"""
    record = {**env, "user_input": user_input, "model": model}
    record.pop("display", None)  # 表格內容跟 data 重複，log 裡不存
    with LOG_FILE.open("a", encoding="utf-8") as f:
        f.write(json.dumps(record, ensure_ascii=False) + "\n")