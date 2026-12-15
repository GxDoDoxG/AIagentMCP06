"""
admin_server.py  管理員 Agent 的 MCP Server (新，只有管理員能用)

工具：
  reset_password   幫任何人重設密碼          「幫 demo03 重設密碼」
  create_account   建立帳號 (老師、管理員、學生) 「幫我建一個老師帳號 wang01，名字王老師」
  view_settings    看系統設定                 「現在的設定是什麼」
  admin_settings   改系統設定 (問 API 頁開放給誰) 「問 API 頁改成只有管理員能用」
  usage_report     使用紀錄 (可以篩帳號、日期、工具) 「這禮拜大家用了哪些功能」

密碼不會經過 AI：AI 只填帳號；chat_service 在使用者同意、二次確認之後，另外問密碼 (畫面上是 ***，不會印出來、不會記錄)，
再放在參數的 _secret 送過來，這裡第一行就拿出來 (信封、紀錄裡都不會有)。
權限：每個工具都先檢查是不是管理員 (new_tools.not_allowed 在 chat_service 也會先擋)。
"""
from collections import Counter

import account
import charts
import database
import notify
import state_store
from common import make_envelope, none_if_missing, parse_bool
from mcp_stdio import run

AGENT = "admin"
ROLE_NAMES = {"teacher": "老師", "admin": "管理員", "student": "學生"}
SETTING_NAMES = {"api_qa_open": ("問 API 頁", {True: "所有人都能用", False: "只有管理員能用"})}
USAGE_LINES = 20                                          # 使用紀錄最多列幾筆

TOOLS = [
    {"name": "reset_password",
     "description": "Admin only: reset someone's password. Never put the password in the arguments; "
                    "the system asks for it separately.",
     "inputSchema": {"type": "object", "properties": {
         "account": {"type": "string", "description": "The account (or name) whose password to reset, exactly as written"}},
         "required": ["account"]}},
    {"name": "create_account",
     "description": "Admin only: create a new account (teacher, admin or student). Never put the password in the "
                    "arguments; the system asks for it separately.",
     "inputSchema": {"type": "object", "properties": {
         "account": {"type": "string", "description": "New account name (English letters, digits, _), exactly as written"},
         "name": {"type": "string", "description": "The person's name, exactly as written"},
         "role": {"type": "string", "enum": ["teacher", "admin", "student"]}},
         "required": ["account", "name", "role"]}},
    {"name": "view_settings",
     "description": "Admin only: show the system settings.",
     "inputSchema": {"type": "object", "properties": {}, "required": []}},
    {"name": "admin_settings",
     "description": "Admin only: change a system setting. api_qa_open: true = everyone can use the API Q&A page, "
                    "false = only admins.",
     "inputSchema": {"type": "object", "properties": {
         "api_qa_open": {"type": "boolean"}},
         "required": ["api_qa_open"]}},
    {"name": "usage_report",
     "description": "Admin only: show the usage log (who used which tool, when), optionally for one account, "
                    "a date range, or one tool.",
     "inputSchema": {"type": "object", "properties": {
         "account": {"type": "string", "description": "Only this account, or \"nothing\""},
         "since": {"type": "string", "description": "From YYYY-MM-DD, or \"nothing\""},
         "until": {"type": "string", "description": "Until YYYY-MM-DD (inclusive), or \"nothing\""},
         "tool": {"type": "string", "description": "Only tools whose name contains this, or \"nothing\""}},
         "required": []}},
]


def _admin() -> str:
    """要是管理員才能用"""
    user = state_store.actor()
    if user is None or not account.is_admin(user):
        raise account.NotAllowed("只有管理員可以用")
    return user


def _user(value) -> dict:
    """帳號名或名字 → 使用者 (名字要剛好一個人)"""
    value = str(none_if_missing(value) or "").strip()
    user = database.find_user_by_account(value)
    if user is None:
        same = database.find_users_by_name(value)
        if len(same) > 1:
            raise database.DataError(f"有 {len(same)} 個人叫 {value}，請說帳號名")
        user = same[0] if same else None
    if user is None:
        raise database.DataError(f"找不到帳號 {value}")
    return user


def reset_password(args: dict) -> dict:
    secret = args.pop("_secret", None)                    # 先拿出來，信封和紀錄裡都不會有
    _admin()
    user = _user(args.get("account"))
    if not secret:
        return make_envelope(AGENT, "reset_password", status="needs_clarification",
                             display="沒有收到新密碼，這次沒有改", arguments=args)
    notify.progress("檢查密碼長度，存新的密碼 (只存雜湊)")
    account._check_password(secret)
    database.update_user(user["id"], password_hash=account.hash_password(secret))
    return make_envelope(AGENT, "reset_password", data={"account": user["account"]},
                         display=f"已重設 {account.display_name(user['id'])} 的密碼\n請用安全的方式告訴本人，並請他登入後自己再改一次",
                         input_summary=f"重設密碼 {user['account']}", arguments=args)


def create_account(args: dict) -> dict:
    secret = args.pop("_secret", None)
    _admin()
    role = str(args.get("role") or "").strip()
    if role not in ROLE_NAMES:
        return make_envelope(AGENT, "create_account", status="needs_clarification",
                             display="要建立老師、管理員還是學生帳號？", arguments=args)
    login, name = str(args.get("account") or "").strip(), str(args.get("name") or "").strip()
    if database.find_user_by_account(login):
        raise database.DataError(f"帳號 {login} 已經有人用了")
    if not secret:
        return make_envelope(AGENT, "create_account", status="needs_clarification",
                             display="沒有收到密碼，這次沒有建立", arguments=args)
    notify.progress("檢查帳號格式和密碼，建立帳號")
    user = account.register(login, name, secret) if role == "student" else account.create_staff(login, name, secret, role)
    return make_envelope(AGENT, "create_account", data={"user": user},
                         display=f"已建立{ROLE_NAMES[role]}帳號：{user['account']} ({user['name']})\n請用安全的方式把密碼告訴本人",
                         input_summary=f"建立{ROLE_NAMES[role]}帳號", arguments=args)


def _settings_lines() -> list:
    lines = []
    for key, (label, values) in SETTING_NAMES.items():
        lines.append(f"{label}：{values[bool(database.get_setting(key))]}")
    return lines


def view_settings(args: dict) -> dict:
    _admin()
    return make_envelope(AGENT, "view_settings", data={k: database.get_setting(k) for k in SETTING_NAMES},
                         display="現在的設定：\n" + "\n".join(f"  {x}" for x in _settings_lines()),
                         input_summary="看設定", arguments=args)


def admin_settings(args: dict) -> dict:
    _admin()
    if none_if_missing(args.get("api_qa_open")) is None:
        return make_envelope(AGENT, "admin_settings", status="needs_clarification",
                             display="要改成什麼？(問 API 頁：所有人都能用 / 只有管理員能用)\n現在：" + "；".join(_settings_lines()),
                             arguments=args)
    value = parse_bool(args.get("api_qa_open"))
    before = bool(database.get_setting("api_qa_open"))
    notify.progress("存設定")
    database.set_setting("api_qa_open", value)
    label, values = SETTING_NAMES["api_qa_open"]
    text = f"{label}：{values[before]} → {values[value]}" if before != value else f"{label}本來就是「{values[value]}」，沒有變"
    return make_envelope(AGENT, "admin_settings", data={"api_qa_open": value}, display=text,
                         input_summary="改設定", arguments=args)


def usage_report(args: dict) -> dict:
    _admin()
    who = none_if_missing(args.get("account"))
    user = _user(who) if who else None
    since, until = none_if_missing(args.get("since")), none_if_missing(args.get("until"))
    tool = none_if_missing(args.get("tool"))
    notify.progress("讀使用紀錄")
    rows = database.query_usage(user_id=user["id"] if user else None, since=since)
    if until:
        rows = [r for r in rows if r.get("time", "")[:10] <= str(until)[:10]]
    if tool:
        rows = [r for r in rows if str(tool) in str(r.get("tool"))]
    by_tool = Counter(r.get("tool") for r in rows)
    by_user = Counter(r.get("user_id") for r in rows)
    errors = sum(r.get("status") not in ("ok", None) for r in rows)
    scope = "、".join(x for x in [account.display_name(user["id"]) if user else "", f"從 {since}" if since else "",
                                  f"到 {until}" if until else "", f"工具含「{tool}」" if tool else ""] if x) or "全部"
    lines = [f"使用紀錄 ({scope})：{len(rows)} 次，其中沒有成功的 {errors} 次", "-" * 40,
             "最常用的工具：" + ("、".join(f"{t} {n} 次" for t, n in by_tool.most_common(8)) or "(沒有)"),
             "最常用的人：" + ("、".join(f"{account.display_name(u)} {n} 次" for u, n in by_user.most_common(5)) or "(沒有)"),
             "", f"最近 {min(len(rows), USAGE_LINES)} 筆："]
    lines += [f"{r.get('time')} | {account.display_name(r.get('user_id'))} | {r.get('tool')} | {r.get('status')}"
              + (f" | {r['duration_ms']} ms" if r.get("duration_ms") is not None else "")
              for r in rows[-USAGE_LINES:]] or ["(沒有紀錄)"]
    top = by_tool.most_common(10)
    found = [charts.bar("各工具用了幾次", [t for t, _ in top], [n for _, n in top], "次")] if top else []
    return make_envelope(AGENT, "usage_report", data={"total": len(rows), "errors": errors, "charts": found},
                         display="\n".join(lines + ["-" * 40]), input_summary="看使用紀錄", arguments=args)


HANDLERS = {"reset_password": reset_password, "create_account": create_account, "view_settings": view_settings,
            "admin_settings": admin_settings, "usage_report": usage_report}

if __name__ == "__main__":
    run(AGENT, "admin-agent", TOOLS, HANDLERS)
