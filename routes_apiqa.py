"""
routes_apiqa.py  問 API 頁 (api_qa.html)：在網頁上問「這是怎麼做到的」，不用開終端機

  /api_qa           api_qa.html 輸入問題、AI 回答或關鍵字找、下面的 console
  /api_qa/ask       用 AI 回答 (api_qa_client 的 ApiQA：選 .py → 選 API → 印中文說明 → 總結關係)，背景跑
  /api_qa/poll      前端每 0.5 秒問一次：新的 console 行、結果
  /api_qa/search    關鍵字找 (不用 AI、不用金鑰)：列出相關的 API，最相關的印出中文詳細說明

誰可以用：管理員在管理頁開關 (database 的 setting「api_qa_open」)
  開：登入的人都可以用 (不用選小組)；關：只有管理員
做法跟聊天頁一樣：api_qa_server 只連一次大家共用 (背景執行緒的 asyncio 迴圈)，每個問題在自己的執行緒跑
"""
import asyncio
import sys
import threading
from contextlib import AsyncExitStack
from pathlib import Path

from flask import Blueprint, abort, jsonify, render_template, request

import database
from routes_mcp import _Job, _Proxy
from web_common import is_admin, login_required, me

bp = Blueprint("apiqa", __name__)
SERVER = Path(__file__).with_name("api_qa_server.py")


def can_use() -> bool:
    """管理員一定可以；其他人要管理員有開 (api_qa_open)"""
    return is_admin() or bool(database.get_setting("api_qa_open", True))


def _require():
    if not can_use():
        abort(403, "管理員目前只開放管理員使用「問 API」")


class _QaConnection:
    """共用的 api_qa_server 連線 (背景執行緒裡的 asyncio 迴圈)"""

    def __init__(self):
        self.lock = threading.Lock()
        self.loop, self.session, self.error = None, None, None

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
            from mcp import ClientSession, StdioServerParameters
            from mcp.client.stdio import stdio_client
            self.stack = AsyncExitStack()
            try:
                params = StdioServerParameters(command=sys.executable, args=[str(SERVER)])
                read, write = await self.stack.enter_async_context(stdio_client(params))
                self.session = await self.stack.enter_async_context(ClientSession(read, write))
                await self.session.initialize()
            except Exception as e:
                self.error = f"問 API 還不能用：{e}"
            ready.set()
        self.loop.run_until_complete(connect())
        self.loop.run_forever()


CONNECTION = _QaConnection()
JOBS = {}                                                # user_id → _Job


def _run_job(job: _Job, question: str):
    try:
        import api_qa_client
        llm = api_qa_client.make_llm()
        qa = api_qa_client.ApiQA(_Proxy(CONNECTION.session, CONNECTION.loop), llm, show=job.console.append)
        result = asyncio.run(qa.ask(question))
        job.result = {"text": api_qa_client.format_result(result).strip()}
    except BaseException as e:                            # make_llm 沒有金鑰時是 SystemExit
        job.result = {"text": f">A< 沒辦法回答：{e}\n(可以先用「關鍵字找」，不用 AI)"}
    finally:
        job.running = False


@bp.route("/api_qa")
@login_required
def page():
    _require()
    return render_template("api_qa.html", is_open=database.get_setting("api_qa_open", True))


@bp.route("/api_qa/ask", methods=["POST"])
@login_required
def ask():
    _require()
    question = (request.get_json(silent=True) or {}).get("question", "").strip()
    if not question:
        return jsonify({"error": "請輸入問題"}), 400
    job = JOBS.get(me())
    if job and job.running:
        return jsonify({"error": "上一個問題還在處理"}), 409
    CONNECTION.start()
    if CONNECTION.error:
        return jsonify({"error": CONNECTION.error}), 503
    job = JOBS[me()] = _Job()
    threading.Thread(target=_run_job, args=(job, question), daemon=True).start()
    return jsonify({"started": True})


@bp.route("/api_qa/poll")
@login_required
def poll():
    _require()
    job = JOBS.get(me())
    if job is None:
        return jsonify({"console": [], "result": None, "running": False})
    since = int(request.args.get("since") or 0)
    return jsonify({"console": job.console[since:], "next": len(job.console), "result": job.result,
                    "running": job.running})


@bp.route("/api_qa/search", methods=["POST"])
@login_required
def search():
    """關鍵字找 (不用 AI)：跟 python api_qa_server.py 關鍵字 一樣"""
    _require()
    query = (request.get_json(silent=True) or {}).get("question", "").strip()
    if not query:
        return jsonify({"error": "請輸入要找的字"}), 400
    import api_qa_server as qa
    r = qa.search_api(query)
    lines = [qa.display_search(query, r)]
    if r["matches"]:
        top = r["matches"][0]
        api = qa.get_api([top["name"]], top["module"])["apis"][0]
        sources = qa.get_source([top["name"]], top["module"], include_code=False)
        lines += [f"\n最相關的是 {top['name']}：\n", qa.display_lesson(api, (sources["sources"] or [None])[0])]
    return jsonify({"text": "\n".join(lines)})