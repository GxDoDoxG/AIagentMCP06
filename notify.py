"""
notify.py  server 執行工具時送出進度通知 (MCP 的 notifications/progress)

client 呼叫工具時如果有帶 progressToken (放在 params._meta)，server 就可以在回傳結果之前，
先送好幾行「做到哪了」給 client；chat_service 收到後會即時印出來，例如：
    [calendar] 1. 找出這組的組員
    [calendar] 2. 算每個人沒空的時段
client 沒帶 progressToken 就什麼都不送 (team_client 這種舊的 client 不受影響)。

用法 (server 裡)：
    notify.begin(params)          # 每次收到 tools/call 先呼叫 (state_store.begin 會幫你呼叫)
    notify.progress("讀取小組資料")
"""
import json
import sys

_state = {"token": None, "count": 0}


def begin(params: dict = None):
    """記住這次請求的 progressToken，步驟從 0 重新算"""
    meta = (params or {}).get("_meta") or {}
    _state["token"] = meta.get("progressToken")
    _state["count"] = 0


def progress(message: str, total: int = None):
    """送一行進度通知 (第幾步、說明)；client 沒帶 progressToken 就不送"""
    if _state["token"] is None:
        return
    _state["count"] += 1
    params = {"progressToken": _state["token"], "progress": _state["count"], "message": message}
    if total is not None:
        params["total"] = total
    # ensure_ascii=True：中文變成 \uXXXX，整行都是英文字元。組員的 progress_server、mcp_server 在 Windows 上
    # stdout 是 cp950 (沒改成 UTF-8)，直接印中文會變成 cp950，client 用 UTF-8 讀不懂就整條連線卡死
    print(json.dumps({"jsonrpc": "2.0", "method": "notifications/progress", "params": params}, ensure_ascii=True),
          flush=True)