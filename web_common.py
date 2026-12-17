"""
web_common.py  網頁共用的東西 (每個 routes_*.py 都 import 這個)

  login_required / group_required / admin_required   擋沒登入、沒選小組、不是管理員的人 (改網址也進不去)
  me() / my_group()                                  session 裡的使用者 ID、現在的小組 ID
  csrf_token() / check_csrf()                        每個表單帶一個隨機碼，防止別的網站偷送表單
  people_of_group(group_id)                          這組的人 (給選單、勾選用)，名字顯示「帳號名 (姓名)」
  back(default)                                      回上一頁 (送出表單後用)

session 存的東西：user_id、account、role (student / teacher / admin)、group_id (現在選的小組)
"""
import secrets
from functools import wraps

from flask import abort, flash, redirect, request, session, url_for

import account
import database


def me() -> str:
    return session.get("user_id")


def my_group() -> str:
    return session.get("group_id")


def is_admin() -> bool:
    return session.get("role") == "admin"


def login_required(view):
    """沒登入就導回登入頁"""
    @wraps(view)
    def wrapper(*args, **kwargs):
        if not me() or database.get_user(me()) is None:
            session.clear()
            flash("請先登入", "warning")
            return redirect(url_for("auth.lobby"))
        return view(*args, **kwargs)
    return wrapper


def group_required(view):
    """要先選小組；session 裡的小組不是自己的 (例如改了 cookie) 回 403 (管理員例外)"""
    @wraps(view)
    @login_required
    def wrapper(*args, **kwargs):
        gid = my_group()
        if not gid or database.get_group(gid) is None:
            session.pop("group_id", None)
            flash("請先選小組", "warning")
            return redirect(url_for("assignment.main"))
        if account.role_of(me(), gid) is None and not is_admin():
            session.pop("group_id", None)
            abort(403)
        return view(*args, **kwargs)
    return wrapper


def admin_required(view):
    @wraps(view)
    @login_required
    def wrapper(*args, **kwargs):
        if not is_admin():
            abort(403)
        return view(*args, **kwargs)
    return wrapper


def csrf_token() -> str:
    """這個 session 的隨機碼 (表單裡放 <input type="hidden" name="csrf" value="{{ csrf_token() }}">)"""
    if "csrf" not in session:
        session["csrf"] = secrets.token_hex(16)
    return session["csrf"]


def check_csrf():
    """POST 都要帶對的隨機碼 (表單的 csrf 欄位，或 fetch 的 X-CSRF 標頭)，不對就 400"""
    sent = request.form.get("csrf") or request.headers.get("X-CSRF")
    if not sent or sent != session.get("csrf"):
        abort(400, "表單過期或來源不對，請重新整理再送一次")


def people_of_group(group_id: str) -> list:
    """這組的人：[{id, account, name, label, role}]，組長、組員、教授的順序"""
    group = database.get_group(group_id)
    if group is None:
        return []
    order = [group["leader"]] + [u for u in group["members"] if u != group["leader"]] + group.get("faculty", [])
    result = []
    for uid in dict.fromkeys(order):
        user = database.get_user(uid) or {}
        result.append({"id": uid, "account": user.get("account"), "name": user.get("name"),
                       "label": account.display_name(uid), "role": account.role_of(uid, group_id)})
    return result


def ids_from_accounts(accounts) -> list:
    """帳號名清單 → ID 清單 (網址、表單用帳號名，程式用 ID)；找不到的帳號丟錯誤"""
    result = []
    for login in accounts:
        login = (login or "").strip()
        if not login:
            continue
        user = database.find_user_by_account(login)
        if user is None:
            raise database.DataError(f"找不到帳號 {login}", 404)
        result.append(user["id"])
    return result


def back(default: str = None):
    """回上一頁；沒有上一頁就到 default (預設主頁)"""
    return redirect(request.referrer or default or url_for("assignment.main"))
