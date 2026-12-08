"""
routes_auth.py  登入、註冊、登出、選小組、提醒、個人設定

  /                       lobby.html 登入 (登入後只有一組就直接進那組)
  /register               register.html 註冊 (只能註冊學生)
  /logout                 登出
  /select_group           選 / 換小組 (存進 session)
  /notifications          notifications.html 全部提醒；/notifications/<id>/read、/notifications/read_all 標記已讀
  /profile                profile.html 改密碼、我的小組
"""
from flask import Blueprint, flash, redirect, render_template, request, session, url_for

import account
import database
from web_common import is_admin, login_required, me

bp = Blueprint("auth", __name__)


@bp.route("/", methods=["GET", "POST"])
def lobby():
    if me() and request.method == "GET":
        return redirect(url_for("assignment.main"))
    if request.method == "POST":
        user = account.login(request.form.get("account", "").strip(), request.form.get("password", ""))
        if user is None:
            flash("帳號或密碼錯誤", "danger")
            return render_template("lobby.html"), 401
        session.clear()
        session.update(user_id=user["id"], account=user["account"], role=user["role"])
        view = database.preload(user["id"])                  # 先載進快取，之後讀比較快
        if len(view["groups"]) == 1:                         # 只有一組：直接進那組
            session["group_id"] = view["groups"][0]["id"]
        return redirect(url_for("assignment.main"))
    return render_template("lobby.html")


@bp.route("/register", methods=["GET", "POST"])
def register():
    if request.method == "POST":
        form = request.form
        if form.get("password") != form.get("password2"):
            flash("兩次密碼不一樣", "danger")
            return render_template("register.html", form=form)
        user = account.register(form.get("account", "").strip(), form.get("name", ""), form.get("password", ""))
        flash(f"註冊成功，帳號名 {user['account']}，請登入", "success")
        return redirect(url_for("auth.lobby"))
    return render_template("register.html", form={})


@bp.route("/logout")
def logout():
    session.clear()
    flash("已經登出", "info")
    return redirect(url_for("auth.lobby"))


@bp.route("/select_group", methods=["POST"])
@login_required
def select_group():
    gid = request.form.get("group_id", "")
    group = database.get_group(gid)
    if group is None or (account.role_of(me(), gid) is None and not is_admin()):
        flash("不能進這一組", "danger")
        return redirect(url_for("assignment.main"))
    session["group_id"] = gid
    flash(f"現在的小組：{group['name']}", "success")
    return redirect(url_for("assignment.main"))


@bp.route("/notifications")
@login_required
def notifications():
    return render_template("notifications.html", items=database.notifications_of(me(), limit=100))


@bp.route("/notifications/<nid>/read", methods=["POST"])
@login_required
def read_one(nid):
    database.mark_read(nid, me())
    return redirect(request.referrer or url_for("auth.notifications"))


@bp.route("/notifications/read_all", methods=["POST"])
@login_required
def read_all():
    for n in database.unread_notifications(me()):
        database.mark_read(n["id"], me())
    return redirect(url_for("auth.notifications"))


@bp.route("/profile", methods=["GET", "POST"])
@login_required
def profile():
    if request.method == "POST":
        if request.form.get("new_password") != request.form.get("new_password2"):
            flash("兩次新密碼不一樣", "danger")
        else:
            account.change_password(me(), request.form.get("old_password", ""), request.form.get("new_password", ""))
            flash("密碼已經改好了", "success")
        return redirect(url_for("auth.profile"))
    user = account.public_user(database.get_user(me()))
    return render_template("profile.html", user=user, groups=database.groups_of_user(me()))
