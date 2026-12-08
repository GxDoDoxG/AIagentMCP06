"""
team_client.py  專題小組協作助理：整合入口

同時連接多個 MCP Server，把所有 tool 一次交給 LLM，由 LLM 決定要呼叫哪個 Agent：
  meeting   -> mcp_server.py       save_meeting
  progress  -> progress_server.py  add_task / update_task_status / get_progress_report
  conflict  -> conflict_server.py  mediate_conflict
  assign    -> assign_server.py    assign_tasks / suggest_assignments / get_team_and_tasks / upsert_member

執行：python team_client.py，輸入 exit 離開
（設環境變數 AGENT_RUNS_LOG=1 才會寫入 agent_runs.jsonl）
"""
import asyncio
from contextlib import AsyncExitStack

from client_config import MODEL_NAME, NOT_SUPPORTED, SERVERS, llm, today_info
from client_prompts import summarize, system_prompt
from common import check_envelope, log_run, parse_envelope, parse_tool_arguments
from mcp_router import connect_mcp_servers
from postcheck import run_postcheck
from precheck import run_precheck
from write_guard import check_user_input, guard_tool_call


async def handle_input(routes: dict, llm_tools: list, has_assign: bool, user_input: str):
    # 1. 輸入端提示注入 / 安全檢查 (write_guard.py)
    input_check = check_user_input(user_input, agent="assign")
    if not input_check.allowed:
        print(f"\n[已阻擋] {input_check.reason}")
        if input_check.envelope:
            log_run(input_check.envelope, user_input=user_input, model=MODEL_NAME)
        return

    response = await asyncio.to_thread(
        llm.chat.completions.create,
        model=MODEL_NAME,
        messages=[
            {"role": "system", "content": system_prompt(has_assign, user_input)},
            {"role": "user", "content": user_input},
        ],
        tools=llm_tools,
        tool_choice="auto",
        max_tokens=1024,
    )
    msg = response.choices[0].message

    if not msg.tool_calls:
        print(f"  [LLM 原本的回答] {msg.content}")
        print(f"\nAssistant: {NOT_SUPPORTED}")
        return

    for tc in msg.tool_calls:
        args = parse_tool_arguments(tc.function.arguments)
        print(f"  [AI called] {tc.function.name} {args}")

        session = routes.get(tc.function.name)
        if session is None:
            print(f"\n找不到 tool：{tc.function.name}")
            continue

        # 2. 呼叫前檢查：比對人名、地點、日期與原話 (precheck.py)
        checked, issues = run_precheck(tc.function.name, args, user_input)
        if checked is None:
            print("\n已取消，這次沒有呼叫 tool。")
            continue
        if issues:
            print(f"  [已修正後呼叫] {tc.function.name} {checked}")
        args = checked

        # 3. 寫入保護：寫檔前確認使用者確實提出要求並阻擋注入 (write_guard.py)
        decision = guard_tool_call(tc.function.name, args, user_input)
        if not decision.allowed:
            print(f"\n[寫入保護] {decision.reason}")
            if decision.envelope:
                log_run(decision.envelope, user_input=user_input, model=MODEL_NAME)
            continue

        # 4. 執行 MCP Tool
        result = await session.call_tool(tc.function.name, arguments=args)
        env = parse_envelope(result.model_dump(by_alias=True))

        # 5. 執行後檢查：依回傳狀態如實回報並檢查衝突分析是否把單方說法當事實 (postcheck.py)
        check = run_postcheck(env, user_input)
        env["warnings"] += check.warnings
        env.setdefault("meta", {})["postcheck"] = check.to_log()
        print("\n" + check.header)
        print("\n" + env["display"])
        for w in env["warnings"]:
            print(f"  [warning] {w}")

        if env["tool"] == "get_progress_report" and env["status"] == "ok":
            summary = await asyncio.to_thread(summarize, user_input, env)
            env["data"]["summary"] = summary
            print("\n進度摘要:\n" + summary)

        if issues:
            # 只記欄位與問題種類，不記原話與人名
            env.setdefault("meta", {})["precheck"] = [i.to_log() for i in issues]
            env["warnings"].append(f"pre-check 修正了 {len(issues)} 個欄位")

        # 6. 紀錄與隱私 (common.py)
        log_run(env, user_input=user_input, model=MODEL_NAME)
        problems = check_envelope(env)
        if problems:
            print("\n[格式問題] " + "；".join(problems))


async def main():
    async with AsyncExitStack() as stack:
        routes, llm_tools, has_assign = await connect_mcp_servers(stack)
        print("專題小組協作助理已啟動，可用工具：" + ", ".join(routes))
        print("範例：下週五前小美要做簡報 / 登入 API 我做完了 / 目前進度如何？ / 把 t5 分給小美 / 小明和小華在吵分工")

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