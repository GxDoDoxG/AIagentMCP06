"""
chat_service.py  聊天入口 (新)：流程跟 team_client.py 一樣，多了登入、小組、名字換代號、每一步的進度

team_client.py 不動。這裡用的都是組員原本的函式：
  write_guard (檢查輸入、寫入確認)、precheck (呼叫前檢查)、postcheck (執行後檢查)、
  client_prompts (系統提示、進度摘要)、mcp_router (連 server)、common (信封、紀錄)
多做的事：
  1. 登入 (account.login) 和選小組：知道是誰、在哪一組
  2. 名字換代號 (name_mask)：原話和系統提示 (裡面有團隊資料) 都先把名字換成 USER_u003 再送給 LLM；
     LLM 填的參數先檢查代號 (check_codes)，再換回名字交給 server；LLM 寫的文字也換回名字
  3. 告訴 server 是哪一組、誰：參數裡加 _group_id、_actor (不是 LLM 填的；server 用 state_store.begin 拿出來)
  4. 每一步印出做到哪、用了什麼、花了幾秒
  5. 兩段式選工具 (像 api_qa)：第 1 段 LLM 先選類別 (new_tools.CATEGORIES)，第 2 段只給這些類別的工具；temperature=0
  6. 選擇快取 (DECISIONS)：同一個人、同一組、同一天問一模一樣的話，而且上次選的都是查詢的工具 → 直接用上次的選擇，
     不用再問 LLM (寫入的工具每次都重新問)；進度摘要 (SUMMARIES) 資料和問題都一樣也直接用上次寫的
  7. 二次確認 (new_tools.second_confirm)、要密碼的工具另外問密碼 (ask_secret，畫面上是 ***，不經過 AI)
  8. 批准模式 (approve_pending)：一件一件問 y / n，n 再問理由；沒回答或打別的就暫停
  9. 換小組、建立小組成功 → 這個聊天換到那一組 (網頁由 routes_mcp 換 session)
資料都在 database (data/ 資料夾)；還沒有帳號和小組時，先跑 python setup_group.py (或 --demo)。

網頁之後可以這樣用 (routes_mcp.py)：
    service = ChatService(user_id, group_id, show=..., ask=...)   # ask：要問使用者時怎麼問
    await service.connect(stack)
    result = await service.handle("小明說小華都不回訊息")

執行：python chat_service.py
"""
import asyncio
import copy
import getpass
import io
import json
import os
import re
import time
import types
from collections import OrderedDict
from contextlib import AsyncExitStack, redirect_stdout
from datetime import date

import account
import answer_words
import charts
import database
import name_mask
import new_tools
import state_store
from client_config import MODEL_NAME, llm
from client_prompts import summarize, system_prompt
from common import check_envelope, format_project_context, log_run, parse_envelope, parse_tool_arguments
from mcp_router import connect_mcp_servers
from postcheck import run_postcheck
from precheck import run_precheck
import write_guard
from write_guard import check_user_input, guard_tool_call, scan_object_for_injection, verify_write_intent

CONTEXT_BLOCK = re.compile(r"<project_state_data>.*?</project_state_data>", re.S)   # 系統提示裡的團隊資料
TEMPERATURE = 0                                      # 選工具不要隨機：同一句話每次選得一樣
DECISIONS = OrderedDict()                            # 選擇快取：(使用者, 小組, 日期, 原話) → [(工具, 參數 JSON)]
SUMMARIES = OrderedDict()                            # 進度摘要快取：(原話, 進度資料) → 摘要
CACHE_MAX = 300


def _remember(cache: OrderedDict, key, value):
    cache[key] = value
    cache.move_to_end(key)
    while len(cache) > CACHE_MAX:
        cache.popitem(last=False)


def _call(name: str, arguments: str):
    """做一個跟 LLM 回傳的 tool_call 一樣格式的物件 (快取、關鍵字用)"""
    return types.SimpleNamespace(function=types.SimpleNamespace(name=name, arguments=arguments))


class ChatService:
    def __init__(self, user_id: str = None, group_id: str = None, show=print, ask=input, web: bool = False,
                 ask_secret=None):
        self.user_id, self.group_id = user_id, group_id
        self.show, self.ask = show, ask                 # show：印進度；ask：要問使用者時 (precheck、write_guard)
        self.ask_secret = ask_secret or (ask if web else getpass.getpass)   # 問密碼：打的字不顯示
        self.web = web                                  # 是不是網頁 (寫入前的確認文字網頁和命令列一樣，都放在問題裡)
        self.routes, self.llm_tools, self.has_assign = {}, [], False

    async def connect(self, stack: AsyncExitStack):
        """連上所有 MCP server (用組員的 mcp_router；new_tools 先把新的 server 加進去)"""
        new_tools.register()
        self.routes, self.llm_tools, self.has_assign = await connect_mcp_servers(stack)
        return list(self.routes)

    def step(self, steps: list, name: str, started: float, detail: str = ""):
        """記一步並印出來：[3] LLM 選工具 (1.25 秒)：add_task"""
        seconds = round(time.perf_counter() - started, 2)
        steps.append({"step": name, "seconds": seconds, "detail": detail})
        self.show(f"  [{len(steps)}] {name} ({seconds} 秒){'：' + detail if detail else ''}")

    def uses_database(self) -> bool:
        """有選小組才換代號、才告訴 server 是哪一組 (沒登入時 server 用預設那組)"""
        return bool(self.group_id)

    def prompt(self, user_input: str, offered=None) -> str:
        """
        系統提示：用組員的 system_prompt；database 模式把裡面的團隊資料換成「這次聊天的這組」
        (system_prompt 拿的是預設那組，有好幾組時可能不是這組)；offered：這次給 LLM 的工具 (路由說明只留這些的)
        """
        text = system_prompt(self.has_assign, user_input) + "\n" + new_tools.routing_text(offered)
        if self.uses_database() and CONTEXT_BLOCK.search(text):
            fresh = CONTEXT_BLOCK.search(format_project_context(state_store.state_of_group(self.group_id)))
            if fresh:
                text = CONTEXT_BLOCK.sub(lambda m: fresh.group(0), text)
        return text

    async def handle(self, user_input: str) -> dict:
        """
        處理一句話，回傳 {"reply": 要給使用者看的話, "results": [每個工具的結果], "steps": [每一步], "notes": [...]}
        """
        steps, notes = [], []
        started = time.perf_counter()
        check = check_user_input(user_input, agent="assign")             # 1. 檢查輸入 (提示注入)
        if not check.allowed:
            if check.envelope:
                log_run(check.envelope, user_input=user_input, model=MODEL_NAME)
            self.step(steps, "檢查輸入 (write_guard)", started, "已阻擋")
            return {"reply": f"[已阻擋] {check.reason}", "results": [], "steps": steps, "notes": notes}
        self.step(steps, "檢查輸入 (write_guard)", started, "通過")

        if self.uses_database() and not account.has_faculty(self.group_id):  # 小組一定要有教授才能聊天
            return {"reply": "這組還沒有指導教授，請先到網頁的組員頁加入教授，才能用聊天", "results": [],
                    "steps": steps, "notes": notes}

        table, masked = None, user_input                                  # 2. 名字換代號
        if self.uses_database():
            started = time.perf_counter()
            table = name_mask.name_table(self.group_id)
            same = name_mask.ambiguous_in(user_input, table)
            if same:
                names = "、".join(f"{n} ({len(ids)} 位)" for n, ids in same.items())
                self.step(steps, "名字換代號 (name_mask)", started, "有同名的人")
                return {"reply": f"這組有同名的人：{names}，請說清楚是哪一位 (例如加上帳號)", "results": [],
                        "steps": steps, "notes": notes}
            outsiders = name_mask.outsiders(user_input, table)
            if outsiders:
                notes.append("、".join(o["name"] for o in outsiders) + " 不在這組")
            masked = name_mask.mask(user_input, table)
            self.step(steps, "名字換代號 (name_mask)", started,
                      f"換了 {len(name_mask.mentioned(user_input, table))} 個名字")

        key = self.decision_key(user_input)                               # 3. 選工具：先看選擇快取
        started = time.perf_counter()
        msg = None
        if key in DECISIONS:
            DECISIONS.move_to_end(key)
            calls = [_call(name, arguments) for name, arguments in DECISIONS[key]]
            self.step(steps, "LLM 選工具", started,
                      f"[快取] 一樣的問題，用上次選的：{'、'.join(c.function.name for c in calls)}")
        else:
            kinds, offered = await self.pick_kinds(masked, steps)        # 第 1 段：類別
            started = time.perf_counter()                                 # 第 2 段：只給這些類別的工具
            prompt = self.prompt(user_input, [t["function"]["name"] for t in offered])
            if table:
                prompt = name_mask.mask(prompt, table)                    # 團隊資料裡的名字也換掉
            response = await asyncio.to_thread(
                llm.chat.completions.create, model=MODEL_NAME, temperature=TEMPERATURE,
                messages=[{"role": "system", "content": prompt}, {"role": "user", "content": masked}],
                tools=offered, tool_choice="auto", max_tokens=1024)
            msg = response.choices[0].message
            calls = list(msg.tool_calls or [])
            detail = "、".join(tc.function.name for tc in calls) + f" (這次給 {len(offered)} 個工具)"
            if not calls:                                                 # LLM 沒選：照關鍵字找查詢的工具
                hit = new_tools.keyword_tool(user_input, self.routes)
                calls = [hit] if hit else []
                detail = f"沒有選工具 → 照關鍵字用 {hit.function.name}" if hit else "沒有選工具"
            self.step(steps, "LLM 選工具", started, detail)
            if calls and all(c.function.name in new_tools.READ_TOOLS for c in calls):   # 只有查詢才存
                _remember(DECISIONS, key, [(c.function.name, c.function.arguments) for c in calls])

        if not calls:
            text = (msg.content or "") if msg else ""
            text = name_mask.unmask(text, table) if table else text
            return {"reply": new_tools.NOT_SUPPORTED, "llm_text": text, "results": [], "steps": steps, "notes": notes}
        results = [await self.run_tool(tc, user_input, masked, table, steps) for tc in calls]
        switched = next((r["switch_group"] for r in results if r.get("switch_group")), None)
        return {"reply": "", "results": results, "steps": steps, "notes": notes, "switch_group": switched}

    def decision_key(self, user_input: str) -> tuple:
        """選擇快取的鑰匙：同一個人、同一組、同一天 (「明天」每天不一樣)、一模一樣的話 (空白、大小寫不算)"""
        return (self.user_id, self.group_id, date.today().isoformat(), re.sub(r"\s+", " ", user_input.strip().lower()))

    async def pick_kinds(self, masked: str, steps: list) -> tuple:
        """
        兩段式的第 1 段：LLM 只看類別的說明，選要哪幾類 → 回傳 (類別, 第 2 段要給的工具)。
        LLM 回答看不懂或沒選 → 全部的工具都給 (跟以前一樣，不會因為第 1 段選錯就做不了)
        """
        started = time.perf_counter()
        try:
            response = await asyncio.to_thread(
                llm.chat.completions.create, model=MODEL_NAME, temperature=TEMPERATURE, max_tokens=100,
                messages=[{"role": "system", "content": new_tools.ROUTE_KINDS},
                          {"role": "user", "content": new_tools.kinds_question(masked)}])
            reply = response.choices[0].message.content or ""
        except Exception as e:                                            # 第 1 段失敗：第 2 段給全部，錯誤留給第 2 段報
            reply = ""
            self.show(f"  [第 1 段] 選類別失敗 ({e})，改給全部的工具")
        kinds = new_tools.pick_kinds(reply)
        offered = new_tools.tools_for(kinds, self.llm_tools)
        detail = ("、".join(kinds) if kinds else "看不懂或沒選，給全部的工具") + f" → {len(offered)} 個工具"
        self.step(steps, "LLM 選類別 (第 1 段)", started, detail)
        return kinds, offered

    def guard(self, name: str, args: dict, user_input: str, can_back: bool = False):
        """
        寫入保護：檢查還是交給組員的 write_guard，但問使用者的話換成看得懂的
        (要做什麼、名字用「帳號名 (姓名)」，問同不同意)，不再問「確定要寫入 database 嗎」。
        有 new_tools.edit_field 的工具 (公告內容、標題…)：同意嗎 時打 y、b、n 以外的字 → 當成新的內容，
        再用「輸入是「…」，是否正確？」確認一次，然後回到同意嗎 (跟其他確認一樣的格式)
        會被擋下來的 (提示注入、只是打招呼、嚴格模式有提醒) 直接交給 write_guard，不用問
        can_back：剛才問過使用者問題 → 回答 b (answer_words.BACK) 回傳 new_tools.GO_BACK，讓 run_tool 重問
        """
        intent = verify_write_intent(name, args, user_input) if name in write_guard.WRITE_TOOLS else None
        strict = os.getenv("WRITE_GUARD_MODE", "confirm").strip().lower() == "strict"
        if intent is None or scan_object_for_injection(args) or intent.hard_block_reason or (strict and intent.warnings):
            return guard_tool_call(name, args, user_input, input_fn=self.ask)
        edit = new_tools.edit_field(name)                       # 公告內容、標題…：同意嗎 時可以直接打新的
        while True:
            answer = self.ask(new_tools.confirm_text(name, args, self.user_id, self.group_id, intent.warnings, can_back))
            w = answer_words.word(answer)
            if can_back and w in answer_words.BACK:
                return new_tools.GO_BACK
            if edit and w and not new_tools.agreed(answer) and w not in answer_words.REFUSE:
                value = new_tools.confirm_typed(self.ask, str(answer).strip(), edit[1])   # 再確認一次新打的
                if value is not None:                           # n：不換，回到同意嗎
                    args[edit[0]] = value
                continue
            break
        with redirect_stdout(io.StringIO()):                    # write_guard 會 print 工程師版的預覽，不給使用者看
            return guard_tool_call(name, args, user_input,
                                   input_fn=lambda question: "y" if new_tools.agreed(answer) else "n")

    def log(self, env: dict, user_input: str, masked: str, table):
        """寫執行紀錄 (AGENT_RUNS_LOG=1 才會寫)：有代號表時名字換成代號再寫，紀錄檔裡不留真名"""
        if table:
            env, user_input = name_mask.mask_data(env, table), masked
        log_run(env, user_input=user_input, model=MODEL_NAME)

    def usage(self, tool: str, status: str, started: float):
        """登入的使用者每次用工具都記到 database 的使用紀錄 (誰、哪個工具、成功沒、花多久)"""
        if self.uses_database() and self.user_id:
            ms = int((time.perf_counter() - started) * 1000)
            database.log_usage(self.user_id, tool, status, ms, self.group_id)

    async def run_tool(self, tc, user_input: str, masked: str, table, steps: list) -> dict:
        """一個工具呼叫：檢查代號 → 換回名字 → precheck → write_guard → 執行 → postcheck → 紀錄"""
        name = tc.function.name
        args = parse_tool_arguments(tc.function.arguments)
        args, unwrapped = new_tools.clean_args(args)                     # AI 多包一層的參數 (\\uXXXX、字串裡的清單) 解開
        session = self.routes.get(name)
        if session is None:
            return {"tool": name, "status": "error", "header": "這個功能現在用不了，請稍後再試"}
        started = time.perf_counter()
        refused = new_tools.not_allowed(name, self.group_id, self.user_id)   # 身分不能用：一開始就說，不要先問問題
        if refused:
            self.step(steps, f"權限檢查 {name}", started, "已阻擋")
            return {"tool": name, "status": "blocked", "header": f"[已阻擋] {refused}"}
        if table:
            bad = name_mask.check_codes(args, table)
            if bad:
                return {"tool": name, "status": "error",
                        "header": "AI 弄錯了人 (提到不在這組的人)，這次沒有執行，請再說一次"}
            args = name_mask.unmask_data(args, table)                     # 現在的 server 收名字
        self.show(f"  [AI called] {name} {args}")
        if unwrapped:
            self.show("  [整理] AI 把參數多包了一層 (中文變成 \\uXXXX 或清單變成字串)，已經解開")
        me = table["ids"].get(self.user_id) if table else None
        args, me_note = new_tools.fill_me(name, args, me)               # 「我」、沒說是誰 → 說話的人
        if me_note:
            self.show(f"  [我] {me_note}")
        stop = new_tools.stop_early(name, args, self.group_id, self.user_id)   # 例如組長反映自己：一開始就說
        if stop:
            self.step(steps, f"不用執行 {name}", started, stop)
            return {"tool": name, "status": "blocked", "header": f"[已阻擋] {stop}"}
        me_text = f"\n{me}" if me_note else ""                          # precheck 要名字出現在原話：說話的人也算有來源

        args, note = new_tools.fill_periods(name, args, user_input)       # 早上、中午… 沒說幾點：換成預設時段
        if note:
            self.show(f"  [時段] {note.strip()}")
        first = args                                                      # 回上一步時從這裡重新問
        while True:
            answers, asked = [], []

            def ask_user(question):                                       # 這一輪問過使用者幾次 (同意嗎 能不能回上一步)
                asked.append(question)
                return self.ask(question)

            def ask(question):                                            # precheck 問的：打了字再確認一次；回答「中午」也看得懂
                kind = new_tools.question_kind(name, question)            # 人名、時間…：回答「我」、「後天晚上」看得懂
                me_here = me if kind in ("name", "names") else None
                answer = new_tools.ask_checked(ask_user, new_tools.plain(question), me_here, kind)   # 「模型填」換成看得懂的話
                answers.append(answer)
                return new_tools.with_clock(answer)

            started = time.perf_counter()
            known = set(table["ids"].values()) if table else None         # 這組的名單 (沒有就讓 precheck 自己找)
            checked, issues = run_precheck(name, copy.deepcopy(first), user_input + note + me_text, ask=ask, show=self.show,
                                           known_names=known)
            self.step(steps, f"呼叫前檢查 (precheck) {name}", started,
                      "取消" if checked is None else f"修正 {len(issues)} 個欄位" if issues else "通過")
            if checked is None:
                return {"tool": name, "status": "cancelled", "header": "已取消，沒有做任何變更"}
            args, _ = new_tools.fill_periods(name, checked, " ".join([user_input, *answers]))   # 回答裡的時段也換

            started = time.perf_counter()                                 # 照抄原話的文字 (反映內容…) 對不上就問使用者
            quoted = new_tools.check_quotes(name, args, "\n".join([user_input, *answers]), ask_user)
            if quoted is None:
                self.step(steps, f"照抄檢查 {name}", started, "取消")
                return {"tool": name, "status": "cancelled", "header": "已取消，沒有做任何變更"}
            if quoted != args:
                self.step(steps, f"照抄檢查 {name}", started, "使用者重打了內容")
            args = quoted

            started = time.perf_counter()
            stop = new_tools.nothing_to_do(name, args, self.group_id, self.user_id)   # 例如換組長換成本來的組長
            if stop:
                self.step(steps, f"不用執行 {name}", started, stop)
                return {"tool": name, "status": "skipped", "header": stop}
            decision = self.guard(name, args, user_input, can_back=bool(asked))
            if decision is new_tools.GO_BACK:                             # 同意嗎 回答 b：剛才的問題全部重問
                self.step(steps, f"寫入保護 (write_guard) {name}", started, "回上一步")
                self.show("  [回上一步] 重新問一次剛才的問題")
                continue
            break
        cancelled = bool((decision.envelope or {}).get("data", {}).get("cancelled"))
        self.step(steps, f"寫入保護 (write_guard) {name}", started,
                  "通過" if decision.allowed else "取消" if cancelled else "已阻擋")
        if not decision.allowed:
            if decision.envelope:
                self.log(decision.envelope, user_input, masked, table)
            if (decision.envelope or {}).get("data", {}).get("cancelled"):
                return {"tool": name, "status": "cancelled", "header": "已取消，沒有做任何變更"}
            return {"tool": name, "status": "blocked", "header": f"[已阻擋] {new_tools.plain(decision.reason)}"}
        confirmed = new_tools.second_confirm(name, args, self.group_id, self.ask, self.user_id)   # 二次確認
        if confirmed is None:
            self.step(steps, f"二次確認 {name}", started, "取消")
            return {"tool": name, "status": "cancelled", "header": "二次確認沒有通過，已取消，沒有做任何變更"}
        if name in new_tools.SECOND_CONFIRM or name in new_tools.PICK_AGAIN:
            self.step(steps, f"二次確認 {name}", started, "通過")
        args = confirmed
        secret = None
        if name in new_tools.SECRET_TOOLS:                                # 密碼另外問 (不經過 AI、不印出來)
            secret = self.ask_password()
            if secret is None:
                return {"tool": name, "status": "cancelled", "header": "沒有輸入密碼，已取消，沒有做任何變更"}

        if self.uses_database():
            args = {**args, "_group_id": self.group_id, "_actor": self.user_id}
        if secret is not None:
            args["_secret"] = secret                                      # server 第一行就拿掉，信封、紀錄裡都不會有
        async def progress(done, total, message):                         # server 送來的進度通知 (notify.py)
            self.show(f"      [{name}] {message or done}")

        started = time.perf_counter()
        try:
            result = await session.call_tool(name, arguments=args, progress_callback=progress)
        except Exception as e:                                            # server 回錯誤 (例如名字不在這組)
            self.step(steps, f"執行 {name}", started, "失敗")
            self.usage(name, "error", started)
            return {"tool": name, "status": "error", "header": f">A< 執行失敗：{e}"}
        env = parse_envelope(result.model_dump(by_alias=True))
        self.step(steps, f"執行 {name}", started, env.get("status", ""))
        self.usage(name, env.get("status", ""), started)

        started = time.perf_counter()
        check = run_postcheck(env, user_input)
        env["warnings"] += check.warnings
        env.setdefault("meta", {})["postcheck"] = check.to_log()
        self.step(steps, "執行後檢查 (postcheck)", started, f"{len(check.warnings)} 個提醒")

        if name == "approve_pending" and env["status"] == "ok":         # 批准模式：一件一件問
            env["display"] = await self.approval_mode(env["data"].get("items") or [], steps, user_input, masked, table)
        switched = None
        new_group = (env.get("data") or {}).get("switch_group") if env["status"] == "ok" else None
        if new_group:                                                     # 換小組、建立小組：這個聊天換到那一組
            self.group_id = new_group
            switched = {"id": new_group, "name": env["data"].get("group_name") or ""}
            self.show(f"  [換小組] 接下來在「{switched['name']}」")

        summary = None
        if env["tool"] == "get_progress_report" and env["status"] == "ok":
            started = time.perf_counter()
            data = name_mask.mask_data(env, table) if table else env      # 進度資料裡的名字也換掉再給 LLM
            key = (masked, json.dumps(data.get("data"), sort_keys=True, ensure_ascii=False, default=str))
            if key in SUMMARIES:                                          # 問題和資料都一樣：用上次寫的摘要
                summary = SUMMARIES[key]
                self.step(steps, "LLM 寫進度摘要", started, "[快取] 問題和資料都沒變，用上次寫的")
            else:
                summary = await asyncio.to_thread(summarize, masked, data)
                _remember(SUMMARIES, key, summary)
                self.step(steps, "LLM 寫進度摘要", started)
            summary = name_mask.unmask(summary, table) if table else summary
            env["data"]["summary"] = summary
        if issues:
            env.setdefault("meta", {})["precheck"] = [i.to_log() for i in issues]
            env["warnings"].append(f"pre-check 修正了 {len(issues)} 個欄位")
        self.log(env, user_input, masked, table)
        found = (env.get("data") or {}).get("charts") if env["status"] == "ok" else None   # MCP 工具回傳的圖表
        return {"tool": name, "status": env["status"], "header": check.header, "display": env["display"],
                "warnings": env["warnings"], "summary": summary, "format_problems": check_envelope(env),
                "charts": found if isinstance(found, list) else [], "switch_group": switched}

    def ask_password(self):
        """問兩次新密碼 (ask_secret：畫面上不顯示)；一樣就回傳，Enter、取消或三次都不行回傳 None。密碼不給 AI、不印出來"""
        note = ""
        for _ in range(3):
            first = self.ask_secret(f"{note}[密碼] 請輸入新密碼 (至少 {account.MIN_PASSWORD} 個字；畫面上不會顯示，"
                                    f"也不會傳給 AI；直接按 Enter 取消)\n> ") or ""
            if not first.strip() or answer_words.word(first) in answer_words.CANCEL:
                return None
            if len(first) < account.MIN_PASSWORD:
                note = f"(太短了，至少 {account.MIN_PASSWORD} 個字) "
                continue
            if (self.ask_secret("[密碼] 再輸入一次確認\n> ") or "") == first:
                return first
            note = "(兩次不一樣，請重新輸入) "
        return None

    async def approval_mode(self, items: list, steps: list, user_input: str, masked: str, table) -> str:
        """
        批准模式：等批准的一件一件問 (格式跟寫入前確認一樣)。
          y → 批准；n → 問理由 (直接 Enter 沒有理由；有打字就再確認一次，跟 precheck 的確認一樣) 再退回
          沒輸入或打別的 → 暫停 (前面批准、退回的已經存了，不會變)
        回傳給使用者看的結果
        """
        if not items:
            return "沒有等你批准的，不用批改"
        session = self.routes.get("review_report")
        if session is None:
            return "批准的功能現在用不了，請稍後再試"
        done = {"approved": [], "rejected": [], "skipped": [], "failed": []}
        paused = None
        for n, item in enumerate(items, 1):
            answer = answer_words.word(self.ask(new_tools.approval_question(item, n, len(items))))
            if answer in answer_words.YES:
                approve, comment = True, "nothing"
            elif answer in answer_words.NO:
                reason = (self.ask(new_tools.REJECT_REASON) or "").strip()
                if answer_words.word(reason) in answer_words.CANCEL:
                    done["skipped"].append(item)
                    continue
                if reason:
                    reason = new_tools.confirm_typed(self.ask, reason, "退回的理由")
                    if reason is None:                                    # 理由確認時打 n：這件先不退回
                        done["skipped"].append(item)
                        continue
                approve, comment = False, reason or "nothing"
            else:
                paused = n
                break
            args = {"report": item["id"], "approve": approve, "comment": comment}
            if self.uses_database():
                args.update(_group_id=self.group_id, _actor=self.user_id)
            started = time.perf_counter()
            try:
                env = parse_envelope((await session.call_tool("review_report", arguments=args)).model_dump(by_alias=True))
            except Exception as e:
                env = {"status": "error", "display": str(e)}
            self.step(steps, f"執行 review_report {item['id']}", started, env.get("status", ""))
            self.usage("review_report", env.get("status", ""), started)
            if env.get("status") == "ok":
                self.log(env, user_input, masked, table)
                done["approved" if approve else "rejected"].append({**item, "comment": None if comment == "nothing" else comment})
            else:
                done["failed"].append({**item, "comment": env.get("display")})
        title = lambda x: f"「{x['title']}」"
        lines = [f"批准模式{'暫停了 (第 ' + str(paused) + ' 件沒有回答 y 或 n)' if paused else '結束'}"]
        if done["approved"]:
            lines.append(f"批准 {len(done['approved'])} 件：" + "、".join(title(x) for x in done["approved"]))
        if done["rejected"]:
            lines.append(f"退回 {len(done['rejected'])} 件：" + "、".join(
                title(x) + (f" (理由：{x['comment']})" if x["comment"] else "") for x in done["rejected"]))
        if done["skipped"]:
            lines.append(f"跳過 {len(done['skipped'])} 件 (沒有退回，還在等批准)：" + "、".join(title(x) for x in done["skipped"]))
        if done["failed"]:
            lines.append("沒有成功：" + "、".join(f"{title(x)} ({x['comment']})" for x in done["failed"]))
        left = len(items) - (paused - 1 if paused else len(items))
        if left:
            lines.append(f"還有 {left} 件沒處理，要繼續就再說「全部批准」")
        return "\n".join(lines)


def format_result(result: dict, text_charts: bool = True) -> str:
    """把 handle 的結果排成給人看的文字；text_charts：MCP 回傳的圖表用文字長條印出來 (終端機)"""
    lines = []
    for r in result["results"]:
        lines.append("\n" + r["header"])
        if r.get("display"):
            lines.append("\n" + r["display"])
        if text_charts:
            lines += ["\n" + charts.to_text(c) for c in r.get("charts") or [] if isinstance(c, dict)]
        lines += [f"  [warning] {w}" for w in r.get("warnings") or []]
        if r.get("summary"):
            lines.append("\n進度摘要:\n" + r["summary"])
        if r.get("format_problems"):
            lines.append("\n[格式問題] " + "；".join(r["format_problems"]))
    if result.get("llm_text"):
        lines.append(f"  [AI 原本的回答] {result['llm_text']}")
    if result.get("reply"):
        lines.append(f"\nAssistant: {result['reply']}")
    lines += [f"  [注意] {n}" for n in result.get("notes") or []]
    return "\n".join(lines)


def login_cli():
    """登入、選小組；直接按 Enter 就不登入 (回傳 None, None，server 用預設那組，也不換代號)"""
    if not database.list_users():
        print("還沒有任何帳號，請先執行 python setup_group.py 建立小組 (或 --demo 建示範資料)")
        raise SystemExit(1)
    for _ in range(3):
        login = input("帳號 (直接按 Enter 跳過登入)：").strip()
        if not login:
            return None, None
        user = account.login(login, getpass.getpass("密碼："))
        if user:
            break
        print("帳號或密碼錯誤")
    else:
        return None, None
    groups = database.list_groups() if account.is_admin(user["id"]) else database.groups_of_user(user["id"])
    if not groups:                                       # 至少要先進一個小組才能用聊天 (建小組、加組員都在網頁)
        print(f"{user['name']} 還沒有小組，要先在網頁建立小組或請組長把你加進去，才能用聊天")
        raise SystemExit(1)
    if len(groups) == 1:
        group = groups[0]
    else:
        for i, g in enumerate(groups, 1):
            print(f"  {i}. {g['name']}")
        choice = input("要用哪一組 (打數字)：").strip()
        group = groups[int(choice) - 1] if choice.isdigit() and 0 < int(choice) <= len(groups) else groups[0]
    print(f"{user['name']}，你在「{group['name']}」")
    return user["id"], group["id"]


async def main():
    user_id, group_id = login_cli()
    service = ChatService(user_id, group_id)
    async with AsyncExitStack() as stack:
        tools = await service.connect(stack)
        print("聊天助理已啟動，可用工具：" + ", ".join(tools))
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
                result = await service.handle(user_input)
                print(format_result(result))
                if result.get("switch_group"):
                    print(f"  (現在的小組：{result['switch_group']['name']})")
            except Exception as e:
                print(f"\n[Error] {e}")
    print("\nGoodbye!")


if __name__ == "__main__":
    asyncio.run(main())