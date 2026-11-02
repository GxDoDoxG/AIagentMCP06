import asyncio
import json
import os
import subprocess
import sys

from dotenv import load_dotenv
from openai import OpenAI

# 讓 Windows 終端機可以顯示中文與 Emoji
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

# ==========================================
# 1. 環境變數載入與 LLM Client 初始化
# ==========================================
load_dotenv()

cf_account_id = os.getenv("CLOUDFLARE_ACCOUNT_ID")
cf_api_token = os.getenv("CLOUDFLARE_API_TOKEN")

# 一般使用者的金鑰，須與 Server 端 .env 的 CLIENT_API_KEY 相符
MCP_SERVER_API_KEY = os.getenv("CLIENT_API_KEY")

if not cf_account_id or not cf_api_token:
    raise ValueError("❌ 找不到 CLOUDFLARE_ACCOUNT_ID 或 CLOUDFLARE_API_TOKEN！")
if not MCP_SERVER_API_KEY:
    raise ValueError("❌ 找不到 CLIENT_API_KEY！請在 .env 中設定")

# 透過 OpenAI SDK 介面相容性連接 Cloudflare Workers AI Endpoint
openai_client = OpenAI(
    base_url=f"https://api.cloudflare.com/client/v4/accounts/{cf_account_id}/ai/v1",
    api_key=cf_api_token,
)

MODEL_NAME = "@cf/meta/llama-3.3-70b-instruct-fp8-fast"


def mcp_request(req_id: int, method: str, params: dict | None = None) -> str:
    """建立一則帶有安全憑證 (_meta.api_key) 的 JSON-RPC 請求"""
    params = dict(params or {})
    params["_meta"] = {"api_key": MCP_SERVER_API_KEY}
    return json.dumps({"jsonrpc": "2.0", "id": req_id, "method": method, "params": params}) + "\n"


def parse_arguments(raw):
    """LLM 回傳的參數可能是 JSON 字串、dict，或是空字串 (沒有參數的工具)"""
    if isinstance(raw, str):
        return json.loads(raw) if raw.strip() else {}
    return raw or {}


# ==========================================
# 2. MCP Client 與 LLM 協調主邏輯
# ==========================================
async def run_mcp_llm_demo(user_prompt: str):
    print(f"\n{'=' * 60}")
    print(f"👤 [使用者指令]: \"{user_prompt}\"\n")

    current_dir = os.path.dirname(os.path.abspath(__file__))
    server_path = os.path.join(current_dir, "smart_home_server.py")

    # 啟動 MCP Server 子程序 (環境變數會一併傳給子程序)
    process = subprocess.Popen(
        [sys.executable, server_path],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="replace",
    )

    try:
        # Step 1: 發送 JSON-RPC 獲取 MCP Server 工具清單
        process.stdin.write(mcp_request(1, "tools/list"))
        process.stdin.flush()

        raw_res = process.stdout.readline()
        if not raw_res.strip():
            print("❌ Server 啟動失敗：\n", process.stderr.read())
            return

        mcp_tools_res = json.loads(raw_res)
        if "error" in mcp_tools_res:
            print(f"❌ 取得工具清單失敗：{mcp_tools_res['error'].get('message')}")
            return

        available_tools = mcp_tools_res["result"]["tools"]

        # 將 MCP Schema 轉譯為 LLM Function Calling 格式
        cf_tools = []
        for tool in available_tools:
            cf_tools.append({
                "type": "function",
                "function": {
                    "name": tool["name"],
                    "description": tool["description"],
                    "parameters": tool["inputSchema"],
                },
            })

        print("🔍 [MCP Client] 成功獲取 MCP 工具 Schema，傳送至 Cloudflare Workers AI...")

        # Step 2: 第一輪 LLM 呼叫 (意圖辨識)
        messages = [{"role": "user", "content": user_prompt}]

        response = openai_client.chat.completions.create(
            model=MODEL_NAME,
            messages=messages,
            tools=cf_tools,
            tool_choice="auto",
        )

        response_message = response.choices[0].message
        tool_calls = response_message.tool_calls

        # Step 3: 執行 Tool Call 並回傳給 LLM 進行第二輪對話閉環
        if tool_calls:
            parsed_calls = [(tc, tc.function.name, parse_arguments(tc.function.arguments)) for tc in tool_calls]

            # 包裝 Assistant 訊息，content 不能是 None，否則 Cloudflare 會回 400
            assistant_msg_dict = {
                "role": "assistant",
                "content": response_message.content or "",
                "tool_calls": [
                    {
                        "id": tc.id,
                        "type": "function",
                        "function": {"name": name, "arguments": json.dumps(args)},
                    }
                    for tc, name, args in parsed_calls
                ],
            }
            messages.append(assistant_msg_dict)

            for tool_call, function_name, function_args in parsed_calls:
                print(f"🤖 [Cloudflare AI 決策]: 呼叫 MCP 工具 '{function_name}'，參數: {function_args}")

                # 發送 MCP tools/call 請求給 Server (STDIO)，帶上 _meta 安全憑證
                process.stdin.write(mcp_request(2, "tools/call", {
                    "name": function_name,
                    "arguments": function_args,
                }))
                process.stdin.flush()

                # 讀取 MCP Server 執行結果
                mcp_exec_res = json.loads(process.stdout.readline())

                if "error" in mcp_exec_res:
                    result_text = f"執行失敗：{mcp_exec_res['error'].get('message')}"
                elif "result" in mcp_exec_res and "content" in mcp_exec_res["result"]:
                    result_text = mcp_exec_res["result"]["content"][0]["text"]
                else:
                    result_text = f"Server 回傳非預期結構: {json.dumps(mcp_exec_res, ensure_ascii=False)}"

                print(f"⚙️ [MCP Server 執行結果]: {result_text}\n")

                # 將 Tool 執行結果包裝後加回歷史對話紀錄
                messages.append({
                    "role": "tool",
                    "tool_call_id": tool_call.id,
                    "name": function_name,
                    "content": str(result_text),
                })

            # 發送第二輪請求讓 LLM 產生最終回答
            final_response = openai_client.chat.completions.create(
                model=MODEL_NAME,
                messages=messages,
            )
            print(f"🤖 [Cloudflare AI 最終回答]: {final_response.choices[0].message.content}")

        else:
            print(f"🤖 [Cloudflare AI 最終回答]: {response_message.content}")

    finally:
        process.terminate()


# ==========================================
# 3. 主程式進入點 (可在這裡替換 User 問題)
# ==========================================
if __name__ == "__main__":
    questions = [
        "現在幾度？我冷氣想維持在25度",
        # 第 42 頁的測試問題：
        "我是 Alice，請幫我分析當前的用電狀況並提供一份節能報告。",
        "我想開啟省電模式",
    ]
    for q in questions:
        asyncio.run(run_mcp_llm_demo(q))