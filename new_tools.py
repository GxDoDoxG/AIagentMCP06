"""
new_tools.py  新工具的登記 (calendar、judgement、reminder 三個新 server，progress 的三個新工具)

為了不改組員的檔案，新東西都在這裡登記，chat_service 啟動時呼叫 register()：
  client_config.SERVERS     加三個新的 server (mcp_router 會一起連)
  common.AGENTS             信封格式檢查認得新的 Agent 名稱
  write_guard.WRITE_TOOLS   新的寫入工具 → 執行前一樣要使用者確認
  precheck.FIELD_SPECS      新工具裡的人名、時間、地點 → 呼叫前一樣會檢查、缺了會問
  ROUTING                   加在系統提示後面，告訴 LLM 什麼話用哪個新工具
另外 fill_periods：原話只說「早上、中午、下午、晚上」沒說幾點時，換成預設時段 (schedule.PERIODS)，
precheck 也看得懂 (chat_service 在呼叫 precheck 前後用)。
second_confirm：寫入保護按 y 之後的二次確認 (chat_service 呼叫)：換組長、移出組員、換小組從清單再選一次，
其他新的寫入工具 (SECOND_CONFIRM) 再輸入一次 y。
SECRET_TOOLS：要密碼的工具 (重設密碼、建帳號)；密碼不經過 AI，chat_service 二次確認後另外問 (畫面上是 ***)。
CATEGORIES：兩段式選工具的第 1 段 (先選類別，第 2 段只給這些類別的工具，像 api_qa 一樣)；READ_TOOLS：只查詢不改資料的工具，
同一句話可以用上次的選擇 (chat_service 的選擇快取)。
組員原本的登記如果已經有同名的工具，以組員的為準 (不覆蓋)。
"""
import difflib
import json
import types

import account
import answer_words
import client_config
import common
import database
import precheck
import re
import schedule
import state_store
import write_guard
from precheck import Field

NEW_SERVERS = {
    "calendar": "calendar_server.py",
    "judgement": "judgement_server.py",
    "reminder": "reminder_server.py",
    "group": "group_server.py",
    "admin": "admin_server.py",
}

NEW_WRITE_TOOLS = {                                  # 工具 → (Agent, 寫到哪裡)
    "add_busy": ("calendar", "database"),
    "add_event": ("calendar", "database"),
    "report_done": ("progress", "database"),
    "review_report": ("progress", "database"),
    "submit_complaint": ("judgement", "database"),
    "nudge_member": ("reminder", "database"),
    "set_available": ("calendar", "database"),
    "delete_schedule": ("calendar", "database"),
    "change_leader": ("group", "database"),
    "post_announcement": ("group", "database"),
    "delete_announcement": ("group", "database"),
    "add_member": ("group", "database"),
    "remove_member": ("group", "database"),
    "switch_group": ("group", "session"),
    "create_group": ("group", "database"),
    "submit_work": ("progress", "database"),
    "edit_schedule": ("calendar", "database"),
    "handle_complaint": ("judgement", "database"),
    "reset_password": ("admin", "database"),
    "create_account": ("admin", "database"),
    "admin_settings": ("admin", "database"),
}

NEW_FIELDS = {
    "add_event": [
        Field("start", "開始時間", "datetime", required=True),   # 早上、中午這種先由 fill_periods 換成時間
        Field("people", "參加的人", "names"),
    ],
    "report_done": [Field("people", "一起討論的人", "names")],
    "submit_complaint": [Field("targets", "反映的對象", "names")],
    "nudge_member": [Field("target", "要催促的人", "name", required=True)],
    "change_leader": [Field("new_leader", "新組長", "name", required=True)],
    "team_status": [Field("member", "查詢對象", "name")],
    "remove_member": [Field("member", "要移出的人", "name", required=True)],
    "edit_schedule": [Field("date", "原本是哪一天", "date", required=True),
                      Field("new_start", "新的開始時間", "datetime"), Field("new_end", "新的結束時間", "datetime")],
}

ROUTING = [
    "",
    "More tools (these rules take priority over the rules above):",
    "- The user says they are busy / not available at some time (家裡有事、沒空、不行) -> add_busy "
    "(use repeat for every day / every week, e.g. 這禮拜早上 = daily until this Sunday).",
    "- The user plans an event or discussion with other people (time, place, who) -> add_event "
    "(kind=meeting for a discussion or meeting).",
    "- The user asks when the members are all free -> find_free_time "
    "(from_time / to_time for a time of day, e.g. tomorrow afternoon = that day 13:30 to 18:00).",
    "- The user asks what they have to do, their schedule, or how many things they have -> my_schedule.",
    "- The user says a meeting or discussion already happened and what came out of it -> report_done "
    "(not update_task_status).",
    "- The leader or teacher approves or rejects a reported result -> review_report.",
    "- The user asks who contributed, or about contribution records (貢獻度、貢獻、誰做最多、分數) -> get_contribution.",
    "- The user asks about the division of work (分工狀態、誰在做什麼、做了多少), or how many submissions were on time "
    "or late (準時、遲交比例) -> team_status (member = one person's name only if they ask about that person; "
    "\"我\" if they ask about themselves).",
    "- The user complains about a member or the leader to report it (不做事、亂批准、作弊) -> submit_complaint. "
    "Use mediate_conflict only when the user describes an argument and wants analysis or advice.",
    "- The user asks to remind or push a member to do work (催、提醒) -> nudge_member.",
    "- The user says they are ONLY free at some times (只有下午有空) -> set_available "
    "(free_times; end_date = last day of the period they said, e.g. this month).",
    "- The user wants to delete or cancel their own events or busy times (刪掉、取消) -> delete_schedule.",
    "- The user wants to change the group leader (換組長) -> change_leader.",
    "- The user wants to post an announcement to the whole group (發公告、公告一下) -> post_announcement "
    "(text copied exactly). Asks about announcements (最近的公告) -> list_announcements; deletes one -> delete_announcement.",
    "- The leader adds a student to the group by account (把 xxx 加進來、加組員) -> add_member; "
    "removes a member (移出小組、踢掉) -> remove_member.",
    "- The user wants to switch to another of their groups (換小組、切到某組) -> switch_group; "
    "creates a new group (建立小組、開一個新的組) -> create_group.",
    "- The user asks what is waiting for approval (有哪些要批改、要批准的) -> pending_approvals. The user wants to approve "
    "all of them or go through them one by one (全部批准、一個個批准、開始批改) -> approve_pending (not review_report).",
    "- The user hands in / submits one of their own tasks (交工作、繳交) -> submit_work.",
    "- The user changes the time, title or place of their own event or busy time (改時間、改到、改地點) -> edit_schedule.",
    "- The user asks about the whole group's schedule (大家的行程、組員這禮拜在忙什麼) -> group_schedule.",
    "- The user asks about their notifications (通知、有人找我嗎) -> my_notifications.",
    "- Complaints: list them (有哪些反映) -> list_complaints; handle one (結案、處理中、轉給教授) -> handle_complaint.",
    "- Admin: reset a password -> reset_password; create an account -> create_account (NEVER put any password in the "
    "arguments, the system asks for it); show settings -> view_settings; change settings -> admin_settings; "
    "usage log (使用紀錄) -> usage_report.",
    "- Questions about schedule, free time, contribution, division of work, progress, or on-time / late submissions "
    "are NOT 'do not call any tool' cases; use the tools above.",
    "- If the user gives a time of day without a clock time, use these defaults: " +
    ", ".join(f"{w} = {s}-{e}" for w, (s, e) in schedule.PERIODS.items()) + " (24:00 = 00:00 of the next day).",
]
# ===== LLM 給的參數多包了一層：'["\\u4f60"]' 這種 (字串裡是 JSON、中文變成 \\uXXXX) =====
ESCAPED = re.compile(r"\\u([0-9a-fA-F]{4})")


def clean_args(value):
    """
    把 LLM 多包一層的參數解開：字串裡的 \\uXXXX 換回中文；字串本身是 JSON 清單或物件 ("[...]"、"{...}") 就變回清單或物件。
    回傳 (整理好的值, 有沒有改)
    """
    if isinstance(value, dict):
        pairs = {k: clean_args(v) for k, v in value.items()}
        return {k: v for k, (v, _) in pairs.items()}, any(c for _, c in pairs.values())
    if isinstance(value, list):
        pairs = [clean_args(v) for v in value]
        return [v for v, _ in pairs], any(c for _, c in pairs)
    if not isinstance(value, str):
        return value, False
    text = ESCAPED.sub(lambda m: chr(int(m.group(1), 16)), value)
    inner = text.strip()
    if inner[:1] + inner[-1:] in ("[]", "{}"):
        try:
            parsed = json.loads(inner)
            if isinstance(parsed, (list, dict)):
                return clean_args(parsed)[0], True
        except json.JSONDecodeError:
            pass
    return text, text != value


# ===== LLM 沒選工具時，照關鍵字找「查詢」的工具 (只放不會改資料的，選錯也不會弄壞東西) =====
KEYWORD_TOOLS = [                                    # (關鍵字, 工具, 參數)；照順序找，先對到的先用
    (("全部批准", "一個個批准", "一件一件批准", "開始批改", "批准模式"), "approve_pending", {}),   # 每一件還是會問 y / n
    (("要批改", "要批准", "等我批准", "待批准", "待審"), "pending_approvals", {}),
    (("貢獻", "加分", "誰做最多"), "get_contribution", {}),
    (("分工", "誰在做", "做了多少", "遲交", "準時", "還沒交", "誰最混", "進度分析", "分析進度", "小組進度"), "team_status", {}),
    (("有空", "空閒", "空檔"), "find_free_time", {"start_date": "nothing", "end_date": "nothing"}),
    (("大家的行程", "全組行程", "全組的行程", "組員的行程", "大家在忙"), "group_schedule", {}),
    (("近期", "行程", "有什麼事", "有哪些事", "要做什麼"), "my_schedule", {}),
    (("最近的公告", "有什麼公告", "有哪些公告", "看公告"), "list_announcements", {}),
    (("通知",), "my_notifications", {}),
    (("有哪些反映", "看反映", "反映的進度"), "list_complaints", {}),
    (("使用紀錄",), "usage_report", {}),
    (("系統設定", "看設定"), "view_settings", {}),
]
GROUP_WORDS = ("小組", "全組", "大家", "組員", "我們")      # 有這些字就是問全組，不是問自己


def keyword_tool(text: str, available) -> object:
    """
    LLM 沒選工具時用：原話有 KEYWORD_TOOLS 的關鍵字 → 做一個跟 LLM 一樣格式的工具呼叫 (tc)；對不到回傳 None。
    team_status 問「我的…」(沒有提到小組) → 只看自己 (member = 我，chat_service 會換成說話的人)
    """
    for words, tool, args in KEYWORD_TOOLS:
        if tool in available and any(w in text for w in words):
            args = dict(args)
            if tool == "team_status" and "我" in text and not any(w in text for w in GROUP_WORDS):
                args["member"] = "我"
            call = types.SimpleNamespace(name=tool, arguments=json.dumps(args, ensure_ascii=False))
            return types.SimpleNamespace(function=call)
    return None


PERIOD_TOOLS = {"add_event": ("start", "end"), "add_busy": ("start", "end")}   # 工具 → (開始、結束欄位，日期時間)
CLOCK_TOOLS = {"find_free_time": ("from_time", "to_time"),                    # 工具 → (每天從幾點、到幾點)
               "delete_schedule": ("from_time", "to_time")}
FREE_LIST_TOOLS = {"set_available": "free_times"}                              # 工具 → 有空時段清單的欄位

NOT_SUPPORTED = (client_config.NOT_SUPPORTED.rstrip("。") +
                 "、登記沒空時段、排行程、找大家有空的時間、查我的行程、回報會議成果、反映問題、催促組員、"
                 "公告、交工作、批准、看通知、換小組、建立小組。")


def register():
    """把新的 server、寫入工具、檢查欄位加進組員的登記表 (已經有的不覆蓋)；可以呼叫很多次"""
    for agent, filename in NEW_SERVERS.items():
        client_config.SERVERS.setdefault(agent, filename)
    common.AGENTS = tuple(dict.fromkeys(common.AGENTS + tuple(NEW_SERVERS)))
    for tool, target in NEW_WRITE_TOOLS.items():
        write_guard.WRITE_TOOLS.setdefault(tool, target)
    for tool, fields in NEW_FIELDS.items():
        precheck.FIELD_SPECS.setdefault(tool, fields)


# ===== 一開始就擋：身分不能用的工具，不要問了半天才說沒有權限 =====
ROLE_WORDS = (("leader", "組長"), ("faculty", "教授"), ("member", "組員"))
TOOL_ACTIONS = {"change_leader": "change_leader", "add_member": "add_member",   # 工具 → account.RULES 的動作 (小組的動作權限)
                "remove_member": "remove_member", "post_announcement": "post_announcement"}
APPROVE_TOOLS = {"review_report", "pending_approvals", "approve_pending"}   # 批准 / 退回：account.APPROVE_RULES 裡的身分才可以
HANDLE_TOOLS = {"handle_complaint": {"leader", "faculty"}}                # 處理反映：組長、教授 (在誰手上 server 再看)
ADMIN_TOOLS = {"reset_password", "create_account", "view_settings", "admin_settings", "usage_report"}   # 只有管理員
STUDENT_TOOLS = {"create_group"}                                          # 只有學生 (建立的人當組長)


def not_allowed(tool: str, group_id: str, user_id: str):
    """
    這個人在這組不能用這個工具 → 回傳要說的話 (「只有組長或教授可以換組長」)；可以用回傳 None。
    規則都是 account 的表 (TOOL_RULES、RULES、APPROVE_RULES)，server 那邊一樣會擋，這裡只是早一點說
    """
    if not user_id:
        return None
    if tool in ADMIN_TOOLS and not account.is_admin(user_id):
        return f"只有管理員可以{TOOL_WORDS.get(tool, tool)}"
    if tool in STUDENT_TOOLS and (database.get_user(user_id) or {}).get("role") != "student":
        return f"只有學生可以{TOOL_WORDS.get(tool, tool)} (建立的人會當組長)；管理員請到網頁建立 (要指定組長)"
    if not group_id or account.is_admin(user_id):
        return None
    role = account.role_of(user_id, group_id)
    if tool in account.TOOL_RULES:
        allowed = account.TOOL_RULES[tool]
    elif tool in TOOL_ACTIONS:
        allowed = account.RULES[TOOL_ACTIONS[tool]]
    elif tool in APPROVE_TOOLS:
        allowed = set().union(*account.APPROVE_RULES.values())
    elif tool in HANDLE_TOOLS:
        allowed = HANDLE_TOOLS[tool]
    else:
        return None
    if role in allowed:
        return None
    who = "或".join(text for key, text in ROLE_WORDS if key in allowed)
    return f"只有{who}可以{TOOL_WORDS.get(tool, tool)}"


# ===== 不用做的事：直接告訴使用者，不用問同不同意 =====
def nothing_to_do(tool: str, args: dict, group_id: str, user_id: str):
    """換組長換成本來的組長 → 回傳要說的話 (「你本來就是組長了」)；要做的事回傳 None"""
    if tool != "change_leader" or not group_id:
        return None
    name = common.none_if_missing(args.get("new_leader"))
    if name is None:
        return None
    try:
        uid = state_store.member_id(group_id, name)
    except ValueError:                                   # 找不到、同名：交給後面的檢查
        found = database.find_user_by_account(name)
        uid = found["id"] if found else None
    if uid is None or uid != (database.get_group(group_id) or {}).get("leader"):
        return None
    return "你本來就是組長了，不用換" if uid == user_id else f"{account.display_name(uid)} 本來就是組長了，不用換"


def stop_early(tool: str, args: dict, group_id: str, user_id: str):
    """
    還沒問任何問題就知道不能做的 → 回傳要說的話；可以做回傳 None。
    submit_complaint：誰都不能反映自己 (組員、組長都一樣)：反映的人是自己 (名字、帳號、「我」)，
    或是說話的人就是組長又反映「組長」→ 拿掉自己；拿掉之後沒有別人 → 不能反映自己
    """
    if tool != "submit_complaint" or not group_id or not user_id:
        return None
    group = database.get_group(group_id) or {}
    others = []
    for name in common.split_names(args.get("targets")):
        same = [u["id"] for u in database.find_users_by_name(name)] or \
               [u["id"] for u in [database.find_user_by_account(name)] if u]
        if user_id not in same:
            others.append(name)
    about_leader = common.parse_bool(args.get("about_leader")) and group.get("leader") != user_id
    if common.parse_bool(args.get("about_leader")) and group.get("leader") == user_id:
        args["about_leader"] = False                     # 自己就是組長：不能反映自己
    args["targets"] = others
    if others or about_leader:
        return None
    return "不能反映自己。要反映的是誰？"


# ===== 「我」和沒說是誰：換成說話的人 (登入的人) =====
ME_WORDS = {"我", "自己", "本人", "i", "me", "myself"}       # 「我們」不算：可能是指全組，留給 precheck 問
DEFAULT_ME = {"add_task": "owner", "save_meeting": "members"}   # 這些欄位沒說是誰 → 就是說話的人
DROP_ME = {("add_event", "people"): "本來就有你",                 # 這些欄位寫「我」直接拿掉 (後面是原因)
           ("report_done", "people"): "本來就有你",
           ("submit_complaint", "targets"): "不能是自己"}


def fill_me(tool: str, args: dict, me: str) -> tuple:
    """
    人名欄位 (precheck.FIELD_SPECS 裡 name / names 的欄位，和 assign_tasks 的 owner) 寫「我」→ 換成說話的人；
    DROP_ME 的欄位本來就有說話的人 (或不能是自己)，「我」直接拿掉；
    DEFAULT_ME 的欄位沒寫人 → 也填說話的人。me 是說話的人的名字 (沒有就不換)。
    回傳 (新的參數, 給 console 看的說明)
    """
    if not me:
        return args, ""
    args, replaced, dropped, filled = dict(args), [], [], []
    is_me = lambda value: str(common.none_if_missing(value) or "").lower() in ME_WORDS
    for f in precheck.FIELD_SPECS.get(tool, []):
        if f.kind == "names":
            names = common.split_names(args.get(f.name))
            if not any(is_me(n) for n in names):
                continue
            if (tool, f.name) in DROP_ME:
                args[f.name] = [n for n in names if not is_me(n)]
                dropped.append(f"{f.label}{DROP_ME[(tool, f.name)]}")
            else:
                args[f.name] = list(dict.fromkeys(me if is_me(n) else n for n in names))
                replaced.append(f.label)
        elif f.kind == "name" and is_me(args.get(f.name)):
            args[f.name] = me
            replaced.append(f.label)
    if tool == "assign_tasks" and isinstance(args.get("assignments"), list):
        items = []
        for a in args["assignments"]:
            if isinstance(a, dict) and is_me(a.get("owner")):
                a = {**a, "owner": me}
                replaced.append("分派對象")
            items.append(a)
        args["assignments"] = items
    field = DEFAULT_ME.get(tool)
    if field and not common.split_names(args.get(field)):
        args[field] = [me] if field == "members" else me
        filled.append(next((f.label for f in precheck.FIELD_SPECS.get(tool, []) if f.name == field), field))
    parts = []
    if replaced:
        parts.append(f"「我」換成 {me}：{'、'.join(dict.fromkeys(replaced))}")
    if dropped:
        parts.append(f"{'、'.join(dropped)}，拿掉「我」")
    if filled:
        parts.append(f"沒說是誰，{'、'.join(filled)} 填 {me}")
    return args, "；".join(parts)


def fill_periods(tool: str, args: dict, text: str) -> tuple:
    """
    原話只說早上、中午、下午、晚上 (沒有幾點幾分) 時，開始、結束換成預設時段，日期用 LLM 填的那天；
    find_free_time 則是把每天從幾點、到幾點 (from_time、to_time) 換成這個時段。
    回傳 (參數, 給 precheck 看的補充文字，例如「（中午 = 12:00~13:30）」)；不用換時回傳 (原本的參數, "")
    """
    words = schedule.find_periods(text)
    known = tool in PERIOD_TOOLS or tool in CLOCK_TOOLS or tool in FREE_LIST_TOOLS
    if not known or not words or precheck.find_times(text or ""):
        return args, ""
    if tool in FREE_LIST_TOOLS:                      # 只有某些時段有空：每個時段字各是一段
        ranges = [schedule.PERIODS[w] for w in dict.fromkeys(words)]
        note = "、".join(f"{w} = {s}~{e}" for w, (s, e) in zip(dict.fromkeys(words), ranges))
        return {**args, FREE_LIST_TOOLS[tool]: [{"from": s, "to": e} for s, e in ranges]}, f"\n（{note}）"
    span = words[0] if words[-1] == words[0] else f"{words[0]}到{words[-1]}"
    if tool in CLOCK_TOOLS:                          # 找空閒時間：每天只看這個時段
        start_hm, end_hm = schedule.period_hours(words[0], words[-1])
        from_key, to_key = CLOCK_TOOLS[tool]
        return {**args, from_key: start_hm, to_key: end_hm}, f"\n（{span} = {start_hm}~{end_hm}）"
    start_key, end_key = PERIOD_TOOLS[tool]
    try:
        day = schedule.parse_time(args.get(start_key))
    except database.DataError:                       # LLM 沒填日期：交給 precheck 問
        return args, ""
    start, end = schedule.period_range(day, words[0], words[-1])
    return {**args, start_key: start, end_key: end}, f"\n（{span} = {schedule.clock(start, end)}）"


def with_clock(answer: str) -> str:
    """precheck 問時間時，回答只有「中午」這種，就補上時段的開始時間 (precheck 才看得懂)"""
    words = schedule.find_periods(answer)
    if not words or precheck.find_times(answer or ""):
        return answer
    return f"{answer} {schedule.PERIODS[words[0]][0]}"


SECOND_CONFIRM = {"post_announcement", "delete_announcement", "add_member", "create_group", "submit_work",   # 再輸入一次 y
                  "edit_schedule", "handle_complaint", "reset_password", "create_account", "admin_settings"}
PICK_AGAIN = {"change_leader", "remove_member", "switch_group"}            # 從清單再選一次
SECRET_TOOLS = {"reset_password", "create_account"}                        # 二次確認後另外問密碼 (不經過 AI)


def _pick_again(question: str, choices: list, picked, ask):
    """列出 choices [(值, 顯示的字, 是不是 AI 選的)]，輸入號碼或值再選一次；選到回傳值，其他回傳 None"""
    lines = [f"  {n}. {text}" + ("  ← AI 選的" if mark else "") for n, (_, text, mark) in enumerate(choices, 1)]
    answer = (ask(f"[二次確認] {question} (輸入號碼或帳號名，其他取消)：\n" + "\n".join(lines) + "\n> ") or "").strip()
    for n, (value, _, _) in enumerate(choices, 1):
        if answer in (str(n), str(value)):
            return value
    return None


def second_summary(tool: str, args: dict, user_id: str = None, group_id: str = None) -> str:
    """二次確認那一行：再說一次要做什麼"""
    v = lambda key: _value(args.get(key))
    if tool == "post_announcement":
        return f"發布公告給全組：{v('text')}"
    if tool == "delete_announcement":
        return f"刪除公告：{v('announcement')}"
    if tool == "add_member":
        return f"把帳號 {v('account')} 加進這組"
    if tool == "create_group":
        return f"建立小組「{v('name')}」，你當組長，建好後換到這一組"
    if tool == "submit_work":
        return f"交出工作「{v('task')}」"
    if tool == "edit_schedule":
        return f"修改 {v('date')} 的「{v('title') or '行程'}」"
    if tool == "handle_complaint":
        return f"處理反映 {v('complaint')}"
    if tool == "reset_password":
        return f"重設 {_label(args.get('account'), user_id, None) or v('account')} 的密碼"
    if tool == "create_account":
        return f"建立{ROLE_NAMES.get(v('role'), v('role'))}帳號 {v('account')} ({v('name')})"
    if tool == "admin_settings":
        return f"問 API 頁改成「{'所有人都能用' if common.parse_bool(args.get('api_qa_open')) else '只有管理員能用'}」"
    return TOOL_WORDS.get(tool, tool)


def second_confirm(tool: str, args: dict, group_id: str, ask, user_id: str = None) -> dict:
    """
    寫入保護按 y 之後的二次確認。回傳要送出的參數；使用者取消回傳 None。
      change_leader / remove_member：列出這組的組員，AI 選的那個標出來，輸入號碼或帳號名再選一次
      switch_group：列出你可以換的小組，再選一次
      SECOND_CONFIRM 的工具：再說一次要做什麼，再輸入一次 y
    其他工具不用二次確認，直接回傳 args
    """
    if tool in ("change_leader", "remove_member") and group_id:
        group = database.get_group(group_id)
        key = "new_leader" if tool == "change_leader" else "member"
        skip = {group["leader"]} if tool == "change_leader" else {user_id}
        picked = str(args.get(key) or "")
        choices = [(u["account"], account.display_name(u["id"]), picked in (u["name"], u["account"]))
                   for u in (database.get_user(x) for x in group["members"] if x not in skip) if u]
        if not choices:
            return None
        question = "換組長是大動作，請再選一次新組長" if tool == "change_leader" else "移出組員是大動作，請再選一次要移出的人"
        value = _pick_again(question, choices, picked, ask)
        return None if value is None else {**args, key: value}
    if tool == "switch_group":
        mine = database.list_groups() if account.is_admin(user_id) else database.groups_of_user(user_id)
        picked = str(args.get("group") or "")
        choices = [(g["id"], g["name"], bool(picked) and (picked == g["id"] or picked in g["name"] or g["name"] in picked))
                   for g in mine if g["id"] != group_id]
        if not choices:
            return None
        value = _pick_again("請再選一次要換到哪一組", choices, picked, ask)
        return None if value is None else {**args, "group": value}
    if tool in SECOND_CONFIRM:
        answer = ask(f"[二次確認] {second_summary(tool, args, user_id, group_id)}\n確定要做嗎？(再輸入一次 y 確認，其他取消)\n> ")
        return args if answer_words.word(answer) in answer_words.YES else None
    return args


# ===== 寫入前問使用者 (給使用者看的話，不是給工程師看的) =====
AGREE_WORDS = answer_words.AGREE                     # 同意的字統一放在 answer_words.py
GO_BACK = "回上一步"                                  # chat_service.guard 回傳這個 → 重新問一次剛才的問題
STATUS_WORDS = {"todo": "還沒開始", "in_progress": "進行中", "blocked": "卡住", "done": "做完了 (交出去等批准)"}
TOOL_WORDS = {"add_event": "排行程", "add_busy": "登記沒空", "set_available": "登記有空的時段", "delete_schedule": "刪除行程",
              "report_done": "回報會議成果", "review_report": "批准 / 退回", "submit_complaint": "匿名反映",
              "nudge_member": "催促組員", "change_leader": "換組長", "add_task": "新增工作",
              "update_task_status": "更新工作進度", "assign_tasks": "分派工作", "upsert_member": "新增 / 更新組員",
              "save_meeting": "記錄會議", "post_announcement": "發布公告", "delete_announcement": "刪除公告",
              "list_announcements": "看公告", "add_member": "加組員", "remove_member": "移出組員", "switch_group": "換小組",
              "create_group": "建立小組", "submit_work": "交工作", "edit_schedule": "修改行程", "group_schedule": "看全組行程",
              "handle_complaint": "處理反映", "list_complaints": "看反映", "pending_approvals": "看等批准的",
              "approve_pending": "批准 / 退回", "my_notifications": "看通知", "reset_password": "重設密碼",
              "create_account": "建立帳號", "view_settings": "看系統設定", "admin_settings": "改系統設定",
              "usage_report": "看使用紀錄"}
ROLE_NAMES = {"teacher": "老師", "admin": "管理員", "student": "學生"}
ENGINEER_WORDS = (("project_state.json", "小組資料"), ("project_state", "小組資料"), ("database", "資料"),
                  ("模型填入", "我理解成"), ("模型填", "我理解成"))


def plain(text: str) -> str:
    """把工程師用語 (檔名、模型…) 換成使用者看得懂的話"""
    for old, new in ENGINEER_WORDS:
        text = text.replace(old, new)
    return text


def agreed(answer: str) -> bool:
    """使用者是不是同意 (y、同意、好、可以…)"""
    return answer_words.word(answer) in AGREE_WORDS


# ===== LLM 要照抄原話的文字欄位：跟原話對不上 (例如變成亂碼) 就請使用者重打 =====
QUOTE_FIELDS = {                                      # 工具 → [(欄位, 給使用者看的名稱)]；只放「使用者自己的話」的欄位
    "submit_complaint": [("issue_summary", "反映的內容"), ("evidence", "證據")],
    "nudge_member": [("message", "想對他說的話")],
    "report_done": [("outcome", "討論的結果")],
    "review_report": [("comment", "批准或退回的理由")],
    "post_announcement": [("text", "公告內容")],
    "submit_work": [("note", "交工作的說明")],
    "handle_complaint": [("result", "處理結果")],
}                                                     # 標題 (title) 不放：LLM 常把「開會」寫成「小組會議」，會一直問
QUOTE_MIN_RATIO = 1.0                                 # 使用者自己的話：每個字都要在原話裡出現，不然就問 (AI 常抄錯字，例如 西瓜 → 西瓦)
TITLE_FIELDS = {                                      # 標題、名稱：AI 可以自己取，但「照抄卻抄錯字」也要問
    "add_event": [("title", "標題")],
    "add_busy": [("title", "沒空的原因")],
    "report_done": [("title", "討論的事")],
    "add_task": [("title", "工作名稱")],
    "edit_schedule": [("new_title", "新標題"), ("new_location", "新地點")],
    "create_group": [("name", "小組名稱"), ("goal", "小組目標")],
}
TITLE_MIN_RATIO = 0.5                                 # 標題有一半以上的字在原話裡 (是照抄的)，又不是全部都在 → 抄錯字了
FILLER_WORDS = ("使用者", "用戶", "表示", "認為", "覺得", "提到", "反映", "抱怨", "他說", "說")   # LLM 常加的轉述用語，不算


def _chars(text: str) -> list:
    """比對用的字：中文、英文、數字 (英文轉小寫)；空白和標點不算"""
    return [c.lower() for c in str(text) if c.isalnum()]


def quote_ratio(value: str, source: str) -> float:
    """value 裡的字有幾成在 source (原話) 裡出現；value 去掉轉述用語後是空的就算 1"""
    text = str(value)
    for word in FILLER_WORDS:
        text = text.replace(word, "")
    chars = _chars(text)
    if not chars:
        return 1.0
    known = set(_chars(source))
    return sum(c in known for c in chars) / len(chars)


def check_quotes(tool: str, args: dict, source: str, ask) -> dict:
    """
    AI 從原話抄的文字對不上原話 (加上先前的回答)，就用「輸入是「…」，是否正確？」的格式問 (_ask_quote)：
      QUOTE_FIELDS (使用者自己的話，例如公告內容、反映的內容)：有任何一個字不在原話裡就問
      TITLE_FIELDS (標題、名稱)：一半以上的字在原話裡 (照抄的) 但不是全部 → 抄錯字了，問；
                                幾乎都不在原話裡的是 AI 自己取的名字 (例如「沒空」)，不問
    回傳改好的參數；使用者不要了回傳 None
    """
    args = dict(args)
    checks = [(f, label, QUOTE_MIN_RATIO, 0.0) for f, label in QUOTE_FIELDS.get(tool, [])]
    checks += [(f, label, 1.0, TITLE_MIN_RATIO) for f, label in TITLE_FIELDS.get(tool, [])]
    for field, label, enough, copied in checks:
        value = common.none_if_missing(args.get(field))
        if value is None or not isinstance(value, str):
            continue
        ratio = quote_ratio(value, source)
        if ratio >= enough or ratio < copied:
            continue
        value = _ask_quote(label, value, source, ask)
        if value is None:
            return None
        args[field] = value
        source = f"{source}\n{value}"
    return args


def from_source(value: str, source: str):
    """
    AI 是照抄原話但抄錯了幾個字 (西瓜 → 西瓦)：在原話 (每一行) 找最像的那一段，回傳那一段；
    找不到夠像的 (一半以上的字對得上) 回傳 None
    """
    value = str(value).strip()
    best, best_score = None, 0.0
    for line in str(source).splitlines():
        line = line.strip()
        blocks = [b for b in difflib.SequenceMatcher(None, line, value, autojunk=False).get_matching_blocks() if b.size]
        if not line or not blocks:
            continue
        start = max(0, blocks[0].a - blocks[0].b)                          # 前面沒對上的字也算進來
        end = min(len(line), blocks[-1].a + blocks[-1].size + (len(value) - blocks[-1].b - blocks[-1].size))
        score = sum(b.size for b in blocks) / max(len(value), 1)
        guess = line[start:end].strip(" ，。,.!！?？：:")
        if score > best_score and guess:
            best, best_score = guess, score
    return best if best_score >= TITLE_MIN_RATIO and best != value else None


def _ask_quote(label: str, value: str, source: str, ask):
    """
    AI 抄的字跟原話對不上：原話裡找得到很像的那段，就先換成原話再問；找不到就問 AI 的版本。
    格式跟其他確認一樣 (confirm_typed)：y 用這個；n 不做了 (回傳 None)；直接打字就換成新打的，再確認一次
    """
    guess = from_source(value, source)
    if guess:
        intro = f"[檢查] {label}：AI 讀成「{value}」，跟你說的不一樣，照你的原話改成下面這樣"
        return confirm_typed(ask, guess, label, intro=intro)
    intro = f"[檢查] {label}：AI 讀成「{value}」，好像跟你說的話對不上"
    return confirm_typed(ask, value, label, intro=intro)


def edit_field(tool: str):
    """「同意嗎」時可以直接打新內容的欄位 (欄位, 名稱)：使用者自己的話優先，其次是標題；沒有回傳 None"""
    fields = QUOTE_FIELDS.get(tool) or TITLE_FIELDS.get(tool)
    return fields[0] if fields else None


# ===== 使用者打的字都再確認一次 (怕打錯) =====
CHOICES = "如果是打 y，不是打 n，若要重新輸入直接輸入"


def confirm_typed(ask, value: str, label: str = "", resolve=None, intro: str = ""):
    """
    問「輸入是「…」，是否正確？」：y / yes 用這個；n / no 不做了；直接打字 → 換成新打的，再問一次，直到 y 或 n。
    resolve：新打的字先換算 (例如時間「後天晚上」→ 2026-12-17 19:30)，回傳 None 代表使用者取消。
    intro：第一次問的時候放在最前面的說明 (例如「AI 讀成「西瓦真好吃」…」)
    回傳確認好的字；不做了 (n、取消、網頁等太久沒回答) 回傳 None
    """
    head = f"{label}：" if label else ""
    note = f"{intro}\n" if intro else ""
    while True:
        answer = (ask(f"{note}[確認] {head}輸入是「{value}」，是否正確？\n       {CHOICES}\n> ") or "").strip()
        note = ""
        w = answer_words.word(answer)
        if w in answer_words.YES:
            return value
        if w in answer_words.NO or w in answer_words.CANCEL:
            return None
        if not answer:
            note = "       (沒有輸入，請再輸入一次)\n"
            continue
        value = resolve(answer) if resolve else answer   # 直接打新的 → 再確認一次新的
        if value is None:
            return None


def question_kind(tool: str, question: str):
    """precheck 問的是哪種欄位 (name、names、datetime、date、place…)：看問題開頭「[檢查] 開始時間：」的欄位名稱"""
    found = re.match(r"\s*\[檢查\]\s*([^：\n]+)：", question)
    if not found:
        return None
    label = found.group(1).strip()
    if tool == "assign_tasks" and label == "分派對象":
        return "name"
    return next((f.kind for f in precheck.FIELD_SPECS.get(tool, []) if f.label == label), None)


def name_question(tool: str, question: str) -> bool:
    """precheck 問的是不是人名 (欄位是 name / names)"""
    return question_kind(tool, question) in ("name", "names")


# ===== 問日期、時間時：給例子、只打日期再問幾點、確認時顯示換算好的時間 =====
TIME_HINTS = {"datetime": "可以直接打：明天下午三點、後天晚上、12/16 14:00 (只打日期會再問幾點)",
              "date": "可以直接打：明天、下週五、12/16"}


def _with_hint(question: str, kind: str) -> str:
    """在問題的「> 」前面加一行例子"""
    hint = TIME_HINTS.get(kind)
    if not hint:
        return question
    body = question.rstrip()
    body = body[:-1].rstrip() if body.endswith(">") else body
    return f"{body}\n       {hint}\n> "


def _when(answer: str, kind: str, ask, label: str):
    """
    日期 / 時間的回答換成 YYYY-MM-DD (HH:MM)，用 precheck 自己的換算 (明天、下週五、晚上…)。
    datetime 欄位只打了日期 → 再問幾點；看不懂就原樣交給 precheck (它會說看不懂再問)。使用者取消回傳 None
    """
    today = precheck.get_today()
    text = with_clock(answer)
    if kind == "date":
        day = precheck._parse_answer_date(text, today)
        return f"{day:%Y-%m-%d}" if day else answer
    found = precheck._parse_answer_datetime(text, today)
    if found:
        return f"{found:%Y-%m-%d %H:%M}"
    day = precheck._parse_answer_date(text, today)
    if not day:
        return answer
    note = ""
    while True:
        more = (ask(f"{note}[補充] {label}：{day:%Y-%m-%d} ({answer}) 幾點？例如 下午三點、14:00、晚上\n> ") or "").strip()
        w = answer_words.word(more)
        if w in answer_words.NO or w in answer_words.CANCEL:
            return None
        found = precheck._parse_answer_datetime(with_clock(f"{day:%Y-%m-%d} {more}"), today) if more else None
        if found:
            return f"{found:%Y-%m-%d %H:%M}"
        note = "       (看不懂這個時間，例如 下午三點、14:00、晚上)\n"


def ask_checked(ask, question: str, me: str = None, kind: str = None) -> str:
    """
    precheck 問的問題 (人名、地點、時間) 改用這個問 (chat_service 傳給 precheck 的 ask)：
      打了字 → 再確認一次 (confirm_typed)，可以直接打新的
      me：問的是人名時給說話的人的名字，回答「我」就換成他 (precheck 不收「我」)
      n / no / 取消，或確認時打 n → 回傳「取消」(precheck 認得的字，組員的 precheck.py 不用改)
      直接按 Enter → 照 precheck 說的 (採用建議或清空)，不用確認
      y / yes → 有建議的值 (「直接按 Enter 採用…」) 就是採用；沒有就再問一次 (不把「y」當成地點、時間)
      kind：欄位種類 (question_kind)。日期、時間的題目會加例子；回答 (明天、後天晚上…) 先換算好再確認，只打日期再問幾點
    """
    question = _with_hint(question, kind)
    note = ""
    while True:
        answer = (ask(note + question) or "").strip()
        w = answer_words.word(answer)
        if w in answer_words.NO or w in answer_words.CANCEL:
            return answer_words.CANCEL_TEXT
        if not answer:
            return answer
        if w not in answer_words.YES:
            break
        if "直接按 Enter 採用" in question:                  # y：有建議的值 → 採用 (跟按 Enter 一樣)
            return ""
        note = "       (這題要輸入內容，不是 y；不要做了輸入 n)\n"   # 沒有建議的值，y 不能當答案
    if me and w in ME_WORDS:
        answer = me
    found = re.match(r"\s*\[檢查\]\s*([^：\n]+)：", question)          # 「[檢查] 會議地點：…」→ 會議地點
    label = found.group(1).strip() if found else ""
    resolve = (lambda text: _when(text, kind, ask, label)) if kind in TIME_HINTS else None
    if resolve:
        answer = resolve(answer)
        if answer is None:
            return answer_words.CANCEL_TEXT
    confirmed = confirm_typed(ask, answer, label, resolve)
    return answer_words.CANCEL_TEXT if confirmed is None else confirmed


def _label(name, user_id: str, group_id: str) -> str:
    """名字 → 給人看的「帳號名 (姓名)」；說話的人是「你」；找不到就照原本的寫"""
    name = str(name or "").strip()
    if not name or name.lower() in ("nothing", "none"):
        return ""
    found = [u for u in database.find_users_by_name(name) or [database.find_user_by_account(name)] if u]
    if group_id:
        group = database.get_group(group_id) or {}
        people = set(group.get("members", [])) | set(group.get("faculty", []))
        found = [u for u in found if u["id"] in people] or found
    if len(found) == 1:
        return "你" if found[0]["id"] == user_id else account.display_name(found[0]["id"])
    return name


def _value(v) -> str:
    v = "" if v is None else str(v).strip()
    return "" if v.lower() in ("nothing", "none") else v


def confirm_text(tool: str, args: dict, user_id: str = None, group_id: str = None, warnings=(), can_back=False) -> str:
    """寫入前給使用者看的確認文字：要做什麼、內容 (名字用帳號名 (姓名))，最後問同不同意；
    can_back：剛才有問過使用者問題，可以輸入 b 回上一步重打"""
    names = lambda values: "、".join(x for x in (_label(v, user_id, group_id) for v in common.split_names(values)) if x)   # 字串、"nothing" 也可以
    lines = []
    if tool == "add_event":
        kind = "會議" if args.get("kind") == "meeting" else "行程"
        start, end = _value(args.get("start")), _value(args.get("end"))
        lines += [f"新增{kind}「{_value(args.get('title')) or kind}」",
                  f"時間：{start}" + (f" ~ {end[11:] if end[:10] == start[:10] else end}" if end else ""),
                  f"參加：{'、'.join(x for x in ['你', names(args.get('people'))] if x)}"]
        if _value(args.get("location")):
            lines.append(f"地點：{args['location']}")
        if kind == "會議":
            lines.append("會議結束後 3 天內要回報成果")
    elif tool == "add_busy":
        rule = args.get("repeat") if isinstance(args.get("repeat"), dict) else {}   # LLM 沒有重複時常填 "nothing"
        lines += [f"登記你沒空：{_value(args.get('title')) or '沒空'}",
                  f"時間：{_value(args.get('start'))} ~ {_value(args.get('end'))[11:]}"]
        if rule:
            lines.append(f"重複：{'每天' if rule.get('freq') == 'daily' else '每週'}" +
                         (f"，到 {rule['until']}" if rule.get("until") else ""))
        lines.append("組員只會看到「沒空」，看不到原因")
    elif tool == "set_available":
        free = "、".join(f"{f.get('from')}~{f.get('to')}" for f in args.get("free_times") or [] if isinstance(f, dict))
        lines += [f"你只有 {free} 有空", "其他時間 (07:00~24:00) 都登記成「沒空」" + ("，只算平日" if common.parse_bool(args.get("weekdays_only")) else ""),
                  f"日期：{_value(args.get('start_date')) or '今天'} ~ {_value(args.get('end_date')) or '一週後'}"]
    elif tool == "delete_schedule":
        first, last = _value(args.get("start_date")), _value(args.get("end_date"))
        span = f"{_value(args.get('from_time'))}~{_value(args.get('to_time'))}" if _value(args.get("from_time")) else ""
        lines += [f"刪除你的「{_value(args.get('title')) or '行程'}」",
                  f"日期：{first}" + (f" ~ {last}" if last and last != first else "") + (f" {span}" if span else ""),
                  "重複的事只會刪這段，其他天不受影響"]
    elif tool == "report_done":
        lines += [f"回報「{_value(args.get('title'))}」的成果", f"成果：{_value(args.get('outcome')) or '(沒有寫)'}"]
        if names(args.get("people")):
            lines.append(f"一起討論的人：{names(args.get('people'))}")
        lines.append("組員交的要等組長或教授批准，才會算進貢獻度")
    elif tool == "review_report":
        verb = "批准" if common.parse_bool(args.get("approve")) else "退回"
        lines += [f"{verb}「{_value(args.get('report'))}」"]
        if _value(args.get("comment")):
            lines.append(f"原因：{args['comment']}")
    elif tool == "submit_complaint":
        who = names(args.get("targets"))
        if common.parse_bool(args.get("about_leader")):
            who = "、".join(x for x in [who, "組長"] if x)
        lines += [f"匿名反映：{who}", f"內容：{_value(args.get('issue_summary'))}",
                  "誰都看不到是你提的；反映組長或情況嚴重會交給教授"]
    elif tool == "nudge_member":
        lines += [f"催促 {_label(args.get('target'), user_id, group_id)} 做事" +
                  (f"：{args['task']}" if _value(args.get("task")) else ""),
                  "你不是組長的話，會改成請組長去催"]
    elif tool == "change_leader":
        lines += [f"把組長換成 {_label(args.get('new_leader'), user_id, group_id)}", "同意之後還會請你從組員清單再選一次"]
    elif tool == "add_task":
        lines += [f"新增工作「{_value(args.get('title'))}」", f"負責人：{_label(args.get('owner'), user_id, group_id) or '還沒指定'}",
                  f"期限：{_value(args.get('due')) or '沒有'}"]
    elif tool == "update_task_status":
        lines += [f"把工作「{_value(args.get('task'))}」改成：{STATUS_WORDS.get(args.get('status'), args.get('status'))}"]
    elif tool == "assign_tasks":
        for a in args.get("assignments") or []:
            if isinstance(a, dict):
                lines.append(f"{a.get('task_id')} 交給 {_label(a.get('owner'), user_id, group_id)}")
        for u in args.get("unassigned") or []:
            lines.append(f"{u.get('task_id') if isinstance(u, dict) else u} 取消指派")
        lines.insert(0, "分派工作：")
    elif tool == "upsert_member":
        lines += [f"新增或更新組員：{_label(args.get('name'), user_id, group_id)}"]
        if args.get("skills"):
            lines.append(f"技能：{'、'.join(args['skills']) if isinstance(args['skills'], list) else args['skills']}")
        if _value(args.get("available_hours_per_week")):
            lines.append(f"每週可用：{args['available_hours_per_week']} 小時")
    elif tool == "save_meeting":
        lines += ["記錄會議", f"時間：{_value(args.get('start_time'))}" +
                  (f" ~ {_value(args.get('end_time'))}" if _value(args.get("end_time")) else ""),
                  f"地點：{_value(args.get('location'))}", f"成員：{names(common.split_names(args.get('members')))}"]
        if _value(args.get("outline")):
            lines.append(f"內容：{args['outline']}")
    elif tool == "post_announcement":
        lines += ["發布公告給全組", f"內容：{_value(args.get('text'))}"]
    elif tool == "delete_announcement":
        lines += [f"刪除公告：{_value(args.get('announcement'))}", "只有發公告的人、組長、教授可以刪"]
    elif tool == "add_member":
        lines += [f"把帳號 {_value(args.get('account'))} 加進這組", "對方要先註冊好學生帳號"]
    elif tool == "remove_member":
        lines += [f"把 {_label(args.get('member'), user_id, group_id)} 移出小組", "移出之後他就看不到這組的資料了",
                  "同意之後還會請你從組員清單再選一次"]
    elif tool == "switch_group":
        lines += [f"換到「{_value(args.get('group')) or '(還沒說哪一組)'}」", "同意之後還會請你從你的小組清單再選一次"]
    elif tool == "create_group":
        lines += [f"建立小組「{_value(args.get('name'))}」", f"目標：{_value(args.get('goal')) or '(沒有寫)'}",
                  f"組員：{'、'.join(common.split_names(args.get('members'))) or '(先只有你)'}",
                  f"指導教授：{'、'.join(common.split_names(args.get('faculty'))) or '(還沒說)'}",
                  "你會是組長；建好之後會換到這一組"]
    elif tool == "submit_work":
        lines += [f"交出工作「{_value(args.get('task'))}」"]
        if _value(args.get("note")):
            lines.append(f"說明：{args['note']}")
        if _value(args.get("link")):
            lines.append(f"連結：{args['link']}")
        lines.append("組員交的要等組長或教授批准，才會算進貢獻度")
    elif tool == "edit_schedule":
        lines += [f"修改 {_value(args.get('date'))} 的「{_value(args.get('title')) or '行程'}」"]
        if _value(args.get("new_start")):
            lines.append(f"新的時間：{_value(args.get('new_start'))}" + (f" ~ {_value(args.get('new_end'))}" if _value(args.get("new_end")) else ""))
        if _value(args.get("new_title")):
            lines.append(f"新標題：{args['new_title']}")
        if _value(args.get("new_location")):
            lines.append(f"新地點：{args['new_location']}")
        lines.append("重複的事：" + ("每一次都改" if common.parse_bool(args.get("all_repeats")) else "只改這一天"))
    elif tool == "handle_complaint":
        status = {"open": "待處理", "in_progress": "處理中", "closed": "結案"}.get(args.get("status"), _value(args.get("status")))
        lines += [f"處理反映 {_value(args.get('complaint'))}"]
        if status:
            lines.append(f"狀態改成：{status}")
        if _value(args.get("result")):
            lines.append(f"處理結果：{args['result']}")
        if common.parse_bool(args.get("escalate")):
            lines.append("轉給教授")
    elif tool == "reset_password":
        lines += [f"重設 {_label(args.get('account'), user_id, None) or _value(args.get('account'))} 的密碼",
                  "同意、二次確認之後，會另外請你輸入新密碼 (畫面上不會顯示，也不會傳給 AI)"]
    elif tool == "create_account":
        lines += [f"建立{ROLE_NAMES.get(_value(args.get('role')), _value(args.get('role')))}帳號："
                  f"{_value(args.get('account'))} ({_value(args.get('name'))})",
                  "同意、二次確認之後，會另外請你輸入密碼 (畫面上不會顯示，也不會傳給 AI)"]
    elif tool == "admin_settings":
        lines += ["問 API 頁改成：" + ("所有人都能用" if common.parse_bool(args.get("api_qa_open")) else "只有管理員能用")]
    else:
        lines.append(TOOL_WORDS.get(tool, tool))
    head = f"要幫你{TOOL_WORDS.get(tool, '做這件事')}："
    body = [head] + [f"  {x}" for x in lines if x]
    body += [f"  [提醒] {plain(w)}" for w in warnings]
    edit = edit_field(tool)
    back = "剛才回答的要重打，輸入 b 或「上一步」；" if can_back else ""
    if edit:                                          # 可以直接打新內容 (跟其他確認一樣，打新的就換)
        body.append(f"同意嗎？(輸入 y 或「同意」；{edit[1]}要改就直接打新的；{back}輸入 n 或「取消」就不做)")
    elif can_back:
        body.append("同意嗎？(輸入 y 或「同意」；剛才回答的要重打，輸入 b 或「上一步」；其他就取消)")
    else:
        body.append("同意嗎？(輸入 y 或「同意」，其他就取消)")
    return "\n".join(body)


TOOL_NAME = re.compile(r"\b[a-z]+(?:_[a-z]+)+\b")       # 路由說明裡的工具名稱 (add_event…)


def routing_text(offered=None) -> str:
    """
    加在系統提示後面的路由說明；offered (這次給 LLM 的工具名稱) 有給的話，
    只留提到這些工具的那幾行 (沒提到任何工具的說明行照留)，系統提示短一點、LLM 也不會被別的工具干擾
    """
    if offered is None:
        return "\n".join(ROUTING)
    offered = set(offered)
    keep = [line for line in ROUTING
            if not (set(TOOL_NAME.findall(line)) & ALL_CATEGORY_TOOLS) or set(TOOL_NAME.findall(line)) & offered]
    return "\n".join(keep)


# ===== 兩段式選工具 (像 api_qa 一樣)：第 1 段 LLM 先選類別，第 2 段只給這些類別的工具 =====
CATEGORIES = {                                       # 類別 → (給 LLM 看的說明, 工具)；沒列在這裡的工具每次都會給
    "tasks": ("tasks and progress: add or update tasks, assign work, progress report, hand in work, meeting notes "
              "and meeting results, division of work, on-time / late, contribution "
              "(工作、進度、分派、交工作、會議紀錄、會議成果、分工、遲交、貢獻度)",
              ["add_task", "update_task_status", "get_progress_report", "assign_tasks", "suggest_assignments",
               "get_team_and_tasks", "upsert_member", "save_meeting", "report_done", "submit_work", "team_status",
               "get_contribution"]),
    "schedule": ("schedule: busy times, events or meetings, when everyone is free, my schedule, the group's schedule, "
                 "change or delete events (沒空、排行程、約討論、有空、行程、改時間、刪掉)",
                 ["add_busy", "add_event", "set_available", "delete_schedule", "edit_schedule", "find_free_time",
                  "my_schedule", "group_schedule"]),
    "approval": ("approval: what is waiting for approval, approve all one by one, approve or reject one "
                 "(批改、批准、退回)",
                 ["pending_approvals", "approve_pending", "review_report"]),
    "complaint": ("complaints and conflicts: complain about a member or the leader, analyse an argument, "
                  "list or handle complaints (反映、抱怨、吵架、處理反映)",
                  ["submit_complaint", "mediate_conflict", "list_complaints", "handle_complaint"]),
    "reminder": ("reminders and notifications: push a member to work, my notifications (催、提醒、通知)",
                 ["nudge_member", "my_notifications"]),
    "group": ("group: announcements, change leader, add or remove members, switch group, create a group "
              "(公告、換組長、加組員、移出、換小組、建立小組)",
              ["change_leader", "post_announcement", "list_announcements", "delete_announcement", "add_member",
               "remove_member", "switch_group", "create_group"]),
    "admin": ("admin: reset a password, create an account, system settings, usage log "
              "(重設密碼、建帳號、設定、使用紀錄)",
              ["reset_password", "create_account", "view_settings", "admin_settings", "usage_report"]),
}
ALL_CATEGORY_TOOLS = {t for _, tools in CATEGORIES.values() for t in tools}
MAX_CATEGORIES = 3
ROUTE_KINDS = (
    "You route messages for a student group-project assistant. Below are the kinds of tools it has. "
    "Pick the kinds the message needs (usually 1, at most 3). "
    'Reply with JSON only, like {"kinds": ["schedule"]}. '
    'If the message is only chatting or no kind fits, reply {"kinds": []}.'
)
READ_TOOLS = {"get_progress_report", "team_status", "get_contribution", "find_free_time", "my_schedule",   # 只查詢：選擇可以快取
              "group_schedule", "pending_approvals", "list_announcements", "list_complaints", "view_settings",
              "get_team_and_tasks", "suggest_assignments"}


def kinds_question(text: str) -> str:
    """第 1 段給 LLM 的內容：使用者的話 + 每個類別的說明"""
    listing = "\n".join(f"- {name}: {desc}" for name, (desc, _) in CATEGORIES.items())
    return f"Message: {text}\n\nKinds of tools:\n{listing}"


def pick_kinds(reply: str):
    """
    第 1 段的回答 → 類別清單 (最多 MAX_CATEGORIES 個，不認得的丟掉)；
    看不懂 (不是 JSON) 回傳 None (第 2 段就給全部的工具)
    """
    match = re.search(r"\{.*\}", reply or "", re.S)
    if not match:
        return None
    try:
        data = json.loads(match.group(0))
    except json.JSONDecodeError:
        return None
    kinds = data.get("kinds") if isinstance(data, dict) else None
    if not isinstance(kinds, list):
        return None
    return [k for k in dict.fromkeys(str(x).strip().lower() for x in kinds) if k in CATEGORIES][:MAX_CATEGORIES]


def tools_for(kinds, llm_tools: list) -> list:
    """第 2 段給 LLM 的工具：選到的類別的工具 + 沒有分類的工具；kinds 是空的或 None 就全部給"""
    if not kinds:
        return list(llm_tools)
    wanted = {t for k in kinds for t in CATEGORIES[k][1]}
    return [t for t in llm_tools if t["function"]["name"] in wanted or t["function"]["name"] not in ALL_CATEGORY_TOOLS]


# ===== 批准模式：一件一件問 y / n (chat_service.approval_mode 用) =====
def approval_question(item: dict, n: int, total: int) -> str:
    """一件等批准的事：跟寫入前確認一樣的格式，最後問 y / n"""
    lines = [f"[批准模式] 第 {n} / {total} 件："]
    lines += [f"  「{item['title']}」({item['kind']}，{item['id']})", f"  交的人：{'、'.join(item['people'])}",
              f"  交的時間：{item['submitted_at'] or '不知道'}" + ("" if item["on_time"] else " (遲交)")]
    if item.get("outcome"):
        lines.append(f"  內容：{item['outcome']}")
    if item.get("link"):
        lines.append(f"  連結：{item['link']}")
    lines.append("批准嗎？(y 批准，n 退回；直接按 Enter 或打別的就暫停，已經批准、退回的不會變)")
    return "\n".join(lines) + "\n> "


REJECT_REASON = "[退回] 退回的理由？(直接按 Enter 就是沒有理由)\n> "