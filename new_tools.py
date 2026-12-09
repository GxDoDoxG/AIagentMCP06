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
second_confirm：換組長這種動作，寫入保護按 y 之後再列出清單讓使用者選一次 (chat_service 呼叫)。
組員原本的登記如果已經有同名的工具，以組員的為準 (不覆蓋)。
"""
import account
import client_config
import common
import database
import precheck
import schedule
import write_guard
from precheck import Field

NEW_SERVERS = {
    "calendar": "calendar_server.py",
    "judgement": "judgement_server.py",
    "reminder": "reminder_server.py",
    "group": "group_server.py",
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
}

NEW_FIELDS = {
    "add_event": [
        Field("start", "開始時間", "datetime", required=True),   # 早上、中午這種先由 fill_periods 換成時間
        Field("location", "地點", "place"),                     # 模型可能把地名抄錯 (例：圖書館 → 图竖驊)，要跟原話比對
        Field("people", "參加的人", "names"),
    ],
    "report_done": [Field("people", "一起討論的人", "names")],
    "submit_complaint": [Field("targets", "反映的對象", "names")],
    "nudge_member": [Field("target", "要催促的人", "name", required=True)],
    "change_leader": [Field("new_leader", "新組長", "name", required=True)],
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
    "- The user asks who contributed, or about contribution records -> get_contribution.",
    "- The user complains about a member or the leader to report it (不做事、亂批准、作弊) -> submit_complaint. "
    "Use mediate_conflict only when the user describes an argument and wants analysis or advice.",
    "- The user asks to remind or push a member to do work (催、提醒) -> nudge_member.",
    "- The user says they are ONLY free at some times (只有下午有空) -> set_available "
    "(free_times; end_date = last day of the period they said, e.g. this month).",
    "- The user wants to delete or cancel their own events or busy times (刪掉、取消) -> delete_schedule.",
    "- The user wants to change the group leader (換組長) -> change_leader.",
    "- Questions about the user's schedule or free time are NOT 'do not call any tool' cases; use the tools above.",
    "- If the user gives a time of day without a clock time, use these defaults: " +
    ", ".join(f"{w} = {s}-{e}" for w, (s, e) in schedule.PERIODS.items()) + " (24:00 = 00:00 of the next day).",
]
PERIOD_TOOLS = {"add_event": ("start", "end"), "add_busy": ("start", "end")}   # 工具 → (開始、結束欄位，日期時間)
CLOCK_TOOLS = {"find_free_time": ("from_time", "to_time"),                    # 工具 → (每天從幾點、到幾點)
               "delete_schedule": ("from_time", "to_time")}
FREE_LIST_TOOLS = {"set_available": "free_times"}                              # 工具 → 有空時段清單的欄位

NOT_SUPPORTED = (client_config.NOT_SUPPORTED.rstrip("。") +
                 "、登記沒空時段、排行程、找大家有空的時間、查我的行程、回報會議成果、反映問題、催促組員。")


def register():
    """把新的 server、寫入工具、檢查欄位加進組員的登記表 (已經有的不覆蓋)；可以呼叫很多次"""
    for agent, filename in NEW_SERVERS.items():
        client_config.SERVERS.setdefault(agent, filename)
    common.AGENTS = tuple(dict.fromkeys(common.AGENTS + tuple(NEW_SERVERS)))
    for tool, target in NEW_WRITE_TOOLS.items():
        write_guard.WRITE_TOOLS.setdefault(tool, target)
    for tool, fields in NEW_FIELDS.items():
        precheck.FIELD_SPECS.setdefault(tool, fields)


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


def second_confirm(tool: str, args: dict, group_id: str, ask) -> dict:
    """
    要二次確認的工具 (寫入保護按 y 之後再確認一次)。回傳要送出的參數；使用者取消回傳 None。
    change_leader：列出這組的組員 (組長以外)，AI 選的那個標出來，使用者輸入號碼或帳號名再選一次
    """
    if tool != "change_leader" or not group_id:
        return args
    group = database.get_group(group_id)
    choices = [database.get_user(u) for u in group["members"] if u != group["leader"]]
    if not choices:
        return None
    picked = str(args.get("new_leader") or "")
    lines = [f"  {n}. {account.display_name(u['id'])}" + ("  ← AI 選的" if picked in (u["name"], u["account"]) else "")
             for n, u in enumerate(choices, 1)]
    answer = ask("[二次確認] 換組長是大動作，請再選一次新組長 (輸入號碼或帳號名，其他取消)：\n" + "\n".join(lines) + "\n> ")
    answer = (answer or "").strip()
    for n, u in enumerate(choices, 1):
        if answer in (str(n), u["account"]):
            return {**args, "new_leader": u["account"]}
    return None


# ===== 寫入前問使用者 (給使用者看的話，不是給工程師看的) =====
AGREE_WORDS = {"y", "yes", "ok", "同意", "確認", "確定", "是", "好", "可以", "對"}
STATUS_WORDS = {"todo": "還沒開始", "in_progress": "進行中", "blocked": "卡住", "done": "做完了 (交出去等批准)"}
TOOL_WORDS = {"add_event": "排行程", "add_busy": "登記沒空", "set_available": "登記有空的時段", "delete_schedule": "刪除行程",
              "report_done": "回報會議成果", "review_report": "批准 / 退回", "submit_complaint": "匿名反映",
              "nudge_member": "催促組員", "change_leader": "換組長", "add_task": "新增工作",
              "update_task_status": "更新工作進度", "assign_tasks": "分派工作", "upsert_member": "新增 / 更新組員",
              "save_meeting": "記錄會議"}
ENGINEER_WORDS = (("project_state.json", "小組資料"), ("project_state", "小組資料"), ("database", "資料"),
                  ("模型填入", "我理解成"), ("模型填", "我理解成"))


def plain(text: str) -> str:
    """把工程師用語 (檔名、模型…) 換成使用者看得懂的話"""
    for old, new in ENGINEER_WORDS:
        text = text.replace(old, new)
    return text


def agreed(answer: str) -> bool:
    """使用者是不是同意 (y、同意、好、可以…)"""
    return (answer or "").strip().lower() in AGREE_WORDS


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


def confirm_text(tool: str, args: dict, user_id: str = None, group_id: str = None, warnings=()) -> str:
    """寫入前給使用者看的確認文字：要做什麼、內容 (名字用帳號名 (姓名))，最後問同不同意"""
    names = lambda values: "、".join(x for x in (_label(v, user_id, group_id) for v in values or []) if x)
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
        rule = args.get("repeat") or {}
        lines += [f"登記你沒空：{_value(args.get('title')) or '沒空'}",
                  f"時間：{_value(args.get('start'))} ~ {_value(args.get('end'))[11:]}"]
        if rule:
            lines.append(f"重複：{'每天' if rule.get('freq') == 'daily' else '每週'}" +
                         (f"，到 {rule['until']}" if rule.get("until") else ""))
        lines.append("組員只會看到「沒空」，看不到原因")
    elif tool == "set_available":
        free = "、".join(f"{f.get('from')}~{f.get('to')}" for f in args.get("free_times") or [] if isinstance(f, dict))
        lines += [f"你只有 {free} 有空", "其他時間 (07:00~24:00) 都登記成「沒空」" + ("，只算平日" if args.get("weekdays_only") else ""),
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
        verb = "批准" if args.get("approve") is True else "退回"
        lines += [f"{verb}「{_value(args.get('report'))}」"]
        if _value(args.get("comment")):
            lines.append(f"原因：{args['comment']}")
    elif tool == "submit_complaint":
        who = names(args.get("targets"))
        if args.get("about_leader"):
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
    else:
        lines.append(TOOL_WORDS.get(tool, tool))
    head = f"要幫你{TOOL_WORDS.get(tool, '做這件事')}："
    body = [head] + [f"  {x}" for x in lines if x]
    body += [f"  [提醒] {plain(w)}" for w in warnings]
    body.append("同意嗎？(輸入 y 或「同意」，其他就取消)")
    return "\n".join(body)


def routing_text() -> str:
    """加在系統提示後面的路由說明"""
    return "\n".join(ROUTING)