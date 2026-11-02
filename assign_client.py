"""
assign_client.py  任務指派 Agent (System 1)

使用官方 MCP SDK 啟動 assign_server.py，並由 Cloudflare Workers AI 根據 project_state.json
裡的成員技能與可用時數，自動判斷是否要呼叫 assign_tasks。

每次執行都透過 common.py 的 parse_envelope() 解析，並用 log_run() 寫入 agent_runs.jsonl。
"""
import asyncio
import json
import os
import sys
import traceback
from datetime import datetime
from pathlib import Path

sys.dont_write_bytecode = True
os.environ["PYTHONDONTWRITEBYTECODE"] = "1"

for stream in (sys.stdin, sys.stdout, sys.stderr):
    if hasattr(stream, "reconfigure"):
        stream.reconfigure(encoding="utf-8", errors="replace")

from dotenv import load_dotenv
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from openai import OpenAI

from common import log_run, parse_envelope

BASE_DIR = Path(__file__).parent
GLOBAL_ENV_PATH = Path("D:/") / ".env"
load_dotenv(GLOBAL_ENV_PATH, override=True)

ACCOUNT_ID = os.getenv("CLOUDFLARE_ACCOUNT_ID")
API_TOKEN = os.getenv("CLOUDFLARE_API_TOKEN")
if not ACCOUNT_ID or not API_TOKEN:
    raise ValueError("CLOUDFLARE_ACCOUNT_ID or CLOUDFLARE_API_TOKEN not found in .env!")
if not API_TOKEN.isascii():
    raise ValueError(
        "CLOUDFLARE_API_TOKEN must contain ASCII characters only; check for smart quotes or pasted non-ASCII text."
    )

llm = OpenAI(
    base_url=f"https://api.cloudflare.com/client/v4/accounts/{ACCOUNT_ID}/ai/v1",
    api_key=API_TOKEN,
)
MODEL_NAME = "@cf/meta/llama-3.3-70b-instruct-fp8-fast"

NOT_SUPPORTED = "抱歉，這個功能還沒有提供。目前只能協助任務分派與查詢團隊狀態。"
SERVER_PARAMS = StdioServerParameters(
    command=sys.executable,
    args=[str(BASE_DIR / "assign_server.py")],
)


def today_info() -> str:
    now = datetime.now()
    fixed = os.getenv("PROGRESS_TODAY")
    if fixed:
        now = datetime.strptime(fixed, "%Y-%m-%d")
    return f"{now:%Y-%m-%d} ({now:%A})"


def load_project_context() -> str:
    state_path = BASE_DIR / "project_state.json"
    if not state_path.exists():
        return "project_state.json 尚未建立。請先建立 members 和 tasks 資料。"

    try:
        state = json.loads(state_path.read_text(encoding="utf-8"))
    except Exception:
        return "project_state.json 讀取失敗，請確認 JSON 格式正確。"

    members = state.get("members") or []
    tasks = state.get("tasks") or []

    lines = ["Current project state:"]
    if members:
        for member in members:
            if isinstance(member, dict):
                name = member.get("name") or member.get("member") or "unknown"
                skills = member.get("skills") or member.get("skill") or []
                hours = member.get("available_hours")
                if hours is None:
                    hours = member.get("hours")
                lines.append(f"- {name}: skills={skills}, available_hours={hours}")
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
                lines.append(f"- {tid}: {title} | owner={owner} | status={status}")
            else:
                lines.append(f"- {task}")
    else:
        lines.append("- no tasks")
    return "\n".join(lines)


def system_prompt() -> str:
    return (
        f"You are a project assignment assistant. Today is {today_info()}\n"
        "Use the current project state below to decide when to call a tool:\n"
        f"{load_project_context()}\n\n"
        "Rules:\n"
        "- If the user asks to assign tasks to members, call assign_tasks.\n"
        "- If the user asks for the current team or tasks list, call get_team_and_tasks.\n"
        "- Only assign tasks that exist in project_state.json; do not invent tasks or member names.\n"
        "- Copy names, task titles, and reasons exactly as the user wrote them, in the same language.\n"
        "- For any missing value, use 'nothing'.\n"
        "- Convert relative dates into YYYY-MM-DD if needed.\n"
        "- If the message is not about assignment or project state, do not call any tool."
    )


async def handle_input(session: ClientSession, tools: list, user_input: str):
    messages = [
        {"role": "system", "content": system_prompt()},
        {"role": "user", "content": user_input},
    ]
    response = llm.chat.completions.create(
        model=MODEL_NAME,
        messages=messages,
        tools=tools,
        tool_choice="auto",
    )
    msg = response.choices[0].message

    if not msg.tool_calls:
        print(f"\nAssistant: {NOT_SUPPORTED}")
        return

    for tc in msg.tool_calls:
        args = tc.function.arguments
        if isinstance(args, str):
            try:
                args = json.loads(args or "{}")
            except json.JSONDecodeError:
                args = {"_raw_arguments": args}
        print(f"  [AI called] {tc.function.name} {args}")

        result = await session.call_tool(tc.function.name, arguments=args)
        env = parse_envelope(result.model_dump(by_alias=True))
        print("\n" + env["display"])
        for w in env["warnings"]:
            print(f"  [warning] {w}")
        log_run(env, user_input=user_input, model=MODEL_NAME)


async def main():
    async with stdio_client(SERVER_PARAMS) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()
            mcp_tools = [t.model_dump(by_alias=True) for t in (await session.list_tools()).tools]
            tools = [
                {
                    "type": "function",
                    "function": {
                        "name": t["name"],
                        "description": t["description"],
                        "parameters": t["inputSchema"],
                    },
                }
                for t in mcp_tools
            ]

            print("任務指派助理已啟動，輸入 exit 離開。")
            print("範例：請把登入 API 這個任務分給小美，原因是她最熟悉認證，工作量 3 小時")
            print("      目前誰在負責哪些任務？")

            while True:
                try:
                    user_input = input("\nYou: ").strip()
                except (EOFError, KeyboardInterrupt):
                    break
                if user_input.lower() in ("exit", "quit"):
                    break
                if not user_input:
                    continue
                try:
                    await handle_input(session, tools, user_input)
                except Exception as e:
                    print(f"\n[Error] {type(e).__name__}: {e}")
                    traceback.print_exc()
    print("\nGoodbye!")


if __name__ == "__main__":
    asyncio.run(main())
