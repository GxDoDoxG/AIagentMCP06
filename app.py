"""
app.py  網頁 (Flask) 的入口：設定 session、掛上路由、共用的錯誤處理和紀錄

啟動：python app.py   → 打開 http://127.0.0.1:5000
檔案：網頁的 .html 放 html/，CSS、JS 放 static/css/、static/js/
.env 要有 FLASK_SECRET_KEY (隨便一長串字，不要放進 git)；沒有的話每次啟動會換一個 (大家都要重新登入)

路由檔：
  routes_auth.py        登入、註冊、登出、選小組、提醒、個人設定
  routes_group.py       建立小組、小組頁 (公告、會議紀錄、貢獻度)、組員管理
  routes_assignment.py  日曆、那天的事、新增修改刪除、交成果、批准、找空閒時間
  routes_judgement.py   衝突和反映
  routes_mcp.py         聊天
  routes_admin.py       管理員 (帳號、使用紀錄、系統設定)
  routes_apiqa.py       問 API (管理員可以開關：開了大家都能用，關了只有管理員)
網頁只呼叫 account、schedule、reports、complaints、reminders、database 的 API，不自己開 JSON 檔。
每次請求都記到使用紀錄 (database.log_usage)：誰、哪個網址、成功沒、花多久。
"""
import os
import secrets
import time
from pathlib import Path

from flask import Flask, flash, g, render_template, request
from jinja2 import ChoiceLoader, FileSystemLoader

import account
import database
import web_common


def _load_env():
    try:
        from common import load_project_env
        load_project_env()
    except ImportError:                                  # 沒裝 python-dotenv：直接用系統的環境變數
        pass


def create_app() -> Flask:
    _load_env()
    app = Flask(__name__)
    here = Path(__file__).parent                         # 網頁的 .html 放 html/ 或 templates/ 都可以 (先找 html/)
    app.jinja_loader = ChoiceLoader([FileSystemLoader(str(here / "html")), FileSystemLoader(str(here / "templates"))])
    app.secret_key = os.getenv("FLASK_SECRET_KEY") or secrets.token_hex(32)
    if not os.getenv("FLASK_SECRET_KEY"):
        print("[提醒] .env 沒有 FLASK_SECRET_KEY，這次先用隨機的 (重新啟動後大家要重新登入)")
    app.config.update(SESSION_COOKIE_HTTPONLY=True, SESSION_COOKIE_SAMESITE="Lax")

    from routes_admin import bp as admin_bp
    from routes_apiqa import bp as apiqa_bp
    from routes_assignment import bp as assignment_bp
    from routes_auth import bp as auth_bp
    from routes_group import bp as group_bp
    from routes_judgement import bp as judgement_bp
    from routes_mcp import bp as mcp_bp
    for bp in (auth_bp, group_bp, assignment_bp, judgement_bp, mcp_bp, admin_bp, apiqa_bp):
        app.register_blueprint(bp)

    @app.before_request
    def start():
        g.started = time.perf_counter()
        if request.method == "POST":
            web_common.check_csrf()

    @app.after_request
    def log(response):
        if request.endpoint not in (None, "static", "mcp.poll", "apiqa.poll") and web_common.me():   # 每 0.5 秒的輪詢不記
            ms = int((time.perf_counter() - g.get("started", time.perf_counter())) * 1000)
            database.log_usage(web_common.me(), f"web:{request.method} {request.path}",
                               "ok" if response.status_code < 400 else str(response.status_code), ms,
                               web_common.my_group())
        return response

    @app.errorhandler(database.DataError)
    def data_error(e):
        """規則不符 (含沒權限)：顯示訊息再回上一頁；JSON 的請求回 JSON"""
        if request.path.startswith(("/api/", "/mcp/")):
            return {"error": str(e)}, getattr(e, "status", 400)
        flash(str(e), "danger")
        return web_common.back()

    @app.errorhandler(400)
    @app.errorhandler(403)
    @app.errorhandler(404)
    def http_error(e):
        messages = {400: "請求有問題", 403: "沒有權限看這一頁", 404: "找不到這一頁"}
        custom = e.description if e.description != type(e).description else None   # abort(403, "原因") 帶的原因
        return render_template("error.html", code=e.code, message=custom or messages[e.code]), e.code

    @app.context_processor
    def shared():
        """每一頁都拿得到的東西"""
        uid, gid = web_common.me(), web_common.my_group()
        group = database.get_group(gid) if gid else None
        groups = []
        if uid:
            groups = database.list_groups() if web_common.is_admin() else database.groups_of_user(uid)
        return {"csrf_token": web_common.csrf_token, "name": account.display_name,
                "unread": len(database.unread_notifications(uid)) if uid else 0,
                "current_group": group, "my_groups": groups, "my_role": account.role_of(uid, gid) if gid else None,
                "is_admin": web_common.is_admin(), "api_qa_open": database.get_setting("api_qa_open", True)}

    @app.route("/favicon.ico")
    def favicon():
        return "", 204

    return app


app = create_app()

if __name__ == "__main__":
    app.run(debug=os.getenv("FLASK_DEBUG") == "1", threaded=True)