"""
conflict_client.py  衝突調解 Agent 的 MCP Client (System 1)

流程 (同 SCHEMA.md 第 1 節)：
  使用者輸入爭執描述 -> Cloudflare LLM 決定呼叫 mediate_conflict
  -> conflict_server.py 回傳共通信封 -> 印出 display、存進 agent_runs.jsonl

執行：python conflict_client.py，輸入 exit 離開
"""
import json
import os
import subprocess
import sys
from pathlib import Path

from dotenv import load_dotenv
from openai import OpenAI

from common import check_envelope, error_envelope, log_run, parse_envelope

BASE_DIR = Path(__file__).parent
load_dotenv(BASE_DIR / ".env")

MODEL_NAME = "@cf/meta/llama-3.3-70b-instruct-fp8-fast"
SERVER_PATH = BASE_DIR / "conflict_server.py"

SYSTEM_PROMPT = """你是專題小組的「衝突調解 Agent」，立場中立，不偏袒任何一方。
使用者會描述小組成員之間的爭執。請分析後呼叫 mediate_conflict 工具：
- parties：只填描述中出現的成員姓名
- issue_summary：中立描述爭議重點
- root_causes：1~3 個根本原因
- suggestions：2~3 個具體可執行的折衷建議，每個附理由
- escalate_to_teacher：只有在涉及嚴重衝突（例如人身攻擊、完全不參與、學術倫理問題）時才填 true
- evidence：從使用者描述中摘出支持你判斷的原句
只根據描述中的事實分析，不要編造沒提到的細節。請用繁體中文。"""

cf_account_id = os.getenv("CLOUDFLARE_ACCOUNT_ID")
cf_api_token = os.getenv("CLOUDFLARE_API_TOKEN")
if not cf_account_id or not cf_api_token:
    raise ValueError("找不到 CLOUDFLARE_ACCOUNT_ID 或 CLOUDFLARE_API_TOKEN，請檢查 .env")

llm = OpenAI(
    base_url=f"https://api.cloudflare.com/client/v4/accounts/{cf_account_id}/ai/v1",
    api_key=cf_api_token,
)


class MCPServer:
    """用 subprocess 啟動 server，透過 stdin/stdout 傳 JSON-RPC"""

    def __init__(self, path: Path):
        self.proc = subprocess.Popen(
            [sys.executable, str(path)],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            text=True, encoding="utf-8",
        )
        self.next_id = 1

    def request(self, method: str, params: dict = None) -> dict:
        req = {"jsonrpc": "2.0", "id": self.next_id, "method": method}
        if params is not None:
            req["params"] = params
        self.next_id += 1
        self.proc.stdin.write(json.dumps(req, ensure_ascii=False) + "\n")
        self.proc.stdin.flush()
        line = self.proc.stdout.readline()
        if not line:
            raise RuntimeError("Server 沒有回應：\n" + self.proc.stderr.read())
        return json.loads(line)

    def close(self):
        self.proc.terminate()


def to_llm_tools(mcp_tools: list) -> list:
    """MCP 的 tool schema 轉成 OpenAI / Cloudflare function calling 格式"""
    return [{
        "type": "function",
        "function": {"name": t["name"], "description": t["description"],
                     "parameters": t["inputSchema"]},
    } for t in mcp_tools]


def parse_args(raw):
    """LLM 回傳的 arguments 可能是 JSON 字串或 dict"""
    if isinstance(raw, dict):
        return raw
    try:
        return json.loads(raw or "{}")
    except json.JSONDecodeError:
        return {"_raw_arguments": raw}


def handle_input(server: MCPServer, llm_tools: list, user_input: str):
    response = llm.chat.completions.create(
        model=MODEL_NAME,
        messages=[{"role": "system", "content": SYSTEM_PROMPT},
                  {"role": "user", "content": user_input}],
        tools=llm_tools,
        tool_choice="auto",
    )
    message = response.choices[0].message

    if not message.tool_calls:
        # LLM 沒有呼叫工具：直接回答了。記成 error 信封，方便寫 Verification Log
        text = message.content or "(LLM 沒有回應)"
        env = error_envelope("conflict", "none", "LLM 未呼叫 mediate_conflict，直接回覆文字")
        env["display"] = text
        print("\n" + text)
        log_run(env, user_input=user_input, model=MODEL_NAME)
        return

    for call in message.tool_calls:
        args = parse_args(call.function.arguments)
        reply = server.request("tools/call", {"name": call.function.name, "arguments": args})
        if "error" in reply:
            print(f"\nServer 錯誤：{reply['error']['message']}")
            continue

        env = parse_envelope(reply["result"])
        print("\n" + env["display"])
        log_run(env, user_input=user_input, model=MODEL_NAME)

        problems = check_envelope(env)
        if problems:
            print("\n[格式問題] " + "；".join(problems))


def main():
    server = MCPServer(SERVER_PATH)
    try:
        tools = server.request("tools/list")["result"]["tools"]
        llm_tools = to_llm_tools(tools)
        print("衝突調解 Agent 已啟動，可用工具：" + ", ".join(t["name"] for t in tools))
        print("請描述小組成員之間的爭執（輸入 exit 離開）")

        while True:
            user_input = input("\n> ").strip()
            if user_input.lower() in ("exit", "quit"):
                break
            if not user_input:
                continue
            try:
                handle_input(server, llm_tools, user_input)
            except Exception as e:
                print(f"\n執行失敗：{e}")
    finally:
        server.close()


if __name__ == "__main__":
    main()
