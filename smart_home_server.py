import sys
import io
import os
import json
import math
import time
import hmac
import asyncio
from collections import defaultdict, deque
from datetime import datetime

# 強制修正 Windows 下 STDIO 的 UTF-8 與 Emoji 控制台編碼問題
if sys.platform == "win32":
    sys.stdin = io.TextIOWrapper(sys.stdin.buffer, encoding="utf-8", errors="replace")
    sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")
    sys.stderr = io.TextIOWrapper(sys.stderr.buffer, encoding="utf-8", errors="replace")

# =========================================================
# 模擬智慧家庭伺服器內部狀態 (State) 與靜態數據 (Knowledge)
# =========================================================
state = {
    "current_temp": 28.0,
    "target_temp": 28.0,
    "heating": False,
    "cooling": False,
    "energy_saving_mode": False,
    "total_kwh": 14.5,
}

documents = {
    "manual": """# 智慧恆溫器使用說明書

## 基本操作
- 設定溫度：可設定 16 到 30 度（攝氏）。目標溫度高於室溫時啟動暖氣，低於室溫時啟動冷氣。
- 省電模式：啟用後會將目標溫度往節能方向調整 2 度。

## 常見問題排查
1. 冷氣或暖氣沒有反應：確認目標溫度與室溫確實有差距。
2. 耗電量偏高：確認是否開啟省電模式，並檢查目標溫度是否設得過低或過高。
3. 仍無法排除：請聯絡管理員。
"""
}

# 目標溫度的合理範圍 (攝氏)
MIN_TEMP, MAX_TEMP = 16.0, 30.0


# =========================================================
# SecurityManager：身分驗證、授權、速率限制、稽核日誌
# =========================================================
class SecurityManager:
    MAX_REQ_PER_MIN = 60
    MAX_FAILED_AUTH_PER_MIN = 10
    MAX_LOG_ENTRIES = 1000

    def __init__(self):
        # 不設預設值：金鑰沒設定就直接讓 Server 啟動失敗，避免退回公開的預設金鑰
        self.user_key = os.getenv("CLIENT_API_KEY")
        self.admin_key = os.getenv("ADMIN_SECRET_KEY")
        if not self.user_key or not self.admin_key:
            raise RuntimeError("CLIENT_API_KEY 與 ADMIN_SECRET_KEY 必須在 .env 中設定")

        self.rate_limits = defaultdict(deque)   # 每個角色的請求時間戳
        self.failed_auth = deque()              # 驗證失敗的時間戳
        self.audit_log = deque(maxlen=self.MAX_LOG_ENTRIES)  # 有上限的稽核日誌

    # 1. 身分驗證：回傳角色 ("admin" / "user")，驗證失敗回傳 None
    def authenticate(self, request: dict):
        params = request.get("params")
        meta = params.get("_meta") if isinstance(params, dict) else None
        key = meta.get("api_key") if isinstance(meta, dict) else None
        if not isinstance(key, str):
            return None
        key_b = key.encode("utf-8")
        is_admin = hmac.compare_digest(key_b, self.admin_key.encode("utf-8"))
        is_user = hmac.compare_digest(key_b, self.user_key.encode("utf-8"))
        return "admin" if is_admin else ("user" if is_user else None)

    # 2. 授權：這個角色可不可以做這件事
    def authorize(self, role: str, method: str, params) -> bool:
        uri = params.get("uri") if isinstance(params, dict) else None
        if method == "resources/read" and isinstance(uri, str) and uri.startswith("admin://"):
            return role == "admin"
        return True

    # 3. 速率限制 (滑動視窗 60 秒)
    @staticmethod
    def _allow(bucket: deque, limit: int) -> bool:
        now = time.time()
        while bucket and now - bucket[0] >= 60:
            bucket.popleft()
        if len(bucket) >= limit:
            return False
        bucket.append(now)
        return True

    def check_rate_limit(self, client_id: str) -> bool:
        return self._allow(self.rate_limits[client_id], self.MAX_REQ_PER_MIN)

    def auth_locked(self) -> bool:
        now = time.time()
        while self.failed_auth and now - self.failed_auth[0] >= 60:
            self.failed_auth.popleft()
        return len(self.failed_auth) >= self.MAX_FAILED_AUTH_PER_MIN

    def register_auth_failure(self):
        self.failed_auth.append(time.time())

    # 4. 稽核日誌 (不記錄金鑰與完整參數)
    def log(self, method=None, request_id=None, role=None, success=None, reason=None):
        self.audit_log.append({
            "timestamp": datetime.now().isoformat(),
            "method": method,
            "req_id": request_id,
            "role": role,
            "success": success,
            "reason": reason,
        })

    def get_audit_log(self, role: str):
        if role != "admin":
            raise PermissionError("Forbidden: Requires Admin privileges.")
        return list(self.audit_log)


security_manager = SecurityManager()


# =========================================================
# 輔助函式
# =========================================================
def text_result(req_id, text):
    return {"jsonrpc": "2.0", "id": req_id, "result": {"content": [{"type": "text", "text": text}]}}


def error_result(req_id, code, message):
    return {"jsonrpc": "2.0", "id": req_id, "error": {"code": code, "message": message}}


def parse_bool(value, default=False):
    """LLM 常把布林值當成字串傳進來，bool("false") 會是 True，所以要自己解析。"""
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        v = value.strip().lower()
        if v in ("true", "1", "yes", "on"):
            return True
        if v in ("false", "0", "no", "off"):
            return False
    if isinstance(value, (int, float)):
        return bool(value)
    return default


def current_kw():
    return 3.8 if (state["heating"] or state["cooling"]) else 0.5


async def handle_request(line: str):
    """處理傳入的無狀態 JSON-RPC 請求 (MCP v2 標準)"""
    if not line.strip():
        return

    request = None
    try:
        request = json.loads(line)
        req_id = request.get("id")
        method = request.get("method")
        params = request.get("params")
        if not isinstance(params, dict):
            params = {}

        # --------------------------------------------------------
        # 安全性檢查：鎖定 -> 驗證 -> 速率限制 -> 授權 -> 稽核
        # --------------------------------------------------------
        def reject(code, message, reason, role=None):
            security_manager.log(method=method, request_id=req_id, role=role, success=False, reason=reason)
            print(json.dumps(error_result(req_id, code, message), ensure_ascii=False), flush=True)

        if security_manager.auth_locked():
            return reject(-32003, "SecurityError: Too many failed attempts", "auth_locked")

        role = security_manager.authenticate(request)
        if role is None:
            security_manager.register_auth_failure()
            return reject(-32002, "SecurityError: Invalid or missing API Key in _meta", "auth_failed")

        if not security_manager.check_rate_limit(role):
            return reject(-32001, "SecurityError: Rate limit exceeded (Max 60 req/min)", "rate_limited", role)

        if not security_manager.authorize(role, method, params):
            return reject(-32004, "Forbidden: Requires Admin privileges.", "forbidden", role)

        security_manager.log(method=method, request_id=req_id, role=role, success=True)

        # =========================================================
        # 元件一：Tool Providers (動作與能力)
        # =========================================================
        if method == "tools/list":
            response = {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "tools": [
                        {
                            "name": "set_temperature",
                            "description": "設定恆溫器的目標溫度（攝氏）。使用者想把冷氣或暖氣設定或維持在某個溫度時使用",
                            "inputSchema": {
                                "type": "object",
                                "properties": {
                                    "target_temp": {"type": "number", "description": "目標溫度（攝氏）"}
                                },
                                "required": ["target_temp"],
                            },
                        },
                        {
                            "name": "set_energy_mode",
                            "description": "開啟或關閉省電模式",
                            "inputSchema": {
                                "type": "object",
                                "properties": {
                                    "enabled": {"type": "boolean", "description": "true 為開啟省電模式，false 為關閉"}
                                },
                                "required": ["enabled"],
                            },
                        },
                        {
                            "name": "get_energy_metrics",
                            "description": "獲取當前智慧家庭的實時用電量、功率與耗電統計數據",
                            "inputSchema": {"type": "object", "properties": {}},
                        },
                    ]
                },
            }

        elif method == "tools/call":
            tool_name = params.get("name")
            args = params.get("arguments")
            if not isinstance(args, dict):
                args = {}

            if tool_name == "set_temperature":
                try:
                    target = float(args.get("target_temp"))
                except (ValueError, TypeError):
                    target = None

                if target is None or not math.isfinite(target) or not (MIN_TEMP <= target <= MAX_TEMP):
                    response = text_result(
                        req_id,
                        f"❌ 溫度設定失敗：目標溫度必須是 {MIN_TEMP:g} 到 {MAX_TEMP:g} 度之間的數字。"
                        f"目前目標溫度維持 {state['target_temp']}°C",
                    )
                else:
                    state["target_temp"] = target
                    if state["target_temp"] > state["current_temp"]:
                        state["heating"], state["cooling"] = True, False
                    elif state["target_temp"] < state["current_temp"]:
                        state["heating"], state["cooling"] = False, True
                    else:
                        state["heating"], state["cooling"] = False, False

                    status_text = (
                        f"🌡️ 溫度設定成功！目標溫度已調整為 {state['target_temp']}°C "
                        f"(室溫: {state['current_temp']}°C, "
                        f"暖氣: {'開啟' if state['heating'] else '關閉'}, "
                        f"冷氣: {'開啟' if state['cooling'] else '關閉'})"
                    )
                    response = text_result(req_id, status_text)

            elif tool_name == "set_energy_mode":
                enabled = parse_bool(args.get("enabled"), default=False)
                state["energy_saving_mode"] = enabled
                if enabled:
                    if state["heating"]:
                        state["target_temp"] -= 2.0
                    elif state["cooling"]:
                        state["target_temp"] += 2.0

                status_text = f"⚡ 省電模式已{'啟用' if enabled else '停用'}！目前目標溫度：{state['target_temp']}°C"
                response = text_result(req_id, status_text)

            elif tool_name == "get_energy_metrics":
                report_data = (
                    f"⚡ 當前即時功率：{current_kw()} kW，"
                    f"今日累計用電：{state['total_kwh']} kWh，"
                    f"省電模式：{'已開啟' if state['energy_saving_mode'] else '未開啟'}"
                )
                response = text_result(req_id, report_data)

            else:
                response = error_result(req_id, -32601, f"Unknown tool: {tool_name}")

        # =========================================================
        # 元件二：Resource Providers (知識庫與資料)
        # =========================================================
        elif method == "resources/list":
            resources = [
                {
                    "uri": "thermostat://status",
                    "name": "Thermostat Live Status",
                    "description": "獲取智慧恆溫器當前的即時運作狀態與溫濕度",
                    "mimeType": "application/json",
                },
                {
                    "uri": "energy://metrics",
                    "name": "Energy Metrics",
                    "description": "即時功率、累計用電量與省電模式狀態",
                    "mimeType": "application/json",
                },
                {
                    "uri": "doc://manual",
                    "name": "Thermostat User Manual",
                    "description": "恆溫器官方使用說明書與指南",
                    "mimeType": "text/markdown",
                },
            ]
            # 最小權限原則：只有管理員看得到稽核日誌資源
            if role == "admin":
                resources.append({
                    "uri": "admin://audit_logs",
                    "name": "Audit Logs",
                    "description": "系統稽核日誌（僅限管理員）",
                    "mimeType": "application/json",
                })
            response = {"jsonrpc": "2.0", "id": req_id, "result": {"resources": resources}}

        elif method == "resources/read":
            uri = params.get("uri")
            if uri == "thermostat://status":
                data = json.dumps(state, ensure_ascii=False)
                response = {"jsonrpc": "2.0", "id": req_id, "result": {"contents": [{"uri": uri, "mimeType": "application/json", "text": data}]}}
            elif uri == "energy://metrics":
                energy_data = json.dumps({
                    "current_kw": current_kw(),
                    "total_kwh": state["total_kwh"],
                    "energy_saving_active": state["energy_saving_mode"],
                }, ensure_ascii=False)
                response = {"jsonrpc": "2.0", "id": req_id, "result": {"contents": [{"uri": uri, "mimeType": "application/json", "text": energy_data}]}}
            elif uri == "doc://manual":
                response = {"jsonrpc": "2.0", "id": req_id, "result": {"contents": [{"uri": uri, "mimeType": "text/markdown", "text": documents["manual"]}]}}
            elif uri == "admin://audit_logs":
                # authorize() 已經擋掉非管理員，這裡再檢查一次 (defense in depth)
                logs = json.dumps(security_manager.get_audit_log(role), ensure_ascii=False)
                response = {"jsonrpc": "2.0", "id": req_id, "result": {"contents": [{"uri": uri, "mimeType": "application/json", "text": logs}]}}
            else:
                response = error_result(req_id, -32602, f"Unknown Resource URI: {uri}")

        # =========================================================
        # 元件三：Prompt Providers (可複用的 Prompt 範本)
        # =========================================================
        elif method == "prompts/list":
            response = {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "prompts": [
                        {
                            "name": "daily_energy_report",
                            "description": "每日節能報告 Prompt 範本",
                            "arguments": [
                                {"name": "user_name", "description": "使用者名稱", "required": False}
                            ],
                        },
                        {
                            "name": "troubleshoot_hvac",
                            "description": "HVAC 空調系統故障排查 Prompt 範本",
                            "arguments": [
                                {"name": "issue_description", "description": "異常狀況描述", "required": True}
                            ],
                        },
                    ]
                },
            }

        elif method == "prompts/get":
            prompt_name = params.get("name")
            prompt_args = params.get("arguments")
            if not isinstance(prompt_args, dict):
                prompt_args = {}

            if prompt_name == "daily_energy_report":
                user = prompt_args.get("user_name", "使用者")
                prompt_text = (
                    f"請為 {user} 撰寫一份簡短的每日節能報告。\n"
                    f"當前恆溫器狀況：{json.dumps(state, ensure_ascii=False)}\n"
                    f"請提出 2 點省電建議。"
                )
                response = {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "result": {
                        "description": "每日節能報告範本",
                        "messages": [{"role": "user", "content": {"type": "text", "text": prompt_text}}],
                    },
                }
            elif prompt_name == "troubleshoot_hvac":
                issue = prompt_args.get("issue_description", "未知問題")
                prompt_text = f"使用者回報設備問題：'{issue}'。\n請根據以下說明書提供排查步驟：\n{documents['manual']}"
                response = {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "result": {
                        "description": "HVAC 故障排查範本",
                        "messages": [{"role": "user", "content": {"type": "text", "text": prompt_text}}],
                    },
                }
            else:
                response = error_result(req_id, -32601, f"Unknown prompt: {prompt_name}")

        # 未知 Method
        else:
            response = error_result(req_id, -32601, f"Method not found: {method}")

        # 透過 STDIO 輸出 JSON-RPC 字串給 Client
        print(json.dumps(response, ensure_ascii=False), flush=True)

    except Exception as e:
        # 詳細錯誤只寫到 stderr，不回傳給 Client，避免洩漏內部資訊
        print(f"[server error] {type(e).__name__}: {e}", file=sys.stderr, flush=True)
        req_id = request.get("id") if isinstance(request, dict) else None
        print(json.dumps(error_result(req_id, -32000, "Internal server error"), ensure_ascii=False), flush=True)


async def main():
    while True:
        line = await asyncio.to_thread(sys.stdin.readline)
        if not line:
            break
        await handle_request(line)


if __name__ == "__main__":
    if sys.platform == "win32":
        asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())
    asyncio.run(main())