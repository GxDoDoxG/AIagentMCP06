"""
team_client.py  專題小組協作助理：整合入口

同時連接多個 MCP Server，把所有 tool 一次交給 LLM，由 LLM 決定要呼叫哪個 Agent：
  meeting   -> mcp_server.py       save_meeting
  progress  -> progress_server.py  add_task / update_task_status / get_progress_report
  conflict  -> conflict_server.py  mediate_conflict
  assign    -> assign_server.py    (尚未實作；檔案出現後會自動掛上)

呼叫前檢查 (precheck.py)：
  1. 呼叫模型前，用 Python 換算原話裡的相對日期並放進 prompt
  2. 呼叫 tool 前，比對模型填的人名、地點、日期與原話；不符或缺漏時當場詢問使用者

執行：python team_client.py，輸入 exit 離開
"""
import asyncio
import json
import os
import sys
from contextlib import AsyncExitStack
from datetime import datetime
from pathlib import Path

from dotenv import load_dotenv
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from openai import OpenAI

from common import check_envelope, log_run, parse_envelope
from precheck import date_hint, run_precheck

BASE_DIR = Path(__file__).parent
load_dotenv(BASE_DIR / ".env")

ACCOUNT_ID = os.getenv("CLOUDFLARE_ACCOUNT_ID")
API_TOKEN = os.getenv("CLOUDFLARE_API_TOKEN")
if not ACCOUNT_ID or not API_TOKEN:
    raise ValueError("找不到 CLOUDFLARE_ACCOUNT_ID 或 CLOUDFLARE_API_TOKEN，請檢查 .env")

llm = OpenAI(
    base_url=f"https://api.cloudflare.com/client/v4/accounts/{ACCOUNT_ID}/ai/v1",
    api_key=API_TOKEN,
)
MODEL_NAME = "@cf/meta/llama-3.3-70b-instruct-fp8-fast"

SERVERS = {
    "meeting": "mcp_server.py",
    "progress": "progress_server.py",
    "conflict": "conflict_server.py",
    "assign": "assign_server.py",  # 還沒做：檔案不存在就略過
}

NOT_SUPPORTED = "抱歉，這個功能還沒有提供。目前支援：記錄會議、新增任務與回報進度、查詢進度、衝突調解。"


def today_info() -> str:
    now = datetime.now()
    fixed = os.getenv("PROGRESS_TODAY")  # 與 progress_server 共用，測試時固定日期
    if fixed:
        now = datetime.strptime(fixed, "%Y-%m-%d")
    return f"{now:%Y-%m-%d} ({now:%A})"


def system_prompt(has_assign: bool, user_input: str = "") -> str:
    lines = [
        f"You are the assistant of a student project team. Today is {today_info()}.",
        "Pick exactly one tool that fits the user's message, or no tool if none fits:",
        "- A meeting (time, place, members) to be recorded -> save_meeting.",
        "- A new task is mentioned -> add_task.",
        "- A member reports progress on an existing task -> update_task_status.",
        "- The user asks about project progress, deadlines or risks -> get_progress_report.",
        "- The user describes a dispute between team members -> mediate_conflict.",
    ]
    if has_assign:
        lines.append("- The user wants tasks distributed among members -> use the assignment tool.")
    lines += [
        "Rules:",
        "- Copy names, places, task titles and quoted sentences exactly as the user wrote them, "
        "in the same language. Do not translate or rewrite them.",
        '- If something is not mentioned, use "nothing". Do not guess.',
        "- Convert relative dates into YYYY-MM-DD (or YYYY-MM-DD HH:MM for meetings) based on today.",
        "- For mediate_conflict, only analyse facts stated by the user and answer in Traditional Chinese.",
        "- Greetings, questions about the schedule, and anything else: do not call any tool.",
    ]
    hint = date_hint(user_input)
    if hint:
        lines.append(hint)
    return "\n".join(lines)


SUMMARY_PROMPT = (
    "You are a project progress assistant for a student team. Today is {today}.\n"
    "Based on the progress data below, write a short progress report in the same language as the "
    "user's question (Traditional Chinese if they wrote Chinese): the overall situation, which tasks "
    "might miss their deadline, and which people have not updated recently."
)


def summarize(user_input: str, env: dict) -> str:
    response = llm.chat.completions.create(
        model=MODEL_NAME,
        messages=[
            {"role": "system", "content": SUMMARY_PROMPT.format(today=today_info())},
            {"role": "user",
             "content": f"Question: {user_input}\n\nProgress data:\n{json.dumps(env['data'], ensure_ascii=False)}"},
        ],
    )
    return response.choices[0].message.content.strip()


async def handle_input(routes: dict, llm_tools: list, has_assign: bool, user_input: str):
    response = llm.chat.completions.create(
        model=MODEL_NAME,
        messages=[{"role": "system", "content": system_prompt(has_assign, user_input)},
                  {"role": "user", "content": user_input}],
        tools=llm_tools, tool_choice="auto",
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

        session = routes.get(tc.function.name)
        if session is None:
            print(f"\n找不到 tool：{tc.function.name}")
            continue

        # 呼叫前檢查：不符或缺漏時當場詢問使用者，取消則不呼叫 tool
        checked, issues = run_precheck(tc.function.name, args, user_input)
        if checked is None:
            print("\n已取消，這次沒有呼叫 tool。")
            continue
        if issues:
            print(f"  [已修正後呼叫] {tc.function.name} {checked}")
        args = checked

        result = await session.call_tool(tc.function.name, arguments=args)
        env = parse_envelope(result.model_dump(by_alias=True))
        print("\n" + env["display"])
        for w in env["warnings"]:
            print(f"  [warning] {w}")

        if env["tool"] == "get_progress_report" and env["status"] == "ok":
            summary = summarize(user_input, env)
            env["data"]["summary"] = summary
            print("\n進度摘要:\n" + summary)

        if issues:
            # 只記欄位與問題種類，不記原話與人名
            env.setdefault("meta", {})["precheck"] = [i.to_log() for i in issues]
            env["warnings"].append(f"pre-check 修正了 {len(issues)} 個欄位")
        log_run(env, user_input=user_input, model=MODEL_NAME)
        problems = check_envelope(env)
        if problems:
            print("\n[格式問題] " + "；".join(problems))


async def main():
    async with AsyncExitStack() as stack:
        routes, llm_tools = {}, []
        for agent, filename in SERVERS.items():
            path = BASE_DIR / filename
            if not path.exists():
                print(f"[略過] {agent} Agent：找不到 {filename}")
                continue
            params = StdioServerParameters(command=sys.executable, args=[str(path)])
            read, write = await stack.enter_async_context(stdio_client(params))
            session = await stack.enter_async_context(ClientSession(read, write))
            await session.initialize()
            for t in (await session.list_tools()).tools:
                if t.name in routes:
                    raise RuntimeError(f"tool 名稱重複：{t.name}（{agent} 與其他 server 衝突）")
                routes[t.name] = session
                llm_tools.append({"type": "function", "function": {
                    "name": t.name, "description": t.description, "parameters": t.input_schema}})

        has_assign = (BASE_DIR / SERVERS["assign"]).exists()
        print("專題小組協作助理已啟動，可用工具：" + ", ".join(routes))
        print("範例：下週五前小美要做簡報 / 登入 API 我做完了 / 目前進度如何？ / 小明和小華在吵分工")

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
                await handle_input(routes, llm_tools, has_assign, user_input)
            except Exception as e:
                print(f"\n[Error] {e}")
    print("\nGoodbye!")


if __name__ == "__main__":
    asyncio.run(main())

