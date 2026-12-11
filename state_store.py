"""
state_store.py  舊格式 (members / tasks) 和 database.py 之間的轉接

assign_server、progress_server 原本直接讀寫 project_state.json；
現在它們的 load_state / save_state 改成呼叫這裡，資料全部透過 database 的 API 讀寫，不再用 project_state.json。
其他程式 (找任務、算負載、顯示) 完全不用改，因為這裡給它們的格式跟原本一模一樣：
  {"members": [{"name", "skills", "available_hours_per_week"}],
   "tasks":   [{"id": "t1", "title", "owner": "小明", "due", "status", "priority", "meeting_id", "evidence", "updated_at"}]}
common.load_project_context (給 LLM 的團隊資料) 和 precheck.load_known_names (名單) 也是問這裡。

是哪一組：chat_service 會在工具參數裡加 _group_id、_actor (不是 LLM 填的)，server 收到時呼叫 begin(args) 拿出來；
沒有的話用環境變數 GROUP_ID；再沒有、而且只有一組，就用那一組 (預設那組；team_client、assign_client 用的就是它)。
還沒有任何小組時會回錯誤：先用 python setup_group.py 建一組 (或 --demo 建示範資料)。

規則 (跟原本不一樣的地方)：
  組員一定要有帳號：upsert_member 加的人還沒註冊 → 錯誤，請他先註冊
  負責人一定要是這組的組員：不是 → 錯誤，不會存
  任務編號照舊是 t1、t2…，存在事情的 task_code 欄位

自我測試：python test_state_store.py
"""
import os

import account
import database
import notify

TASK_FIELDS = ("title", "due", "status", "priority", "meeting_id", "evidence", "estimated_hours",
               "workload_after_hours", "assignment_reason", "unassigned_reason")
_context = {"group_id": None, "actor": None}         # 這次請求是哪一組、誰 (begin 設定)


class StateError(ValueError):
    """讀寫失敗 (例如不知道是哪一組、名字找不到)；是 ValueError，server 原本的 except 會接住"""


# ===== 1. 這次請求是哪一組 =====
def begin(args: dict, params: dict = None):
    """
    server 每次收到工具呼叫時先呼叫：把參數裡的 _group_id、_actor 拿出來記住 (會從 args 刪掉)，
    有給 params 的話也記住進度通知的 progressToken (notify.py)
    """
    _context["group_id"] = args.pop("_group_id", None) if isinstance(args, dict) else None
    _context["actor"] = args.pop("_actor", None) if isinstance(args, dict) else None
    notify.begin(params)


def actor():
    """這次是誰 (chat_service 傳的 _actor)；沒登入的 client (team_client) 是 None"""
    return _context["actor"]


def denied(agent: str, tool: str, args: dict):
    """
    看 account.TOOL_RULES 這個人能不能用這個工具：不行回傳錯誤信封，可以回傳 None。
    不知道是誰 (沒登入的 client) 或還沒有小組時不擋，交給工具自己處理
    """
    if _context["actor"] is None or not database.list_groups():
        return None
    try:
        group_id = current_group()
    except StateError:
        return None
    if account.can_use_tool(_context["actor"], group_id, tool):
        return None
    from common import error_envelope
    who = "、".join({"leader": "組長", "member": "組員", "faculty": "教授"}[r] for r in sorted(account.TOOL_RULES[tool]))
    return error_envelope(agent, tool, f"只有{who}可以用 {tool}", args)


def member_id(group_id: str, name: str) -> str:
    """這組 (組員或教授) 裡叫這個名字的人的 ID；沒有、或同名的丟 StateError"""
    group = database.get_group(group_id)
    people = set(group["members"]) | set(group.get("faculty", []))
    found = [u["id"] for u in database.find_users_by_name(name) if u["id"] in people]
    if not found:
        raise StateError(f"「{name}」不在這組，請確認名字")
    if len(found) > 1:
        raise StateError(f"這組有 {len(found)} 個人叫「{name}」，請說清楚是哪一位")
    return found[0]


def default_group():
    """預設那組：環境變數 GROUP_ID，沒有的話只有一組時就是那組；不然 None"""
    if os.getenv("GROUP_ID"):
        return os.getenv("GROUP_ID")
    groups = database.list_groups()
    return groups[0]["id"] if len(groups) == 1 else None


def current_group() -> str:
    """這次要用哪一組：begin 拿到的 _group_id，沒有就用預設那組"""
    if not database.list_groups():
        raise StateError("還沒有小組，請先執行 python setup_group.py 建立小組 (或 --demo 建示範資料)")
    group_id = _context["group_id"] or default_group()
    if group_id is None:
        raise StateError("有好幾個小組，不知道要用哪一組 (請設定環境變數 GROUP_ID，或從 chat_service 呼叫)")
    if database.get_group(group_id) is None:
        raise StateError(f"找不到小組 {group_id}")
    return group_id


# ===== 2. database → 舊格式 =====
def state_of_group(group_id: str) -> dict:
    """把一組的資料轉成 project_state.json 的格式 (chat_service 也用它做給 LLM 的團隊資料)"""
    group = database.get_group(group_id)
    if group is None:
        raise StateError(f"找不到小組 {group_id}")
    names = {uid: (database.get_user(uid) or {}).get("name") for uid in group["members"]}
    info = database.member_info(group_id)
    members = []
    for uid in group["members"]:
        entry = info.get(uid, {})
        members.append({"name": names[uid], "skills": entry.get("skills", []),
                        "available_hours_per_week": entry.get("available_hours_per_week"), "user_id": uid})
    owners = {}                                         # 事情 ID → 負責人 (這組組員裡的)
    for uid in group["members"]:
        for a in database.assignments_of_user(uid):
            owners.setdefault(a["id"], []).append(uid)
    tasks = []
    for a in database.assignments_of_group(group_id):
        if a.get("kind") != "task":
            continue
        owner = owners.get(a["id"], [None])[0]
        task = {"id": a.get("task_code") or a["id"], "title": a.get("title"), "owner": names.get(owner),
                "due": a.get("due"), "status": a.get("status", "todo"), "priority": a.get("priority"),
                "meeting_id": a.get("meeting_id"), "evidence": a.get("evidence"),
                "updated_at": a.get("updated_at"), "assignment_id": a["id"]}
        for key in TASK_FIELDS:                         # 有存才放 (例如 estimated_hours)
            if key in a and key not in task:
                task[key] = a[key]
        tasks.append(task)
    return {"members": members, "tasks": tasks}


def load_state(state_file=None) -> dict:
    """server 的 load_state 呼叫這個：這次那組的資料 (舊格式)。state_file 不再使用，留著只是讓舊的呼叫方式也能用"""
    group_id = current_group()
    notify.progress(f"讀取小組 {group_id} 的組員和任務")
    return state_of_group(group_id)


# ===== 3. 舊格式 → database =====
def _member_of(group: dict, name: str):
    """這組裡叫這個名字的人；沒有回傳 None，同名的丟錯誤"""
    found = [u for u in database.find_users_by_name(name) if u["id"] in group["members"]]
    if len(found) > 1:
        raise StateError(f"這組有 {len(found)} 個人叫「{name}」，請改用任務編號或先改名字")
    return found[0]["id"] if found else None


def _add_to_group(group: dict, name: str) -> str:
    """upsert_member 要加的人：要有帳號 (學生)，沒有就請他先註冊"""
    users = [u for u in database.find_users_by_name(name) if u.get("role") == "student"]
    if not users:
        raise StateError(f"「{name}」還沒有帳號，請先註冊再加入小組")
    if len(users) > 1:
        raise StateError(f"有 {len(users)} 個帳號叫「{name}」，請在網頁上用帳號加入")
    database.add_member(group["id"], users[0]["id"])
    return users[0]["id"]


def save_state(state: dict, state_file=None):
    """
    server 的 save_state 呼叫這個：先檢查所有名字 (有錯就整個不存)，再透過 database 的 API 寫進去。
    任務改成 done：登入的人是組長就直接批准，其他人變成送審 (reports.submit_task，會通知可以批准的人)。
    state_file 不再使用，留著只是讓舊的呼叫方式也能用
    """
    group_id = current_group()
    notify.progress("檢查名字，寫入 database")
    group = database.get_group(group_id)
    members = state.get("members") or []
    tasks = [t for t in state.get("tasks") or [] if isinstance(t, dict)]

    # 先檢查：負責人都要是這組的組員 (upsert_member 這次要加進來的人也算)
    joining = set()
    for m in members:
        name = str(m.get("name") or m.get("member") or "").strip()
        if name and _member_of(group, name) is None:
            joining.add(name)
    for t in tasks:
        owner = str(t.get("owner") or "").strip()
        if owner and owner not in joining and _member_of(group, owner) is None:
            raise StateError(f"「{owner}」不在這組，請確認名字，或先把他加進小組")
    for name in joining:                                # 加組員 (沒帳號會在這裡丟錯誤，還沒寫任何任務)
        if not [u for u in database.find_users_by_name(name) if u.get("role") == "student"]:
            raise StateError(f"「{name}」還沒有帳號，請先註冊再加入小組")

    # 組員：加入、更新技能和時數
    info = database.member_info(group_id)
    for m in members:
        name = str(m.get("name") or m.get("member") or "").strip()
        if not name:
            continue
        uid = _member_of(group, name) or _add_to_group(group, name)
        group = database.get_group(group_id)
        wanted = {"skills": m.get("skills") or m.get("skill") or [],
                  "available_hours_per_week": next((m[k] for k in ("available_hours_per_week", "available_hours", "hours")
                                                    if m.get(k) is not None), None)}
        if any(info.get(uid, {}).get(k) != v for k, v in wanted.items()):
            database.set_member_info(group_id, uid, **wanted)

    # 任務：用 assignment_id 或任務編號找到原本那件，有變才更新；新的就建立
    existing = [a for a in database.assignments_of_group(group_id) if a.get("kind") == "task"]
    by_id = {a["id"]: a for a in existing}
    by_code = {a.get("task_code"): a for a in existing if a.get("task_code")}
    current = state_of_group(group_id)
    owner_now = {t["assignment_id"]: t["owner"] for t in current["tasks"]}
    for t in tasks:
        owner = str(t.get("owner") or "").strip() or None
        people = [_member_of(group, owner)] if owner else []
        fields = {k: t[k] for k in TASK_FIELDS if k in t}
        record = by_id.get(t.get("assignment_id")) or by_code.get(t.get("id"))
        if record is None:
            creator = _context["actor"] if _context["actor"] in group["members"] + group.get("faculty", []) \
                else group["leader"]
            level = account.level_for(creator, group_id, people)
            title = fields.pop("title", None) or "untitled"
            new = database.create_assignment(title, creator, people, group_id, kind="task",
                                             task_code=t.get("id"), level=level, **fields)
            t["assignment_id"] = new["id"]              # 改在原本的 dict 上，server 之後顯示的就是存好的
            continue
        changed = {k: v for k, v in fields.items() if record.get(k) != v}
        finishing = changed.get("status") in ("done", "approved") and _context["actor"] is not None
        if finishing:                                   # 做完了：組員要送審 (組長直接批准)，交給 reports
            changed.pop("status")
        if changed:
            database.update_assignment(record["id"], **changed)
        if finishing:
            import reports                              # 放這裡：reports 也 import state_store
            result = reports.submit_task(_context["actor"], record["id"])
            t["status"] = result["task"]["status"]       # server 之後顯示的是真正的狀態 (送審中或已批准)
        if owner_now.get(record["id"]) != owner:
            database.set_people(record["id"], people)
        t["assignment_id"] = record["id"]
