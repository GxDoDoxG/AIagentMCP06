"""
routes_mcp.py  聊天頁 (mcp.html)：網頁和 chat_service 之間的橋

  /mcp          mcp.html 對話框 + 下面的 console
  /mcp/send     送出一句話 (背景開始跑，馬上回傳)
  /mcp/poll     前端每 0.5 秒問一次：新的 console 行、中途的問題、最後的結果
  /mcp/answer   回答中途的問題 (precheck 問幾點、寫入前問 y、換組長再選一次…)

做法 (輪詢，不用裝套件)：
  MCP 連線：第一次用聊天時開一個背景執行緒 (自己的 asyncio 迴圈)，連上全部 server 一次，大家共用
            (server 每次呼叫都看參數裡的 _actor、_group_id，所以不同使用者可以共用同一組連線)
  每一句：開一個執行緒跑 ChatService.handle；ask() 會停在那個執行緒等回答，不會卡住其他人
          (呼叫工具時透過 _Proxy 交給共用連線的迴圈去做)
  ask 最多等 ANSWER_TIMEOUT 秒，逾時當作「取消」；同一個人一次只能跑一句
  每個問題有編號 (asked)：同一句話連問兩次 (例如打錯了再問一次) 網頁也看得出是新的問題
"""
import asyncio
import threading
import time
from contextlib import AsyncExitStack

from flask import Blueprint, jsonify, render_template, request

import account
import answer_words
import charts
from web_common import group_required, me, my_group

bp = Blueprint("mcp", __name__)
ANSWER_TIMEOUT = 300


class _Connections:
    """共用的 MCP 連線 (背景執行緒裡的 asyncio 迴圈)"""

    def __init__(self):
        self.lock = threading.Lock()
        self.loop = None
        self.routes, self.llm_tools, self.has_assign, self.error = {}, [], False, None

    def start(self):
        with self.lock:
            if self.loop is not None:
                return
            ready = threading.Event()
            self.loop = asyncio.new_event_loop()
            threading.Thread(target=self._run, args=(ready,), daemon=True).start()
            ready.wait(60)

    def _run(self, ready):
        asyncio.set_event_loop(self.loop)

        async def connect():
            self.stack = AsyncExitStack()
            try:
                import new_tools
                from mcp_router import connect_mcp_servers
                new_tools.register()
                self.routes, self.llm_tools, self.has_assign = await connect_mcp_servers(self.stack)
            except Exception as e:                       # 例如 .env 沒有 Cloudflare 金鑰
                self.error = f"聊天還不能用：{e}"
            ready.set()
        self.loop.run_until_complete(connect())
        self.loop.run_forever()


class _Proxy:
    """在別的執行緒呼叫共用連線的 call_tool (交給連線的迴圈去做，等它做完)"""

    def __init__(self, session, loop):
        self.session, self.loop = session, loop

    async def call_tool(self, *args, **kwargs):
        future = asyncio.run_coroutine_threadsafe(self.session.call_tool(*args, **kwargs), self.loop)
        return await asyncio.wrap_future(future)


class _Job:
    """一個使用者正在跑的那一句"""

    def __init__(self):
        self.console, self.question, self.answer = [], None, None
        self.asked = 0                                   # 第幾個問題 (網頁用來分辨是不是新的問題)
        self.answered = threading.Event()
        self.result, self.running = None, True

    def ask(self, question: str) -> str:
        self.answered.clear()                            # 先清掉再放問題，回答得很快也不會被清掉
        self.answer, self.asked = None, self.asked + 1
        self.question = question
        got = self.answered.wait(ANSWER_TIMEOUT)
        self.question = None
        return self.answer if got and self.answer is not None else answer_words.CANCEL_TEXT


CONNECTIONS = _Connections()
JOBS = {}                                                # user_id → _Job


def _run_job(job: _Job, user_id: str, group_id: str, message: str):
    try:
        import chat_service
        svc = chat_service.ChatService(user_id, group_id, show=job.console.append, ask=job.ask, web=True)
        svc.routes = {name: _Proxy(s, CONNECTIONS.loop) for name, s in CONNECTIONS.routes.items()}
        svc.llm_tools, svc.has_assign = CONNECTIONS.llm_tools, CONNECTIONS.has_assign
        result = asyncio.run(svc.handle(message))
        found = [c for r in result.get("results", []) for c in r.get("charts") or [] if isinstance(c, dict)]
        job.result = {"text": chat_service.format_result(result, text_charts=False).strip(),   # 圖表交給網頁畫
                      "reply": result.get("reply", ""),
                      "charts": [{**c, "text": charts.to_text(c)} for c in found]}   # text：Chart.js 載不到時改顯示文字長條
    except Exception as e:
        job.result = {"text": f">A< 發生錯誤：{e}", "reply": ""}
    finally:
        job.running = False


@bp.route("/mcp")
@group_required
def chat():
    warning = None if account.has_faculty(my_group()) else "這組還沒有指導教授，請先到組員頁加入教授才能用聊天"
    return render_template("mcp.html", warning=warning)


@bp.route("/mcp/send", methods=["POST"])
@group_required
def send():
    message = (request.get_json(silent=True) or {}).get("message", "").strip()
    if not message:
        return jsonify({"error": "請輸入內容"}), 400
    job = JOBS.get(me())
    if job and job.running:
        return jsonify({"error": "上一句還在處理"}), 409
    CONNECTIONS.start()
    if CONNECTIONS.error:
        return jsonify({"error": CONNECTIONS.error}), 503
    job = JOBS[me()] = _Job()
    threading.Thread(target=_run_job, args=(job, me(), my_group(), message), daemon=True).start()
    return jsonify({"started": True, "time": time.time()})


@bp.route("/mcp/poll")
@group_required
def poll():
    job = JOBS.get(me())
    if job is None:
        return jsonify({"console": [], "question": None, "result": None, "running": False})
    since = int(request.args.get("since") or 0)
    return jsonify({"console": job.console[since:], "next": len(job.console), "question": job.question, "qid": job.asked,
                    "result": job.result, "running": job.running})


@bp.route("/mcp/answer", methods=["POST"])
@group_required
def answer():
    job = JOBS.get(me())
    if job is None or job.question is None:
        return jsonify({"error": "現在沒有問題要回答"}), 400
    job.answer = str((request.get_json(silent=True) or {}).get("answer", ""))
    job.question = None                                  # 回答了就收起來，下一次 poll 不會再顯示舊的問題
    job.answered.set()
    return jsonify({"ok": True})