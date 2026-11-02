"""不經過 LLM，直接測試 Server 的安全機制 (第 34 頁的角色差異)。
執行前請確認 .env 內有 CLIENT_API_KEY 與 ADMIN_SECRET_KEY。"""
import json
import os
import subprocess
import sys

from dotenv import load_dotenv

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

load_dotenv()
USER_KEY = os.getenv("CLIENT_API_KEY")
ADMIN_KEY = os.getenv("ADMIN_SECRET_KEY")
if not USER_KEY or not ADMIN_KEY:
    raise SystemExit("請先在 .env 設定 CLIENT_API_KEY 與 ADMIN_SECRET_KEY")

server_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "smart_home_server.py")
process = subprocess.Popen(
    [sys.executable, server_path],
    stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
    text=True, encoding="utf-8", errors="replace",
)

_next_id = 0


def call(label, method, params=None, key=None):
    global _next_id
    _next_id += 1
    params = dict(params or {})
    if key is not None:
        params["_meta"] = {"api_key": key}
    process.stdin.write(json.dumps({"jsonrpc": "2.0", "id": _next_id, "method": method, "params": params}) + "\n")
    process.stdin.flush()
    res = json.loads(process.stdout.readline())
    if "error" in res:
        outcome = f"拒絕 -> {res['error']['message']}"
    else:
        outcome = "成功"
    print(f"{label:<38} {outcome}")
    return res


try:
    print("=== 身分驗證 ===")
    call("沒有金鑰 tools/list", "tools/list")
    call("錯誤金鑰 tools/list", "tools/list", key="wrong-key")
    call("一般金鑰 tools/list", "tools/list", key=USER_KEY)

    print("\n=== 授權 (角色) ===")
    call("一般使用者讀 thermostat://status", "resources/read", {"uri": "thermostat://status"}, USER_KEY)
    call("一般使用者讀 admin://audit_logs", "resources/read", {"uri": "admin://audit_logs"}, USER_KEY)
    res = call("管理員讀 admin://audit_logs", "resources/read", {"uri": "admin://audit_logs"}, ADMIN_KEY)

    print("\n=== 稽核日誌內容 (管理員) ===")
    if "result" in res:
        for entry in json.loads(res["result"]["contents"][0]["text"]):
            print(entry)
finally:
    process.terminate()