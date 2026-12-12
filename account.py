"""
account.py  規則層：登入、註冊、身分、權限 (誰能改什麼)

沒有畫面，也不直接開 JSON 檔：資料都透過 database.py 讀寫。
網頁 (routes_*.py) 和 MCP server 都呼叫這裡，所以「誰可以做什麼」只寫在這一個地方。
「要不要先問使用者確認」(MCP) 和「按鈕放在哪裡」(網頁) 不在這裡，這裡只回答「可不可以」。

用法：
  小組的動作：先 require，再呼叫 database
      account.require(me, "add_member", group_id)        # 不行就丟 NotAllowed (403)
      database.add_member(group_id, user_id)
  事情 (assignment)：顏色是程式算的，所以新增、修改、刪除都用這裡的
      add_assignment / edit_assignment / remove_assignment，不要直接呼叫 database 的版本

規則：
  小組 (RULES 表)
    看小組                 組長、組員、教授
    加組員                 組長
    踢人 (移出組員)        組長、教授；自己離開任何人都可以 (組長要先換人，database 會擋)
    換組長、刪除小組       組長、教授 (change_leader：新組長要是這組的組員)
    加指導教授             組長；老師也可以自己加入
    移除指導教授           組長；老師可以自己退出
    改指導教授 (set_faculty) 組長；選單複選，至少要一位 (小組不能沒有教授)
    發公告                 組長、組員、教授 (公告存發的人當時的身分，網頁分顏色)
    刪公告                 發的人自己、組長、教授
  管理員 (admin)
    所有權限檢查都通過 (can、can_edit、can_set_status、can_handle_judgement…)，
    但資料規則還是要遵守 (小組要有組長和教授…)；不算組員、不算貢獻度
  事情的顏色 (level_for 自動判斷，不能手動改)
    red     小組的事，教授建立的，或參與的人有這組的教授
    yellow  小組的事，組長建立的
    green   小組的事，其他組員建立的
    None    個人的事 (沒有小組)，只有自己
  改事情的內容 (時間、地點、描述、參與的人…)
    red 教授；yellow 組長、教授；green 這組任何人；個人的事 只有自己
  MCP 工具 (TOOL_RULES 表)
    add_task (派新工作)        組長、教授
  改狀態
    todo / in_progress / blocked (卡住) / pending_review (送審)：參與的人，或可以改內容的人
    要批准的 (NEEDS_APPROVAL)：會議分配下來的工作 (kind 是 task)、會議後回報的成果 (kind 是 report)：
      approved / done (批准、完成)：red 教授；yellow、green 組長或教授
    其他種類 (行程、會議、沒空…) 不用批准，參與的人或可以改內容的人直接改成完成
    個人的事：自己
  看事情
    小組的事：這組的人；個人的事：自己看得到全部，別人只看到「沒空」和時間
    行事曆：自己、同一組的人 (含教授)、管理員可以看 (calendar_events：看不到內容的都變成「沒空」)
  衝突紀錄
    先到組長手上；需要教授處理的 (escalated)，或被抱怨的是組長本人，才到教授手上
    組長看這組的 (但看不到抱怨自己的)；教授看到他手上的；提出的人看得到自己提的
    提出的人一律匿名：除了本人，誰都看不到 (教授、管理員也看不到)，只有資料裡存著
    處理 (handle_judgement：改狀態、寫結果、轉給教授)：在誰手上就是誰；轉給教授、結案都會通知
  帳號
    註冊只能註冊學生；老師、管理員帳號用指令建立：python account.py add-teacher / add-admin
    管理員看得到每一組 (可以用組名查)
  批准
    pending_approvals：等我批准的 (送審中、我有權限、而且我沒參加；不能批准自己的)
  重複的事只改 / 刪一段
    split_occurrences 把 [from_day, to_day] 這段切出來成獨立的一串 (前後各自變成一串)，
    remove_occurrences 刪掉這段、edit_occurrences 改這段

自我測試：python test_account.py
"""
import getpass
import re
import sys
from datetime import timedelta

import anon_crypto
import database
import schedule
from database import DataError

ACCOUNT_PATTERN = re.compile(r"[A-Za-z0-9_]{3,20}")   # 帳號：英文、數字、底線，3~20 字
MIN_PASSWORD = 6
STATUSES = ("todo", "in_progress", "blocked", "pending_review", "approved", "done")   # blocked：卡住了 (progress_server 原本就有)
APPROVE_STATUSES = {"approved", "done"}               # 要有批准權限才能改成這兩個
NEEDS_APPROVAL = {"task", "report"}                   # 要批准的種類：會議分配下來的工作 (task)、會議後回報的成果 (report)
TOOL_RULES = {                                        # MCP 工具 → 哪些身分可以用 (沒列的工具大家都可以)
    "add_task": {"leader", "faculty"},                # 派新工作：組長或教授
}

# ===== 規則表：要改規則改這裡就好 =====
RULES = {                                             # 小組的動作 → 哪些身分可以 (leader / member / faculty)
    "view_group": {"leader", "member", "faculty"},
    "add_member": {"leader"},
    "remove_member": {"leader", "faculty"},
    "change_leader": {"leader", "faculty"},
    "delete_group": {"leader", "faculty"},
    "add_faculty": {"leader"},
    "remove_faculty": {"leader"},
    "set_faculty": {"leader"},
    "post_announcement": {"leader", "member", "faculty"},
}
ACTION_NAMES = {"view_group": "看這個小組", "add_member": "加組員", "remove_member": "移出組員",
                "change_leader": "換組長", "delete_group": "刪除小組", "add_faculty": "加指導教授",
                "remove_faculty": "移除指導教授", "set_faculty": "改指導教授", "post_announcement": "發公告"}
JUDGEMENT_STATUSES = ("open", "in_progress", "closed")   # 衝突、反映的狀態：待處理、處理中、結案
EDIT_RULES = {"red": {"faculty"}, "yellow": {"leader", "faculty"}, "green": {"leader", "member", "faculty"}}
APPROVE_RULES = {"red": {"faculty"}, "yellow": {"leader", "faculty"}, "green": {"leader", "faculty"}}


class NotAllowed(DataError):
    """沒有權限；是 DataError 的一種 (status 403)，網頁接 DataError 就會一起接到"""

    def __init__(self, message: str = "沒有權限做這件事", status: int = 403):
        super().__init__(message, status)


# ===== 1. 密碼、註冊、登入 =====
def hash_password(password: str) -> str:
    from werkzeug.security import generate_password_hash   # 用到才 import：MCP server 只用規則，不用裝 Flask
    return generate_password_hash(password)


def verify_password(password: str, stored: str) -> bool:
    from werkzeug.security import check_password_hash
    try:
        return check_password_hash(stored or "", password)   # werkzeug 的順序：雜湊在前、密碼在後
    except (ValueError, TypeError):                          # 雜湊格式不認得
        return False


def public_user(user):
    """給畫面和 LLM 的使用者資料：拿掉密碼雜湊"""
    if user is None:
        return None
    return {k: v for k, v in user.items() if k != "password_hash"}


def _check_password(password):
    if not isinstance(password, str) or len(password) < MIN_PASSWORD:
        raise DataError(f"密碼至少要 {MIN_PASSWORD} 個字")


def _check_new_account(account, name, password):
    if not isinstance(account, str) or not ACCOUNT_PATTERN.fullmatch(account):
        raise DataError("帳號只能用英文、數字、底線，3 到 20 個字")
    if not isinstance(name, str) or not name.strip():
        raise DataError("名字不能空白")
    _check_password(password)


def display_name(user_id: str) -> str:
    """給人看的名字：帳號名 (姓名)，例如 xiaoming01 (小明)；ID 只給程式用"""
    user = database.get_user(user_id)
    if user is None:
        return str(user_id)
    return f"{user.get('account')} ({user.get('name')})"


def register(account: str, name: str, password: str) -> dict:
    """註冊 (只能註冊學生)"""
    _check_new_account(account, name, password)
    return public_user(database.create_user(account, name.strip(), "student", hash_password(password)))


def create_staff(account: str, name: str, password: str, role: str) -> dict:
    """建立老師或管理員帳號 (只給 python account.py add-teacher / add-admin 用)"""
    if role not in ("teacher", "admin"):
        raise DataError("這裡只能建立 teacher 或 admin")
    _check_new_account(account, name, password)
    return public_user(database.create_user(account, name.strip(), role, hash_password(password)))


def login(account: str, password: str):
    """帳號密碼對 → 回傳使用者 (不含雜湊)；不對 → None (不說是帳號錯還是密碼錯)"""
    user = database.find_user_by_account(account)
    if user and verify_password(password, user.get("password_hash")):
        return public_user(user)
    return None


def change_password(user_id: str, old_password: str, new_password: str):
    user = database.get_user(user_id)
    if user is None:
        raise DataError("找不到使用者", 404)
    if not verify_password(old_password, user.get("password_hash")):
        raise NotAllowed("舊密碼不對")
    _check_password(new_password)
    database.update_user(user_id, password_hash=hash_password(new_password))


# ===== 2. 小組的權限 =====
def is_admin(user_id: str) -> bool:
    """是不是管理員 (管理員通過所有權限檢查)"""
    return bool(user_id) and (database.get_user(user_id) or {}).get("role") == "admin"


def role_of(user_id: str, group_id: str):
    """這個人在這組的身分：leader / member / faculty；不屬於這組 (或沒有這組) 回傳 None"""
    return database.role_in_group(user_id, group_id) if group_id else None


def can(user_id: str, action: str, group_id: str, target_id: str = None) -> bool:
    """這個人可不可以對這組做這個動作；target_id 是被操作的人 (例如要踢誰)"""
    if action not in RULES:
        raise ValueError(f"不認得的動作：{action}")
    if is_admin(user_id):
        return True
    role = role_of(user_id, group_id)
    if role in RULES[action]:
        return True
    if target_id is not None and target_id == user_id:      # 對自己做的例外
        if action == "remove_member" and role in ("leader", "member"):
            return True                                     # 自己離開
        if action == "remove_faculty" and role == "faculty":
            return True                                     # 老師自己退出
        if action == "add_faculty" and role is None and database.get_group(group_id) is not None:
            return (database.get_user(user_id) or {}).get("role") == "teacher"   # 老師自己加入
    return False


def can_use_tool(user_id: str, group_id: str, tool: str) -> bool:
    """這個人在這組可不可以用這個 MCP 工具 (TOOL_RULES)；沒列在表上的工具都可以"""
    if tool not in TOOL_RULES or is_admin(user_id):
        return True
    return role_of(user_id, group_id) in TOOL_RULES[tool]


def require(user_id: str, action: str, group_id: str, target_id: str = None):
    """跟 can 一樣，但不行就丟 NotAllowed (403)；網頁和 MCP 在呼叫 database 之前先呼叫這個"""
    if not can(user_id, action, group_id, target_id):
        raise NotAllowed(f"沒有權限{ACTION_NAMES[action]}")


# ===== 3. 事情：顏色、誰能改、誰能批准 =====
def level_for(created_by: str, group_id: str, people: list):
    """事情的顏色：red / yellow / green；個人的事 (沒有小組) 回傳 None"""
    if group_id is None:
        return None
    group = database.get_group(group_id)
    if group is None:
        raise DataError("找不到小組", 404)
    faculty = set(group.get("faculty", []))
    if created_by in faculty or faculty & set(people or []):
        return "red"
    if created_by == group["leader"]:
        return "yellow"
    return "green"


def can_edit(user_id: str, assignment: dict) -> bool:
    """可不可以改事情的內容 (時間、地點、描述、參與的人)，或刪掉它"""
    if is_admin(user_id):
        return True
    if assignment.get("group_id") is None:
        return assignment.get("created_by") == user_id
    role = role_of(user_id, assignment["group_id"])
    return role in EDIT_RULES[assignment.get("level") or "green"]


def needs_approval(assignment: dict) -> bool:
    """這件事要不要批准：小組的事、而且是要回報進度的種類 (會議紀錄分配下來的工作)"""
    return assignment.get("group_id") is not None and assignment.get("kind") in NEEDS_APPROVAL


def can_set_status(user_id: str, assignment: dict, status: str) -> bool:
    """可不可以把事情改成這個狀態；要批准的工作改成 approved / done 要有批准權限"""
    if status not in STATUSES:
        raise DataError(f"狀態只能是 {'、'.join(STATUSES)}")
    if is_admin(user_id):
        return True
    if assignment.get("group_id") is None:
        return assignment.get("created_by") == user_id
    role = role_of(user_id, assignment["group_id"])
    if role is None:
        return False
    if status in APPROVE_STATUSES and needs_approval(assignment):
        return role in APPROVE_RULES[assignment.get("level") or "green"]
    return can_edit(user_id, assignment) or user_id in database.people_of(assignment["id"])


def _check_people(actor: str, group_id: str, people: list) -> list:
    """參與的人合不合規則；回傳整理好的名單 (去掉重複)"""
    people = list(dict.fromkeys(people or []))
    if group_id is None:                                    # 個人的事只能放自己
        if set(people) - {actor}:
            raise NotAllowed("個人的事只能放自己")
        return [actor]
    group = database.get_group(group_id)
    if group is None:
        raise DataError("找不到小組", 404)
    allowed = set(group["members"]) | set(group.get("faculty", []))
    outsiders = [p for p in people if p not in allowed]
    if outsiders:
        raise DataError(f"這些人不在這組：{'、'.join(display_name(p) for p in outsiders)}")
    return people


def add_assignment(actor: str, title: str, people: list, group_id: str = None, **fields) -> dict:
    """新增事情：檢查權限、自動決定顏色，再交給 database.create_assignment"""
    if "level" in fields:
        raise DataError("顏色由程式決定，不能自己設定")
    if group_id is not None and role_of(actor, group_id) is None and not is_admin(actor):
        raise NotAllowed("不是這組的人，不能新增這組的事")
    people = _check_people(actor, group_id, people)
    level = level_for(actor, group_id, people)
    draft = {"id": None, "group_id": group_id, "created_by": actor, "level": level, "kind": fields.get("kind")}
    status = fields.get("status", "todo")
    if status in APPROVE_STATUSES and needs_approval(draft) and not can_set_status(actor, draft, status):
        raise NotAllowed("沒有權限直接建立已批准或已完成的事")
    if level:
        fields["level"] = level
    return database.create_assignment(title, actor, people, group_id, **fields)


def edit_assignment(actor: str, assignment_id: str, **fields) -> dict:
    """
    修改事情：只改 status 要有改狀態的權限；改其他欄位 (含 people) 要有改內容的權限。
    改了參與的人，顏色會重新判斷 (例如加了教授就變紅色)
    """
    assignment = database.get_assignment(assignment_id)
    if assignment is None:
        raise DataError("找不到事情", 404)
    if "level" in fields:
        raise DataError("顏色由程式決定，不能自己設定")
    people = fields.pop("people", None)
    status = fields.pop("status", None)
    if (fields or people is not None) and not can_edit(actor, assignment):
        raise NotAllowed("沒有權限修改這件事")
    if status is not None and not can_set_status(actor, assignment, status):
        raise NotAllowed(f"沒有權限把狀態改成 {status}")
    if people is not None:
        people = _check_people(actor, assignment.get("group_id"), people)
        database.set_people(assignment_id, people)
        level = level_for(assignment["created_by"], assignment.get("group_id"), people)
        if level != assignment.get("level"):
            fields["level"] = level
    if status is not None:
        fields["status"] = status
    return database.update_assignment(assignment_id, **fields) if fields else database.get_assignment(assignment_id)


def remove_assignment(actor: str, assignment_id: str):
    assignment = database.get_assignment(assignment_id)
    if assignment is None:
        raise DataError("找不到事情", 404)
    if not can_edit(actor, assignment):
        raise NotAllowed("沒有權限刪除這件事")
    database.delete_assignment(assignment_id)


# ===== 4. 誰看得到什麼 =====
BUSY_FIELDS = ("id", "group_id", "created_by", "start", "end", "due", "repeat")


def busy_only(assignment: dict) -> dict:
    """看不到內容的事 (別人的私事、別組的事)：只留時間 (看空閒、衝突用)，標題換成「沒空」"""
    result = {k: assignment[k] for k in BUSY_FIELDS if k in assignment}
    return {**result, "title": "沒空", "kind": "busy", "busy": True}


def visible_assignments(viewer: str, assignments: list) -> list:
    """給 viewer 看的事情：小組的事要是這組的人 (或管理員) 才看得到；別人的個人的事只看到「沒空」"""
    roles, result = {}, []
    for a in assignments:
        group_id = a.get("group_id")
        if group_id is None:
            result.append(a if a.get("created_by") == viewer else busy_only(a))
            continue
        if group_id not in roles:
            roles[group_id] = role_of(viewer, group_id) or ("admin" if is_admin(viewer) else None)
        if roles[group_id] is not None:
            result.append(a)
    return result


def can_view_calendar(viewer: str, owner: str) -> bool:
    """可不可以看這個人的行事曆：自己、管理員、或同一組的人 (組員、組長、教授都算)"""
    if viewer == owner or is_admin(viewer):
        return True
    return any(owner in g["members"] + g.get("faculty", []) for g in database.groups_of_user(viewer))


def calendar_events(viewer: str, owner_ids: list, start, end) -> list:
    """
    這些人在 [start, end) 的事 (重複的展開)，給日曆用；每筆多了 owners (這些人裡誰有參加)。
    viewer 看得到內容的照常顯示，看不到的 (別人的私事、別組的事) 只顯示「沒空」和時間。
    有任何一個人不能看就丟 NotAllowed
    """
    owner_ids = list(dict.fromkeys(owner_ids))
    for owner in owner_ids:
        if not can_view_calendar(viewer, owner):
            raise NotAllowed("只能看同一組的人的行事曆")
    items, owners_of = {}, {}
    for owner in owner_ids:
        for a in database.assignments_of_user(owner):
            items[a["id"]] = a
            owners_of.setdefault(a["id"], []).append(owner)
    visible = {a["id"] for a in visible_assignments(viewer, list(items.values())) if not a.get("busy")}
    shown = [a if a["id"] in visible else busy_only(a) for a in items.values()]
    return [{**e, "owners": owners_of[e["id"]]} for e in schedule.expand(shown, start, end)]


def for_faculty(judgement: dict) -> bool:
    """這筆衝突是不是在教授手上：判斷需要教授 (escalated)，或被抱怨的是組長本人"""
    if judgement.get("escalated"):
        return True
    group = database.get_group(judgement.get("group_id")) or {}
    return group.get("leader") in (judgement.get("targets") or [])


def can_view_judgement(viewer: str, judgement: dict) -> bool:
    if anon_crypto.is_submitter(judgement, viewer) or is_admin(viewer):     # E1：比對 HMAC 標籤，不解密
        return True
    role = role_of(viewer, judgement.get("group_id"))
    if role == "leader":                                # 組長看不到抱怨自己的
        return viewer not in (judgement.get("targets") or [])
    return role == "faculty" and for_faculty(judgement)


def judgement_for(viewer: str, judgement: dict):
    """viewer 看得到的版本；看不到回傳 None。提出的人一律匿名：除了本人，submitter 都是 None"""
    if not can_view_judgement(viewer, judgement):
        return None
    return anon_crypto.public_view(judgement, viewer)   # E1：拿掉密文和標籤；本人看到自己，其他人 None


def visible_judgements(viewer: str, group_id: str = None, status: str = None) -> list:
    shown = (judgement_for(viewer, j) for j in database.list_judgements(group_id, status))
    return [j for j in shown if j is not None]


def can_handle_judgement(viewer: str, judgement: dict) -> bool:
    """可不可以處理 (改狀態、轉給教授)：在教授手上 (for_faculty) 是教授，不然是組長；管理員都可以"""
    if is_admin(viewer):
        return True
    role = role_of(viewer, judgement.get("group_id"))
    return role == ("faculty" if for_faculty(judgement) else "leader")


def handle_judgement(actor: str, judgement_id: str, status: str = None, result: str = None,
                     escalate: bool = False) -> dict:
    """
    處理衝突或反映：改狀態 (JUDGEMENT_STATUSES)、寫處理結果、轉給教授。
    轉給教授會通知這組的教授；結案會通知提出的人 (通知裡不會出現提出的人是誰)
    """
    judgement = next((j for j in database.list_judgements() if j["id"] == judgement_id), None)
    if judgement is None:
        raise DataError("找不到這筆紀錄", 404)
    if not can_handle_judgement(actor, judgement):
        raise NotAllowed("這筆不在你手上，不能處理")
    if status is not None and status not in JUDGEMENT_STATUSES:
        raise DataError(f"狀態只能是 {'、'.join(JUDGEMENT_STATUSES)}")
    fields = {"handled_by": actor}
    if status is not None:
        fields["status"] = status
    if result is not None:
        fields["result"] = result.strip()
    group = database.get_group(judgement["group_id"]) or {}
    if escalate and not judgement.get("escalated"):
        fields["escalated"] = True
        fields["escalate_reasons"] = list(judgement.get("escalate_reasons") or []) + ["組長轉給教授"]
        for teacher in group.get("faculty", []):
            database.add_notification(teacher, "complaint", f"有一筆反映轉給你處理 ({judgement_id})",
                                      judgement_id=judgement_id)
    updated = database.update_judgement(judgement_id, **fields)
    submitter = anon_crypto.open_submitter(judgement) if status == "closed" else None   # E1：只有結案通知才解密
    if status == "closed" and judgement.get("status") != "closed" and submitter:
        database.add_notification(submitter, "complaint",
                                  f"你提的反映 ({judgement_id}) 已經結案" + (f"：{result.strip()}" if result else ""),
                                  judgement_id=judgement_id)
    return judgement_for(actor, updated)


# ===== 5. 小組：建立、組員、教授、組長、公告 =====
def has_faculty(group_id: str) -> bool:
    """這組有沒有指導教授 (沒有就不能用聊天)"""
    return bool((database.get_group(group_id) or {}).get("faculty"))


def create_group(actor: str, name: str, goal: str, member_accounts: list, faculty_ids: list,
                 leader_account: str = None) -> dict:
    """
    網頁建立小組：建立的學生就是組長 (管理員建立要指定 leader_account)；
    組員要是已經有的學生帳號；一定要至少一位教授 (老師帳號)。全部檢查過才建立
    """
    if not (name or "").strip():
        raise DataError("小組名稱不能空白")
    me = database.get_user(actor) or {}
    if me.get("role") == "student":
        leader = me
    elif me.get("role") == "admin" and leader_account:
        leader = database.find_user_by_account(leader_account.strip())
        if leader is None or leader.get("role") != "student":
            raise DataError(f"組長 {leader_account} 要是學生帳號")
    else:
        raise NotAllowed("只有學生可以建立小組 (管理員要指定組長)")
    members = []
    for login in member_accounts or []:
        login = (login or "").strip()
        if not login:
            continue
        user = database.find_user_by_account(login)
        if user is None:
            raise DataError(f"找不到帳號 {login}，請對方先註冊", 404)
        if user.get("role") != "student":
            raise DataError(f"{login} 不是學生帳號，不能當組員")
        if user["id"] != leader["id"] and user["id"] not in members:
            members.append(user["id"])
    teachers = list(dict.fromkeys(faculty_ids or []))
    if not teachers:
        raise DataError("建立小組一定要選至少一位指導教授")
    for t in teachers:
        if (database.get_user(t) or {}).get("role") != "teacher":
            raise DataError(f"{display_name(t)} 不是老師帳號")
    group = database.create_group(name.strip(), (goal or "").strip(), leader["id"])
    for uid in members:
        database.add_member(group["id"], uid)
    for t in teachers:
        database.add_faculty(group["id"], t)
    return database.get_group(group["id"])


def add_member_by_account(actor: str, group_id: str, login: str) -> dict:
    """用帳號名加組員：要有加組員的權限、對方要是學生"""
    require(actor, "add_member", group_id)
    user = database.find_user_by_account((login or "").strip())
    if user is None:
        raise DataError(f"找不到帳號 {login}", 404)
    if user.get("role") != "student":
        raise DataError(f"{login} 不是學生帳號，不能當組員")
    return database.add_member(group_id, user["id"])


def set_faculty(actor: str, group_id: str, teacher_ids: list) -> dict:
    """改指導教授：選單選的就是新的名單 (至少一位老師)；多的加進來、沒選的移除"""
    require(actor, "set_faculty", group_id)
    wanted = list(dict.fromkeys(teacher_ids or []))
    if not wanted:
        raise DataError("小組至少要有一位指導教授")
    for t in wanted:
        if (database.get_user(t) or {}).get("role") != "teacher":
            raise DataError(f"{display_name(t)} 不是老師帳號")
    current = database.get_group(group_id)["faculty"]
    for t in wanted:
        if t not in current:
            database.add_faculty(group_id, t)
    for t in current:
        if t not in wanted:
            database.remove_faculty(group_id, t)
    return database.get_group(group_id)


def change_leader(actor: str, group_id: str, new_leader_id: str) -> dict:
    """換組長 (組長、教授、管理員)；新組長要是這組的組員；通知新組長"""
    require(actor, "change_leader", group_id)
    group = database.change_leader(group_id, new_leader_id)
    database.add_notification(new_leader_id, "leader", f"你現在是「{group['name']}」的組長")
    return group


def post_announcement(actor: str, group_id: str, text: str) -> dict:
    """發公告：存發的人當時的身分 (leader / member / faculty / admin)"""
    require(actor, "post_announcement", group_id)
    role = role_of(actor, group_id) or ("admin" if is_admin(actor) else None)
    return database.add_announcement(group_id, actor, role, text)


def can_delete_announcement(user_id: str, announcement: dict) -> bool:
    """刪公告：發的人自己、組長、教授、管理員"""
    if announcement.get("author") == user_id or is_admin(user_id):
        return True
    return role_of(user_id, announcement.get("group_id")) in ("leader", "faculty")


def delete_announcement(actor: str, announcement_id: str):
    announcement = database.get_announcement(announcement_id)
    if announcement is None:
        raise DataError("找不到公告", 404)
    if not can_delete_announcement(actor, announcement):
        raise NotAllowed("只有發的人、組長、教授可以刪這則公告")
    database.delete_announcement(announcement_id)


# ===== 6. 批准、重複的事只改 / 刪一段 =====
def pending_approvals(viewer: str, group_id: str) -> list:
    """等 viewer 批准的：送審中、要批准、viewer 有權限批准、而且 viewer 沒參加 (不能批准自己的)"""
    result = []
    for a in database.assignments_of_group(group_id):
        if a.get("status") != "pending_review" or not needs_approval(a):
            continue
        if viewer in database.people_of(a["id"]) or not can_set_status(viewer, a, "approved"):
            continue
        result.append(a)
    return sorted(result, key=lambda a: a.get("submitted_at") or a.get("updated_at") or "")


def _segment_rule(rule: dict, items: list, last: bool):
    """切出來的一段的重複規則：只有一次就不重複；不是最後一段就用 until 停在這段最後一天"""
    if len(items) <= 1:
        return None
    new = {k: v for k, v in rule.items() if k != "count"}
    if last and not rule.get("until") and not rule.get("count"):
        new.pop("until", None)                          # 原本沒有結束的，最後一段也沒有結束
    else:
        new["until"] = items[-1][0].date().isoformat()
    return new


def split_occurrences(actor: str, assignment_id: str, from_day, to_day=None):
    """
    把重複的事在 [from_day, to_day] (含；to_day 沒給是之後全部) 的那幾次切出來，變成獨立的一串，
    前面、後面剩下的各自是一串。回傳切出來那串的 ID；這段沒有任何一次回傳 None
    """
    a = database.get_assignment(assignment_id)
    if a is None:
        raise DataError("找不到事情", 404)
    if not can_edit(actor, a):
        raise NotAllowed("沒有權限修改這件事")
    first_day = schedule.parse_time(from_day).date()
    last_day = schedule.parse_time(to_day).date() if to_day else None
    rule = schedule._repeat_rule(a.get("repeat"))
    if rule is None or not a.get("start"):            # 不重複：在範圍裡就是它自己
        day = schedule.parse_time(a.get("start") or a.get("due")).date()
        return assignment_id if first_day <= day and (last_day is None or day <= last_day) else None
    begin = schedule.parse_time(a["start"])
    times = schedule.occurrences(a, begin, begin + timedelta(days=366 * 5))
    before = [t for t in times if t[0].date() < first_day]
    middle = [t for t in times if t[0].date() >= first_day and (last_day is None or t[0].date() <= last_day)]
    after = [t for t in times if last_day is not None and t[0].date() > last_day]
    if not middle:
        return None
    segments = [seg for seg in (before, middle, after) if seg]
    people = database.people_of(assignment_id)
    base = {k: v for k, v in a.items() if k in database.ASSIGNMENT_FIELDS and k not in ("title", "start", "end", "repeat")}
    middle_id = None
    for n, seg in enumerate(segments):
        fields = {"start": schedule.format_time(seg[0][0]), "end": schedule.format_time(seg[0][1]),
                  "repeat": _segment_rule(rule, seg, n == len(segments) - 1)}
        if n == 0:
            record = database.update_assignment(assignment_id, **fields)
        else:
            record = database.create_assignment(a["title"], a["created_by"], people, a.get("group_id"),
                                                **{**base, **fields})
        if seg is middle:
            middle_id = record["id"]
    return middle_id


def remove_occurrences(actor: str, assignment_id: str, from_day, to_day=None) -> int:
    """刪掉 [from_day, to_day] 那幾次 (前後剩下的各自變成一串)；回傳刪掉幾次"""
    a = database.get_assignment(assignment_id)
    middle = split_occurrences(actor, assignment_id, from_day, to_day)
    if middle is None:
        return 0
    m = database.get_assignment(middle)
    count = len(schedule.occurrences(m, m["start"], schedule.parse_time(m["start"]) + timedelta(days=366 * 5))) \
        if m.get("start") else 1
    database.delete_assignment(middle)
    return count if a else 0


def edit_occurrences(actor: str, assignment_id: str, from_day, to_day=None, **fields) -> dict:
    """只改 [from_day, to_day] 那幾次：先切出來，再用 edit_assignment 改切出來的那串"""
    middle = split_occurrences(actor, assignment_id, from_day, to_day)
    if middle is None:
        raise DataError("這段時間沒有這件事")
    return edit_assignment(actor, middle, **fields)


# ===== 7. 指令：建立老師、管理員帳號 =====
def main():
    if len(sys.argv) != 2 or sys.argv[1] not in ("add-teacher", "add-admin"):
        print("用法：python account.py add-teacher   (建立老師帳號)\n"
              "      python account.py add-admin     (建立管理員帳號)")
        raise SystemExit(1)
    role = "teacher" if sys.argv[1] == "add-teacher" else "admin"
    account = input("帳號：").strip()
    name = input("名字：").strip()
    password = getpass.getpass(f"密碼 (至少 {MIN_PASSWORD} 個字，打的時候不會顯示)：")
    try:
        user = create_staff(account, name, password, role)
    except DataError as e:
        print(f"建立失敗：{e}")
        raise SystemExit(1)
    print(f"建立好了：{user['id']} {user['name']} ({role})")


if __name__ == "__main__":
    main()