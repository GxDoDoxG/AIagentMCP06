"""
setup_group.py  建立小組 (資料都存進 database 的 data/ 資料夾，不用 project_state.json)

  python setup_group.py          照提示建一組：小組名稱、組員 (第一個是組長) 的帳號、名字、密碼、技能、每週時數，
                                 最後一定要加指導老師 (老師帳號要先用 python account.py add-teacher 建)
  python setup_group.py --demo   建一組示範資料：小明 (組長)、小華、小美，帳號 demo01~03；
                                 指導老師 teacher01 (王教授)、管理員 admin01；密碼都是 demo1234；
                                 再加上幾個任務 (t1~t4)，測試和展示用
規則：小組一定要有至少一位指導教授。網頁上註冊、建立小組也可以 (app.py)；這個檔案方便測試、demo 前先建資料。
"""
import getpass
import sys
from datetime import date, timedelta

import account
import database

DEMO_PASSWORD = "demo1234"
DEMO_MEMBERS = [
    {"account": "demo01", "name": "小明", "skills": ["後端", "資料庫"], "available_hours_per_week": 10},
    {"account": "demo02", "name": "小華", "skills": ["前端", "文書"], "available_hours_per_week": 6},
    {"account": "demo03", "name": "小美", "skills": ["簡報", "剪輯"], "available_hours_per_week": 8},
]
DEMO_TEACHER = {"account": "teacher01", "name": "王教授"}
DEMO_ADMIN = {"account": "admin01", "name": "管理員"}
DEMO_TASKS = [                                   # (編號, 名稱, 負責人, 幾天後到期, 優先度)
    ("t1", "完成登入 API", "小明", 7, "high"),
    ("t2", "設計資料庫", "小華", 5, "high"),
    ("t3", "製作簡報", "小美", 10, "medium"),
    ("t4", "錄製 Demo 影片", None, 12, "high"),
]


def create_group_with_members(group_name: str, goal: str, members: list, faculty_accounts=()) -> dict:
    """
    建一組：members 是 [{account, name, password, skills, available_hours_per_week}]，第一個是組長；
    帳號已經存在就直接用 (不會改密碼)；faculty_accounts 是指導老師的帳號 (要先建好)
    回傳 {"group_id": "g001", "members": {名字: user_id}}
    """
    if not members:
        raise database.DataError("至少要有一個組員 (組長)")
    if not faculty_accounts:
        raise database.DataError("建立小組一定要有至少一位指導教授")
    teachers = []                                       # 先確認老師都在，才不會建到一半失敗
    for login in faculty_accounts:
        teacher = database.find_user_by_account(login)
        if teacher is None:
            raise database.DataError(f"找不到老師帳號 {login}，請先用 python account.py add-teacher 建立", 404)
        teachers.append(teacher["id"])
    users = []                                          # 照順序的 (名字, user_id)，第一個是組長
    for m in members:
        user = database.find_user_by_account(m["account"])
        if user is None:
            user = account.register(m["account"], m["name"], m["password"])
        elif user.get("role") != "student":
            raise database.DataError(f"{m['account']} 不是學生帳號，不能當組員")
        users.append((user["name"], user["id"]))
    leader = users[0][1]
    group = database.create_group(group_name, goal, leader)
    for _, uid in users[1:]:
        database.add_member(group["id"], uid)
    for m, (_, uid) in zip(members, users):
        info = {k: m[k] for k in ("skills", "available_hours_per_week") if m.get(k) not in (None, [], "")}
        if info:
            database.set_member_info(group["id"], uid, **info)
    for teacher_id in teachers:
        database.add_faculty(group["id"], teacher_id)
    return {"group_id": group["id"], "members": dict(users)}


def add_tasks(group_id: str, tasks: list) -> list:
    """幫這組加任務：tasks 是 [(編號, 名稱, 負責人名字或 None, 幾天後到期, 優先度)]；建立的人是組長"""
    group = database.get_group(group_id)
    names = {(database.get_user(uid) or {}).get("name"): uid for uid in group["members"]}
    created = []
    for code, title, owner, days, priority in tasks:
        people = [names[owner]] if owner else []
        created.append(database.create_assignment(
            title, group["leader"], people, group_id, kind="task", task_code=code, priority=priority,
            due=(date.today() + timedelta(days=days)).isoformat(),
            level=account.level_for(group["leader"], group_id, people)))
    return created


def demo() -> dict:
    """建示範資料 (已經建過就不再建)"""
    if database.find_user_by_account(DEMO_MEMBERS[0]["account"]):
        raise database.DataError("示範資料已經建過了 (要重來就刪掉 data/ 資料夾)", 409)
    for staff, role in ((DEMO_TEACHER, "teacher"), (DEMO_ADMIN, "admin")):
        if database.find_user_by_account(staff["account"]) is None:
            account.create_staff(staff["account"], staff["name"], DEMO_PASSWORD, role)
    members = [{**m, "password": DEMO_PASSWORD} for m in DEMO_MEMBERS]
    result = create_group_with_members("示範小組", "期末專題", members, [DEMO_TEACHER["account"]])
    add_tasks(result["group_id"], DEMO_TASKS)
    return result


def _ask_members() -> list:
    """命令列一個一個問組員，直接按 Enter 結束"""
    members = []
    while True:
        who = "組長" if not members else f"第 {len(members) + 1} 位組員"
        login = input(f"{who}的帳號 (直接按 Enter 結束)：").strip()
        if not login:
            return members
        existing = database.find_user_by_account(login)
        if existing:
            print(f"  已經有這個帳號 ({existing['name']})，直接加進小組")
            members.append({"account": login, "name": existing["name"], "password": ""})
        else:
            name = input("  名字：").strip()
            password = getpass.getpass(f"  密碼 (至少 {account.MIN_PASSWORD} 個字，不會顯示)：")
            members.append({"account": login, "name": name, "password": password})
        skills = input("  技能 (用逗號分開，可以空白)：").strip()
        hours = input("  每週可用幾小時 (可以空白)：").strip()
        members[-1]["skills"] = [s.strip() for s in skills.replace("，", ",").split(",") if s.strip()]
        members[-1]["available_hours_per_week"] = float(hours) if hours.replace(".", "", 1).isdigit() else None


def main():
    try:
        if sys.argv[1:] == ["--demo"]:
            result = demo()
            print(f"示範資料建好了：小組 {result['group_id']}")
            for m in DEMO_MEMBERS + [DEMO_TEACHER, DEMO_ADMIN]:
                print(f"  帳號 {m['account']}  {m['name']}  密碼 {DEMO_PASSWORD}")
            return
        if len(sys.argv) > 1:
            print("用法：python setup_group.py 或 python setup_group.py --demo")
            raise SystemExit(1)
        name = input("小組名稱 (直接按 Enter 用「專題小組」)：").strip() or "專題小組"
        goal = input("小組目標 (可以空白)：").strip()
        members = _ask_members()
        faculty = [a.strip() for a in input("指導老師的帳號 (至少一位，多個用逗號分開)：").replace("，", ",").split(",")
                   if a.strip()]
        result = create_group_with_members(name, goal, members, faculty)
        print(f"建好了：小組 {result['group_id']}，組員 {'、'.join(result['members'])}")
    except database.DataError as e:
        print(f"沒有建立：{e}")
        raise SystemExit(1)


if __name__ == "__main__":
    main()
