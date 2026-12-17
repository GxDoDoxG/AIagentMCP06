"""
group_server.py  小組 Agent 的 MCP Server (新)

工具：
  change_leader        換組長           「把組長換成小華」
  post_announcement    發布公告         「發公告：明天早上九點交簡報」
  list_announcements   看最近的公告     「最近有什麼公告」
  delete_announcement  刪公告           「刪掉剛剛那則公告」
  add_member           組長用帳號加組員 「把 demo05 加進來」(只有組長)
  remove_member        移出組員         「把小美移出小組」(組長、教授；不能移自己)
  switch_group         換到我參加的另一組「切到期末專題那組」(網頁的 session 也會換)
  create_group         建立新小組       「幫我建一個小組叫期末專題，指導教授王老師」(學生；建好會切過去)
加組員、移出組員、換小組、建小組都要二次確認 (new_tools.second_confirm)。

權限 (account.change_leader)：組長、教授、管理員；新組長要是這組的組員。
換組長要二次確認：寫入保護按 y 之後，chat_service 會再列出組員清單讓使用者選一次 (new_tools.second_confirm)，
選的那個才會傳到這裡 (new_leader 是帳號名)。
"""
import account
import database
import notify
import result_cache
import state_store
from common import error_envelope, make_envelope, none_if_missing, split_names
from mcp_stdio import run

AGENT = "group"

TOOLS = [
    {"name": "change_leader",
     "description": "Change the group leader to another member (leader, teacher or admin only). "
                    "The user will be asked to confirm twice.",
     "inputSchema": {"type": "object", "properties": {
         "new_leader": {"type": "string", "description": "The new leader, exactly as written"}},
         "required": ["new_leader"]}},
    {"name": "post_announcement",
     "description": "Post an announcement to the whole group (公告).",
     "inputSchema": {"type": "object", "properties": {
         "text": {"type": "string", "description": "Announcement text, copied exactly from the user"}},
         "required": ["text"]}},
    {"name": "list_announcements",
     "description": "Show the group's recent announcements.",
     "inputSchema": {"type": "object", "properties": {
         "limit": {"type": "integer", "description": "How many (default 10)"}}, "required": []}},
    {"name": "delete_announcement",
     "description": "Delete an announcement (by id like p003, or words in it).",
     "inputSchema": {"type": "object", "properties": {
         "announcement": {"type": "string", "description": "Announcement id or words copied from the user"}},
         "required": ["announcement"]}},
    {"name": "add_member",
     "description": "Add a student to this group by their account (leader only).",
     "inputSchema": {"type": "object", "properties": {
         "account": {"type": "string", "description": "The student's account (or name), exactly as written"}},
         "required": ["account"]}},
    {"name": "remove_member",
     "description": "Remove a member from this group (leader or teacher).",
     "inputSchema": {"type": "object", "properties": {
         "member": {"type": "string", "description": "The member, exactly as written"}},
         "required": ["member"]}},
    {"name": "switch_group",
     "description": "Switch to another group the user belongs to.",
     "inputSchema": {"type": "object", "properties": {
         "group": {"type": "string", "description": "Group name copied from the user, or \"nothing\""}},
         "required": ["group"]}},
    {"name": "create_group",
     "description": "Create a new group (student becomes leader); needs at least one teacher.",
     "inputSchema": {"type": "object", "properties": {
         "name": {"type": "string", "description": "Group name copied from the user"},
         "goal": {"type": "string", "description": "Goal copied from the user, or \"nothing\""},
         "members": {"type": "array", "items": {"type": "string"}, "description": "Other students' accounts or names"},
         "faculty": {"type": "array", "items": {"type": "string"}, "description": "Teachers' accounts or names"}},
         "required": ["name", "faculty"]}},
]


def _member(group_id: str, value: str) -> str:
    """帳號名或名字 → 這組的人的 ID (二次確認後傳來的是帳號名)"""
    user = database.find_user_by_account(value)
    if user and user["id"] in database.get_group(group_id)["members"]:
        return user["id"]
    return state_store.member_id(group_id, value)


def change_leader(args: dict) -> dict:
    user = state_store.actor()
    if user is None:
        raise database.DataError("要先登入才能換組長")
    group_id = state_store.current_group()
    value = none_if_missing(args.get("new_leader"))
    if value is None:
        return make_envelope(AGENT, "change_leader", status="needs_clarification", display="要換成誰當組長？",
                             arguments=args)
    notify.progress("找出新組長，檢查權限")
    new_leader = _member(group_id, value)
    old = database.get_group(group_id)["leader"]
    if new_leader == old:
        return make_envelope(AGENT, "change_leader", status="needs_clarification",
                             display=f"{account.display_name(old)} 本來就是組長", arguments=args)
    group = account.change_leader(user, group_id, new_leader)
    display = f"組長已經從 {account.display_name(old)} 換成 {account.display_name(new_leader)}"
    return make_envelope(AGENT, "change_leader", data={"group_id": group_id, "leader": account.display_name(new_leader),
                                                       "previous": account.display_name(old)},
                         display=display, input_summary="換組長", arguments=args)


def _who() -> str:
    user = state_store.actor()
    if user is None:
        raise database.DataError("要先登入才能用")
    return user


def _safe(handler):
    """account 擋下來的 (NotAllowed 也是 DataError) 變成錯誤信封；名字找不到 (ValueError) 也一樣"""
    def run_it(args: dict) -> dict:
        try:
            return handler(args)
        except (database.DataError, ValueError) as e:
            return error_envelope(AGENT, handler.__name__, str(e), args)
    run_it.__name__ = handler.__name__
    return run_it


ROLE_WORDS = {"leader": "組長", "member": "組員", "faculty": "教授", "admin": "管理員"}


def _announcement_line(a: dict) -> str:
    who = f"{account.display_name(a['author'])} ({ROLE_WORDS.get(a.get('author_role'), '')})"
    return f"{a['id']} | {a['created_at']} | {who} | {a['text']}"


@_safe
def post_announcement(args: dict) -> dict:
    user = _who()
    group_id = state_store.current_group()
    text = none_if_missing(args.get("text"))
    if text is None:
        return make_envelope(AGENT, "post_announcement", status="needs_clarification", display="公告要寫什麼？",
                             arguments=args)
    notify.progress("檢查能不能發公告，存起來")
    record = account.post_announcement(user, group_id, text)
    return make_envelope(AGENT, "post_announcement", data={"announcement": record},
                         display=f"已發布公告 ({record['id']})：{record['text']}\n全組打開小組頁就看得到",
                         input_summary="發布公告", arguments=args)


@_safe
@result_cache.cached("list_announcements", ["announcement", "account"])
def list_announcements(args: dict) -> dict:
    _who()
    group_id = state_store.current_group()
    limit = max(min(int(args.get("limit") or 10), 50), 1)
    notify.progress("讀這組的公告")
    items = database.list_announcements(group_id, limit=limit)
    lines = [f"最近的公告 (最多 {limit} 則，新的在前面)", "-" * 40] + ([_announcement_line(a) for a in items] or ["(還沒有公告)"])
    return make_envelope(AGENT, "list_announcements", data={"announcements": items}, display="\n".join(lines + ["-" * 40]),
                         input_summary="看公告", arguments=args)


@_safe
def delete_announcement(args: dict) -> dict:
    user = _who()
    group_id = state_store.current_group()
    key = str(none_if_missing(args.get("announcement")) or "").strip()
    items = database.list_announcements(group_id, limit=200)
    found = [a for a in items if a["id"] == key] or [a for a in items if key and key in a["text"]]
    if len(found) != 1:
        lines = [_announcement_line(a) for a in items[:10]] or ["(還沒有公告)"]
        return make_envelope(AGENT, "delete_announcement", status="needs_clarification",
                             display="要刪哪一則？(說編號，例如 p003)\n" + "\n".join(lines), arguments=args)
    notify.progress("檢查能不能刪")
    account.delete_announcement(user, found[0]["id"])
    return make_envelope(AGENT, "delete_announcement", data={"deleted": found[0]["id"]},
                         display=f"已刪除公告 {found[0]['id']}：{found[0]['text']}", input_summary="刪公告", arguments=args)


def _student(value: str) -> dict:
    """帳號名或名字 → 學生帳號 (名字要剛好一個人)"""
    value = str(value or "").strip()
    user = database.find_user_by_account(value)
    if user is None:
        same = [u for u in database.find_users_by_name(value) if u.get("role") == "student"]
        if len(same) > 1:
            raise database.DataError(f"有 {len(same)} 個學生叫 {value}，請說帳號名")
        user = same[0] if same else None
    if user is None:
        raise database.DataError(f"找不到帳號 {value}，請對方先註冊")
    return user


@_safe
def add_member(args: dict) -> dict:
    user = _who()
    group_id = state_store.current_group()
    value = none_if_missing(args.get("account"))
    if value is None:
        return make_envelope(AGENT, "add_member", status="needs_clarification", display="要加誰？(說帳號名)",
                             arguments=args)
    notify.progress("找帳號，檢查是不是組長")
    target = _student(value)
    group = account.add_member_by_account(user, group_id, target["account"])
    return make_envelope(AGENT, "add_member", data={"added": target["account"], "members": len(group["members"])},
                         display=f"已把 {account.display_name(target['id'])} 加進「{group['name']}」，現在 {len(group['members'])} 位組員",
                         input_summary="加組員", arguments=args)


@_safe
def remove_member(args: dict) -> dict:
    user = _who()
    group_id = state_store.current_group()
    value = none_if_missing(args.get("member"))
    if value is None:
        return make_envelope(AGENT, "remove_member", status="needs_clarification", display="要移出誰？", arguments=args)
    notify.progress("找出這個人，檢查權限")
    target = _member(group_id, value)
    if target == user:
        return make_envelope(AGENT, "remove_member", status="needs_clarification",
                             display="不能在聊天裡把自己移出小組，要離開請到網頁的組員頁", arguments=args)
    if target not in database.get_group(group_id)["members"]:
        raise database.DataError(f"{account.display_name(target)} 不是組員 (教授請到網頁的組員頁改指導教授)")
    account.require(user, "remove_member", group_id, target)
    database.remove_member(group_id, target)
    return make_envelope(AGENT, "remove_member", data={"removed": target},
                         display=f"已把 {account.display_name(target)} 移出小組", input_summary="移出組員", arguments=args)


def my_groups(user: str) -> list:
    """這個人能進的小組 (管理員是全部)"""
    return database.list_groups() if account.is_admin(user) else database.groups_of_user(user)


@_safe
def switch_group(args: dict) -> dict:
    user = _who()
    now = state_store.current_group()
    key = str(none_if_missing(args.get("group")) or "").strip()
    groups = [g for g in my_groups(user) if g["id"] != now]
    found = [g for g in groups if g["id"] == key] or [g for g in groups if key and (key in g["name"] or g["name"] in key)]
    if len(found) != 1:
        lines = [f"{g['id']} | {g['name']}" for g in groups] or ["(你沒有參加別的小組)"]
        return make_envelope(AGENT, "switch_group", status="needs_clarification",
                             display="要換到哪一組？你可以換的：\n" + "\n".join(lines), arguments=args)
    group = found[0]
    if account.role_of(user, group["id"]) is None and not account.is_admin(user):
        raise account.NotAllowed("你不在這一組")
    if not account.has_faculty(group["id"]):                 # 沒有教授的組不能聊天：換過去就回不來了，請到網頁換
        raise database.DataError(f"「{group['name']}」還沒有指導教授，聊天不能用，請到網頁換小組並加入教授")
    return make_envelope(AGENT, "switch_group", data={"switch_group": group["id"], "group_name": group["name"]},
                         display=f"已換到「{group['name']}」，接下來的對話都在這一組",
                         input_summary="換小組", arguments=args)


def _teachers(values) -> list:
    """帳號名或名字 → 老師的 ID"""
    result = []
    for value in split_names(values):
        user = database.find_user_by_account(value)
        same = [user] if user else [u for u in database.find_users_by_name(value)]
        same = [u for u in same if u.get("role") == "teacher"]
        if len(same) != 1:
            raise database.DataError(f"找不到老師 {value}" if not same else f"有 {len(same)} 位老師叫 {value}，請說帳號名")
        result.append(same[0]["id"])
    return result


@_safe
def create_group(args: dict) -> dict:
    user = _who()
    name = none_if_missing(args.get("name"))
    if name is None:
        return make_envelope(AGENT, "create_group", status="needs_clarification", display="小組要叫什麼名字？",
                             arguments=args)
    teachers = _teachers(args.get("faculty"))
    if not teachers:
        return make_envelope(AGENT, "create_group", status="needs_clarification",
                             display="建立小組一定要有指導教授，是哪位老師？", arguments=args)
    notify.progress("檢查組員和教授的帳號，建立小組")
    members = [_student(v)["account"] for v in split_names(args.get("members"))]
    group = account.create_group(user, name, none_if_missing(args.get("goal")) or "", members, teachers)
    lines = [f"已建立小組「{group['name']}」，你是組長",
             f"組員：{'、'.join(account.display_name(u) for u in group['members'])}",
             f"指導教授：{'、'.join(account.display_name(u) for u in group['faculty'])}",
             "已經換到這一組，接下來的對話都在這一組"]
    return make_envelope(AGENT, "create_group", data={"switch_group": group["id"], "group_name": group["name"]},
                         display="\n".join(lines), input_summary="建立小組", arguments=args)


HANDLERS = {"change_leader": change_leader, "post_announcement": post_announcement,
            "list_announcements": list_announcements, "delete_announcement": delete_announcement,
            "add_member": add_member, "remove_member": remove_member, "switch_group": switch_group,
            "create_group": create_group}

if __name__ == "__main__":
    run(AGENT, "group-agent", TOOLS, HANDLERS)
