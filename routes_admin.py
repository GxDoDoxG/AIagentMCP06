"""
routes_admin.py  管理員 (demo 時由管理員介紹、操作)

  /admin          admin.html 帳號列表、全部小組 (可以用組名查)
  /admin/staff    建老師或管理員帳號
  /admin/usage    使用紀錄：可以篩選帳號、動作、日期
  /admin/settings 系統設定：「問 API」要不要開放給所有人 (關掉只有管理員能用)

管理員選了某組 (主頁的選組) 就跟組員一樣操作，所有權限都有，但不算組員、不算貢獻度。
"""
from flask import Blueprint, flash, redirect, render_template, request, url_for

import account
import database
from web_common import admin_required

bp = Blueprint("admin", __name__)


@bp.route("/admin")
@admin_required
def admin():
    q = (request.args.get("q") or "").strip()
    groups = database.find_groups(q) if q else database.list_groups()
    return render_template("admin.html", users=database.list_users(), groups=[database.get_group(g["id"]) for g in groups],
                           q=q, api_qa_open=database.get_setting("api_qa_open", True))


@bp.route("/admin/settings", methods=["POST"])
@admin_required
def settings():
    is_open = request.form.get("api_qa_open") == "1"
    database.set_setting("api_qa_open", is_open)
    flash("「問 API」現在" + ("所有人都能用" if is_open else "只有管理員能用"), "success")
    return redirect(url_for("admin.admin"))


@bp.route("/admin/staff", methods=["POST"])
@admin_required
def staff():
    form = request.form
    user = account.create_staff(form.get("account", "").strip(), form.get("name", ""), form.get("password", ""),
                                form.get("role", "teacher"))
    flash(f"已建立 {account.display_name(user['id'])}", "success")
    return redirect(url_for("admin.admin"))


@bp.route("/admin/usage")
@admin_required
def usage():
    who = (request.args.get("account") or "").strip()
    user = database.find_user_by_account(who) if who else None
    if who and user is None:
        flash(f"找不到帳號 {who}", "warning")
    rows = database.query_usage(user_id=user["id"] if user else None, since=request.args.get("since") or None)
    action = (request.args.get("action") or "").strip()
    if action:
        rows = [r for r in rows if action in str(r.get("tool"))]
    until = request.args.get("until")
    if until:
        rows = [r for r in rows if r.get("time", "")[:10] <= until]
    rows = list(reversed(rows))[:500]
    return render_template("admin.html", usage=rows, users=None, groups=None, filters=request.args)