"""
calendar_server.py  行事曆 Agent 的 MCP Server (新)

工具：
  add_busy        登記自己沒空的時段，可以重複   「我這禮拜早上家裡有事都沒空」
  add_event       排行程，參加的人都綁上去       「我明天中午和小華去露易莎討論」
  find_free_time  找整組都有空的時間             「組員什麼時候都有空」「明天下午大家什麼時候有空」
  my_schedule     我接下來的事 (最多 10 筆)       「我這禮拜有哪些事、我總共有多少事」
  set_available   只有某些時段有空，其他登記沒空 「我這個月每個禮拜只有下午有空」
  delete_schedule 刪掉某段時間的事 (說刪多少就刪多少) 「刪掉我下禮拜三早上的沒空」
  edit_schedule   改自己的一件事 (時間、標題、地點)  「把明天的討論改到下午三點」(重複的事預設只改那一天)
  group_schedule  全組接下來的行程 (時間軸)         「大家這禮拜有什麼行程」(別人的私事只顯示「忙碌」)
查詢的工具 (find_free_time、my_schedule、group_schedule) 算好的結果存在 result_cache，資料沒變就直接用。

資料都透過 database 的 API 讀寫，時間計算用 schedule.py，權限用 account.py。
是誰、哪一組：chat_service 會在參數加 _group_id、_actor (mcp_stdio 交給 state_store.begin 拿出來)。
討論、會議 (kind 是 meeting) 結束後 3 天內要回報成果 (progress_server 的 report_done)，才會算進小組貢獻度。
"""
from datetime import datetime, timedelta

import account
import charts
import database
import notify
import reports
import result_cache
import schedule
import state_store
from common import error_envelope, make_envelope, none_if_missing, parse_bool, split_names
from mcp_stdio import run

AGENT = "calendar"
FREE_LIMIT = 10                                          # 空閒時段最多列幾個

REPEAT_SCHEMA = {
    "type": "object",
    "description": "Repeat rule, omit if it happens once. "
                   "e.g. every day this week: {\"freq\": \"daily\", \"until\": \"2026-12-13\"}",
    "properties": {
        "freq": {"type": "string", "enum": ["daily", "weekly"]},
        "until": {"type": "string", "description": "Last day YYYY-MM-DD (inclusive)"},
        "weekdays": {"type": "array", "items": {"type": "integer"}, "description": "For weekly: 0=Mon ... 6=Sun"},
    },
    "required": ["freq"],
}
TOOLS = [
    {"name": "add_busy",
     "description": "Record a time when the user is NOT available (busy), possibly repeating. "
                    "Use when the user says they are busy or cannot join at some time.",
     "inputSchema": {"type": "object", "properties": {
         "title": {"type": "string", "description": "Reason, copied from the user, or \"nothing\""},
         "start": {"type": "string", "description": "Start time YYYY-MM-DD HH:MM (first occurrence)"},
         "end": {"type": "string", "description": "End time YYYY-MM-DD HH:MM (first occurrence)"},
         "repeat": REPEAT_SCHEMA},
         "required": ["title", "start", "end"]}},
    {"name": "add_event",
     "description": "Add an event or meeting with other people (time, place, who). "
                    "Use kind=meeting for discussions or meetings (they need a result report within 3 days).",
     "inputSchema": {"type": "object", "properties": {
         "title": {"type": "string", "description": "What the event is, copied from the user"},
         "start": {"type": "string", "description": "Start time YYYY-MM-DD HH:MM"},
         "end": {"type": "string", "description": "End time YYYY-MM-DD HH:MM, or \"nothing\" (1 hour)"},
         "location": {"type": "string", "description": "Place copied from the user, or \"nothing\""},
         "people": {"type": "array", "items": {"type": "string"},
                    "description": "Other people joining (not the speaker), exactly as written"},
         "kind": {"type": "string", "enum": ["event", "meeting"], "description": "meeting = discussion or meeting"}},
         "required": ["title", "start", "end", "location", "people", "kind"]}},
    {"name": "find_free_time",
     "description": "Find times when the whole group is free, optionally only in a time of day "
                    "(e.g. tomorrow afternoon). Use when the user asks when everyone is available.",
     "inputSchema": {"type": "object", "properties": {
         "start_date": {"type": "string", "description": "First day YYYY-MM-DD, or \"nothing\" (today)"},
         "end_date": {"type": "string", "description": "Last day YYYY-MM-DD, or \"nothing\" (6 days later)"},
         "from_time": {"type": "string", "description": "Earliest time each day HH:MM, or \"nothing\" (08:00)"},
         "to_time": {"type": "string", "description": "Latest time each day HH:MM (24:00 allowed), or \"nothing\" (22:00)"},
         "include_faculty": {"type": "boolean", "description": "Also need the teacher to be free"},
         "min_minutes": {"type": "integer", "description": "Shortest slot in minutes (default 60)"}},
         "required": ["start_date", "end_date"]}},
    {"name": "set_available",
     "description": "The user is ONLY free at some times of day (e.g. only afternoons this month); "
                    "every other time from 07:00 to 24:00 is recorded as busy.",
     "inputSchema": {"type": "object", "properties": {
         "free_times": {"type": "array", "description": "Free ranges each day",
                        "items": {"type": "object", "properties": {
                            "from": {"type": "string", "description": "HH:MM"},
                            "to": {"type": "string", "description": "HH:MM (24:00 allowed)"}}}},
         "start_date": {"type": "string", "description": "First day YYYY-MM-DD, or \"nothing\" (today)"},
         "end_date": {"type": "string", "description": "Last day YYYY-MM-DD, or \"nothing\" (6 days later)"},
         "weekdays_only": {"type": "boolean", "description": "True only if the user says weekdays (Mon-Fri)"}},
         "required": ["free_times", "start_date", "end_date"]}},
    {"name": "delete_schedule",
     "description": "Delete the user's own events or busy times in a date range (only part of a repeating one "
                    "if the range covers part of it).",
     "inputSchema": {"type": "object", "properties": {
         "title": {"type": "string", "description": "Words of the title copied from the user (e.g. 沒空), or \"nothing\""},
         "start_date": {"type": "string", "description": "First day YYYY-MM-DD"},
         "end_date": {"type": "string", "description": "Last day YYYY-MM-DD, or \"nothing\" (same day)"},
         "from_time": {"type": "string", "description": "Only items overlapping from HH:MM, or \"nothing\""},
         "to_time": {"type": "string", "description": "Only items overlapping until HH:MM, or \"nothing\""}},
         "required": ["title", "start_date", "end_date"]}},
    {"name": "my_schedule",
     "description": "List the user's own upcoming events and deadlines (at most 10) and how many there are. "
                    "Use when the user asks what they have to do or how many things they have.",
     "inputSchema": {"type": "object", "properties": {
         "days": {"type": "integer", "description": "How many days ahead (default 7)"}},
         "required": []}},
    {"name": "edit_schedule",
     "description": "Change one of the user's own events or busy times: new time, title or place "
                    "(改時間、改地點、改名字). For a repeating one, only that day unless the user says all of them.",
     "inputSchema": {"type": "object", "properties": {
         "title": {"type": "string", "description": "Words of the current title copied from the user, or \"nothing\""},
         "date": {"type": "string", "description": "The day of the item now, YYYY-MM-DD"},
         "new_start": {"type": "string", "description": "New start YYYY-MM-DD HH:MM, or \"nothing\""},
         "new_end": {"type": "string", "description": "New end YYYY-MM-DD HH:MM, or \"nothing\""},
         "new_title": {"type": "string", "description": "New title copied from the user, or \"nothing\""},
         "new_location": {"type": "string", "description": "New place copied from the user, or \"nothing\""},
         "all_repeats": {"type": "boolean", "description": "true only if the user wants every repeat changed"}},
         "required": ["title", "date"]}},
    {"name": "group_schedule",
     "description": "Show the whole group's upcoming events as a timeline (大家的行程、組員這禮拜在忙什麼).",
     "inputSchema": {"type": "object", "properties": {
         "start_date": {"type": "string", "description": "First day YYYY-MM-DD, or \"nothing\" (today)"},
         "days": {"type": "integer", "description": "How many days (default 7, at most 14)"}},
         "required": []}},
]
CACHE_SOURCES = ["assignment", "user_assignment", "group", "group_assignment", "account"]   # 這些檔案沒變就用快取


def _who() -> str:
    """要登入才能用 (知道是誰)"""
    user = state_store.actor()
    if user is None:
        raise database.DataError("要先登入才能用行事曆")
    return user


def _time(value):
    """LLM 給的時間整理成 YYYY-MM-DD HH:MM；"nothing" 或空的回傳 None"""
    value = none_if_missing(value)
    if value is None:
        return None
    return schedule.format_time(schedule.parse_time(value))


def _repeat(rule):
    """LLM 給的重複規則整理一下；不合格就丟錯誤，不要存一個看不懂的規則"""
    if not rule or (isinstance(rule, str) and none_if_missing(rule) is None):   # LLM 沒有重複時常填 "nothing"
        return None
    if not isinstance(rule, dict) or rule.get("freq") not in ("daily", "weekly"):
        raise database.DataError("重複規則看不懂 (freq 要是 daily 或 weekly)")
    clean = {"freq": rule["freq"]}
    if none_if_missing(rule.get("until")):
        clean["until"] = schedule.parse_time(rule["until"]).date().isoformat()
    if rule.get("weekdays"):
        clean["weekdays"] = sorted({int(d) for d in rule["weekdays"] if 0 <= int(d) <= 6})
    return clean


def _line(a: dict) -> str:
    when = f"{a['start'][:10]} {schedule.clock(a['start'], a['end'])}" if a.get("start") and a.get("end") \
        else f"期限 {a.get('due')}"
    place = f" @ {a['location']}" if a.get("location") else ""
    return f"{when} | {a.get('title')}{place}"


def add_busy(args: dict) -> dict:
    user = _who()
    start, end = _time(args.get("start")), _time(args.get("end"))
    if not start or not end or end <= start:
        return error_envelope(AGENT, "add_busy", "要有開始和結束時間，而且結束要比開始晚", args)
    repeat = _repeat(args.get("repeat"))
    notify.progress("登記沒空的時段")
    item = account.add_assignment(user, none_if_missing(args.get("title")) or "沒空", [user], None,
                                  kind="busy", start=start, end=end, repeat=repeat)
    times = schedule.expand([item], start, (schedule.parse_time(start) + timedelta(days=60)))
    rule = ""
    if repeat:
        rule = f"，{'每天' if repeat['freq'] == 'daily' else '每週'}重複" + (f"到 {repeat['until']}" if repeat.get("until") else "")
    display = "\n".join([f"已登記沒空：{schedule.clock(start, end)}{rule}，共 {len(times)} 次 (60 天內)", "-" * 40,
                         *[_line(t) for t in times[:5]], *(["…"] if len(times) > 5 else []), "-" * 40,
                         "這是你的私事，組員只會看到「忙碌」"])
    return make_envelope(AGENT, "add_busy", data={"item": item, "occurrences": len(times)}, display=display,
                         input_summary=f"登記沒空 {start}", arguments=args)


def add_event(args: dict) -> dict:
    user = _who()
    group_id = state_store.current_group()
    start = _time(args.get("start"))
    if not start:
        return error_envelope(AGENT, "add_event", "要有開始時間", args)
    end = _time(args.get("end")) or schedule.format_time(schedule.parse_time(start) + timedelta(hours=1))
    notify.progress("找出參加的人")
    names = split_names(args.get("people"))              # LLM 有時給一個字串 ("小明"、"nothing")，不是清單
    others = [state_store.member_id(group_id, n) for n in names]
    group_info = database.get_group(group_id)
    joined = user in group_info["members"] + group_info.get("faculty", [])
    if not joined and not others:                         # 管理員不是組員：只能幫組員排
        return make_envelope(AGENT, "add_event", status="needs_clarification",
                             display="你是管理員，不是這組的組員，不能當參加的人；要幫哪幾位組員排？", arguments=args)
    people = ([user] if joined else []) + others
    admin_note = [] if joined else ["你是管理員，不是組員，沒有把你加進參加的人 (只幫組員排)"]
    kind = "meeting" if args.get("kind") == "meeting" else "event"
    fields = {"kind": kind, "start": start, "end": end}
    if none_if_missing(args.get("location")):
        fields["location"] = args["location"]
    if kind == "meeting":                                 # 會議要在 3 天內回報成果
        fields.update(reports.meeting_fields(end))
    group = group_id if len(people) > 1 or not joined else None   # 只有自己就是私人行程
    notify.progress("存進行事曆，檢查時間衝突")
    item = account.add_assignment(user, none_if_missing(args.get("title")) or "行程", people, group, **fields)
    day_end = schedule.parse_time(end) + timedelta(minutes=1)
    clashes = [c for c in schedule.conflicts(people, schedule.parse_time(start), day_end)
               if item["id"] in (c["first"], c["second"])]
    names_of = {uid: account.display_name(uid) for uid in people}
    warnings = [f"{'、'.join(names_of[u] for u in c['users'])} 在 {schedule.clock(c['start'], c['end'])} 已經有別的事"
                for c in clashes]
    lines = [f"已排好{'會議' if kind == 'meeting' else '行程'}：{_line(item)}",
             f"參加：{'、'.join(names_of[u] for u in people)}"]
    if kind == "meeting":
        lines.append(f"結束後請在 {fields['report_due']} 前回報成果 (例如說「我們討論出…」)，才會算進小組貢獻度")
    return make_envelope(AGENT, "add_event", data={"item": item, "people": people}, display="\n".join(lines),
                         input_summary=f"排{kind} {start}", warnings=admin_note + warnings, arguments=args)


def _clock_arg(value, default: str) -> str:
    """LLM 給的 HH:MM (可以是 24:00)；"nothing" 用預設"""
    value = none_if_missing(value)
    if value is None:
        return default
    if value == "24:00":
        return value
    try:
        return datetime.strptime(value.strip(), "%H:%M").strftime("%H:%M")
    except ValueError:
        raise database.DataError(f"時間要是 HH:MM：{value}")


CHART_DAYS = 14                                          # 圖表最多畫幾天


def _days(first: str, last: str) -> list:
    """first ~ last 每一天 ("YYYY-MM-DD")，最多 CHART_DAYS 天"""
    day, end, result = datetime.fromisoformat(first).date(), datetime.fromisoformat(last).date(), []
    while day <= end and len(result) < CHART_DAYS:
        result.append(day.isoformat())
        day += timedelta(days=1)
    return result


def _free_rows(slots: list, first: str, last: str) -> list:
    """大家都有空的時段 → 時間軸每天一列 (沒有空的那天也列出來)"""
    rows = []
    for day in _days(first, last):
        segments = [{"from": charts.hhmm(s["start"], day), "to": charts.hhmm(s["end"], day), "kind": "free",
                     "text": schedule.clock(s["start"], s["end"])}
                    for s in slots if s["start"][:10] <= day <= s["end"][:10] and charts.hhmm(s["end"], day) != "00:00"]
        rows.append({"label": charts.day_label(day), "segments": segments})
    return rows


SCHEDULE_KINDS = {"busy": "busy", "meeting": "meeting"}  # 其他 (event、task…) 都算一般行程


def _schedule_rows(items: list, days: int) -> list:
    """my_schedule 的事 → 時間軸每天一列：有時段的畫一段，只有期限的畫一個點"""
    today = datetime.now().date().isoformat()
    last = (datetime.now().date() + timedelta(days=max(days, 1))).isoformat()   # 跟 schedule.upcoming 一樣算到第 days 天
    rows = []
    for day in _days(today, last):
        segments, marks = [], []
        for x in items:
            title = x.get("title") or ""
            if x["type"] == "due" and x["when"][:10] == day:
                marks.append({"at": "23:59", "text": f"期限：{title}", "kind": "due"})
            elif x["type"] == "event" and x["start"][:10] <= day <= x["end"][:10] and charts.hhmm(x["end"], day) != "00:00":
                segments.append({"from": charts.hhmm(x["start"], day), "to": charts.hhmm(x["end"], day),
                                 "kind": SCHEDULE_KINDS.get(x.get("kind"), "event"),
                                 "text": f"{schedule.clock(x['start'], x['end'])} {title}"})
        rows.append({"label": charts.day_label(day), "segments": segments, "marks": marks})
    return rows


@result_cache.cached("find_free_time", CACHE_SOURCES)
def find_free_time(args: dict) -> dict:
    group_id = state_store.current_group()
    today = datetime.now().date()
    start = _time(args.get("start_date")) or today.isoformat()
    end = _time(args.get("end_date")) or (today + timedelta(days=6)).isoformat()
    minutes = int(args.get("min_minutes") or 60)
    day_start = _clock_arg(args.get("from_time"), schedule.DAY_START)
    day_end = _clock_arg(args.get("to_time"), schedule.DAY_END)
    if day_end != "24:00" and day_end <= day_start:
        return error_envelope(AGENT, "find_free_time", f"結束時間 {day_end} 要比開始 {day_start} 晚", args)
    notify.progress(f"讀取每個組員的行程 (私事只算忙碌)，每天看 {day_start}~{day_end}")
    slots = schedule.group_free_time(group_id, start[:10], end[:10], bool(args.get("include_faculty")),
                                     day_start=day_start, day_end=day_end, min_minutes=minutes)
    slots = schedule.not_past(slots, minutes)
    notify.progress(f"找到 {len(slots)} 個大家都有空的時段")
    who = "整組和教授" if args.get("include_faculty") else "整組"
    lines = [f"{who}都有空的時間 ({start[:10]} ~ {end[:10]}，每天 {day_start}~{day_end}，至少 {minutes} 分鐘)", "-" * 40]
    lines += [f"{s['start'][:10]} {schedule.clock(s['start'], s['end'])} ({s['minutes']} 分鐘)"
              for s in slots[:FREE_LIMIT]] or ["(找不到大家都有空的時間)"]
    if len(slots) > FREE_LIMIT:
        lines.append(f"… 還有 {len(slots) - FREE_LIMIT} 個時段")
    chart = charts.timeline(f"{who}都有空的時間 (至少 {minutes} 分鐘)", _free_rows(slots, start[:10], end[:10]),
                            start=day_start, end=day_end)
    return make_envelope(AGENT, "find_free_time", data={"slots": slots, "charts": [chart]},
                         display="\n".join(lines + ["-" * 40]),
                         input_summary=f"找空閒時間 {start[:10]}~{end[:10]}", arguments=args)


@result_cache.cached("my_schedule", CACHE_SOURCES)
def my_schedule(args: dict) -> dict:
    user = _who()
    days = int(args.get("days") or 7)
    notify.progress("展開重複行程，排出接下來的事")
    everything = schedule.upcoming(user, limit=10 ** 6, days=days)
    shown = everything[:schedule.UPCOMING_LIMIT]
    lines = [f"你接下來 {days} 天的事：總共 {len(everything)} 件" +
             (f"，先列最近的 {len(shown)} 件" if len(everything) > len(shown) else ""), "-" * 40]
    lines += [f"{x['when']} | {x.get('title')}{' (期限)' if x['type'] == 'due' else ''}" for x in shown] or ["(沒有事)"]
    due_reports = [a for a in database.assignments_of_user(user)
                   if a.get("needs_report") and not a.get("report_id") and a.get("report_due")
                   and a.get("end", "") <= schedule.format_time(datetime.now())]
    if due_reports:
        lines += ["", "還沒回報成果的會議："] + [f"{a['title']} (期限 {a['report_due']})" for a in due_reports]
    chart = charts.timeline(f"你接下來 {days} 天的事", _schedule_rows(everything, days))
    return make_envelope(AGENT, "my_schedule", data={"total": len(everything), "items": shown,
                                                     "reports_due": [a["id"] for a in due_reports], "charts": [chart]},
                         display="\n".join(lines + ["-" * 40]), input_summary=f"查我的行程 ({days} 天)", arguments=args)


def set_available(args: dict) -> dict:
    user = _who()
    today = datetime.now().date()
    first = (_time(args.get("start_date")) or today.isoformat())[:10]
    last = (_time(args.get("end_date")) or (today + timedelta(days=6)).isoformat())[:10]
    if last < first:
        return error_envelope(AGENT, "set_available", "結束日期要在開始日期之後", args)
    free = [(_clock_arg(f.get("from"), "07:00"), _clock_arg(f.get("to"), "24:00"))
            for f in args.get("free_times") or [] if isinstance(f, dict)]
    if not free:
        return make_envelope(AGENT, "set_available", status="needs_clarification",
                             display="哪些時段有空？例如「只有下午有空」", arguments=args)
    busy = schedule.busy_complement(free)
    weekdays = parse_bool(args.get("weekdays_only"))      # bool("false")、bool("nothing") 都會是 True
    repeat = {"freq": "weekly", "weekdays": [0, 1, 2, 3, 4], "until": last} if weekdays \
        else {"freq": "daily", "until": last}
    notify.progress(f"其他時段登記沒空：{'、'.join(f'{a}~{b}' for a, b in busy) or '(全天有空)'}")
    start_day = schedule.parse_time(first).date()
    if weekdays:                                         # 第一次要落在平日
        while start_day.weekday() > 4:
            start_day += timedelta(days=1)
    items = []
    for a, b in busy:
        start = schedule.format_time(schedule.at_clock(start_day, a))
        end = schedule.format_time(schedule.at_clock(start_day, b))
        items.append(account.add_assignment(user, "沒空", [user], None, kind="busy", start=start, end=end,
                                            repeat=repeat if start_day.isoformat() < last else None))
    lines = [f"已登記：{'平日' if weekdays else '每天'} {'、'.join(f'{a}~{b}' for a, b in busy)} 沒空 ({first} ~ {last})",
             f"有空的時段：{'、'.join(f'{a}~{b}' for a, b in free)}",
             "組員看到的是「沒空」，看不到原因"]
    return make_envelope(AGENT, "set_available", data={"items": [i["id"] for i in items], "busy": busy},
                         display="\n".join(lines), input_summary=f"只有 {free} 有空", arguments=args)


def _overlaps(item: dict, day_first: str, day_last: str, from_hm: str, to_hm: str) -> bool:
    """這件事在 [day_first, day_last] 裡有沒有一次跟每天 from_hm~to_hm 重疊"""
    window_end = schedule.parse_time(day_last) + timedelta(days=1)
    for s, e in schedule.occurrences(item, day_first, window_end):
        lo, hi = schedule.at_clock(s.date(), from_hm), schedule.at_clock(s.date(), to_hm)
        if s < hi and e > lo:
            return True
    return False


def delete_schedule(args: dict) -> dict:
    user = _who()
    first = _time(args.get("start_date"))
    if not first:
        return make_envelope(AGENT, "delete_schedule", status="needs_clarification",
                             display="要刪哪一天 (或哪段日期) 的事？", arguments=args)
    first = first[:10]
    last = (_time(args.get("end_date")) or first)[:10]
    from_hm, to_hm = _clock_arg(args.get("from_time"), "00:00"), _clock_arg(args.get("to_time"), "24:00")
    word = none_if_missing(args.get("title"))
    notify.progress("找出這段時間的事")
    mine = [a for a in database.assignments_of_user(user) if a.get("start") and a.get("end")
            and (not word or word in a["title"]) and _overlaps(a, first, last, from_hm, to_hm)]
    if not mine:
        return make_envelope(AGENT, "delete_schedule", status="needs_clarification",
                             display=f"{first}~{last} 找不到{'「' + word + '」' if word else '你的事'}，要刪哪一件？",
                             arguments=args)
    titles = {a["title"] for a in mine}
    if not word and len(titles) > 1:
        return make_envelope(AGENT, "delete_schedule", status="needs_clarification",
                             display="這段時間有好幾件事，要刪哪一件？" + "、".join(sorted(titles)), arguments=args)
    notify.progress("刪除 (重複的事只刪這段，前後會變成兩串)")
    removed, skipped = 0, []
    for a in mine:
        if not account.can_edit(user, a):
            skipped.append(a["title"])
            continue
        removed += account.remove_occurrences(user, a["id"], first, last)
    warnings = [f"「{t}」是組長或教授排的，你不能刪" for t in skipped]
    lines = [f"已刪除 {first}{'~' + last if last != first else ''} 的「{'、'.join(sorted(titles))}」，共 {removed} 次"]
    return make_envelope(AGENT, "delete_schedule", data={"removed": removed, "titles": sorted(titles)},
                         display="\n".join(lines), input_summary=f"刪除 {first}~{last}", warnings=warnings,
                         arguments=args)


def _new_time(value, day: str):
    """新的時間：只給 HH:MM 就用 day 那天；"nothing" 回傳 None"""
    value = none_if_missing(value)
    if value is None:
        return None
    value = str(value).strip()
    if len(value) <= 5 and ":" in value:
        value = f"{day} {value}"
    return schedule.format_time(schedule.parse_time(value))


def edit_schedule(args: dict) -> dict:
    user = _who()
    day = (_time(args.get("date")) or "")[:10]
    if not day:
        return make_envelope(AGENT, "edit_schedule", status="needs_clarification", display="要改哪一天的事？",
                             arguments=args)
    word = none_if_missing(args.get("title"))
    notify.progress("找出那天你的事")
    mine = [a for a in database.assignments_of_user(user) if a.get("start") and a.get("end")
            and (not word or word in a["title"]) and _overlaps(a, day, day, "00:00", "24:00")]
    if len(mine) != 1:
        found = schedule.expand([a for a in database.assignments_of_user(user) if a.get("start")],
                                day, schedule.parse_time(day) + timedelta(days=1))
        lines = [_line(a) for a in found] or ["(那天沒有事)"]
        return make_envelope(AGENT, "edit_schedule", status="needs_clarification",
                             display=f"{day} 要改哪一件？(說標題)\n" + "\n".join(lines), arguments=args)
    item = mine[0]
    if not account.can_edit(user, item):
        raise account.NotAllowed(f"「{item['title']}」是組長或教授排的，你不能改")
    hit = schedule.occurrences(item, day, schedule.parse_time(day) + timedelta(days=1))[0]
    old_start, old_end = schedule.format_time(hit[0]), schedule.format_time(hit[1])
    every = bool(item.get("repeat")) and parse_bool(args.get("all_repeats"))
    start, end = _new_time(args.get("new_start"), day), _new_time(args.get("new_end"), day)
    if start and not end:                                    # 只改開始：長度不變
        end = schedule.format_time(schedule.parse_time(start) + (hit[1] - hit[0]))
    if end and not start:
        start = old_start
    fields = {}
    if start:
        if schedule.parse_time(end) <= schedule.parse_time(start):
            raise database.DataError(f"結束 {end} 要比開始 {start} 晚")
        if every:                                            # 全部都改：只換幾點，日期還是原本那串的
            base = item["start"][:10]
            length = schedule.parse_time(end) - schedule.parse_time(start)
            start = f"{base} {start[11:]}"
            end = schedule.format_time(schedule.parse_time(start) + length)
        fields.update(start=start, end=end)
    if none_if_missing(args.get("new_title")):
        fields["title"] = str(args["new_title"]).strip()
    if none_if_missing(args.get("new_location")):
        fields["location"] = str(args["new_location"]).strip()
    if not fields:
        return make_envelope(AGENT, "edit_schedule", status="needs_clarification",
                             display=f"「{item['title']}」要改成什麼？(時間、標題或地點)", arguments=args)
    notify.progress("修改" + ("整串重複的事" if every else "這一次" if item.get("repeat") else ""))
    if item.get("repeat") and not every:
        changed = account.edit_occurrences(user, item["id"], day, day, **fields)
    else:
        changed = account.edit_assignment(user, item["id"], **fields)
    lines = [f"已修改「{item['title']}」" + ("(每一次都改)" if every else f"({day} 這一次)" if item.get("repeat") else ""),
             f"原本：{old_start} ~ {old_end[11:]}" + (f" @ {item['location']}" if item.get("location") else "")]
    if start:
        lines.append(f"改成：{fields['start']} ~ {fields['end'][11:]}" if not every else f"改成：每次 {fields['start'][11:]} ~ {fields['end'][11:]}")
    if "title" in fields:
        lines.append(f"新標題：{fields['title']}")
    if "location" in fields:
        lines.append(f"新地點：{fields['location']}")
    return make_envelope(AGENT, "edit_schedule", data={"item": changed}, display="\n".join(lines),
                         input_summary=f"修改 {item['title']}", arguments=args)


@result_cache.cached("group_schedule", CACHE_SOURCES)
def group_schedule(args: dict) -> dict:
    user = _who()
    group_id = state_store.current_group()
    group = database.get_group(group_id)
    first = (_time(args.get("start_date")) or datetime.now().date().isoformat())[:10]
    days = max(min(int(args.get("days") or 7), CHART_DAYS), 1)
    last = (datetime.fromisoformat(first) + timedelta(days=days - 1)).date().isoformat()
    people = list(group["members"])
    notify.progress("讀每個組員的行程 (別人的私事只顯示忙碌)")
    events = account.calendar_events(user, people, first, schedule.parse_time(last) + timedelta(days=1))
    rows, lines = [], [f"全組 {first} ~ {last} 的行程 (別人的私事只顯示「忙碌」)", "-" * 40]
    for day in _days(first, last):
        for uid in people:
            segments = [{"from": charts.hhmm(e["start"], day), "to": charts.hhmm(e["end"], day),
                         "kind": SCHEDULE_KINDS.get(e.get("kind"), "event"),
                         "text": f"{schedule.clock(e['start'], e['end'])} {'忙碌' if e.get('busy') else e.get('title')}"}
                        for e in events if uid in e["owners"] and e["start"][:10] <= day <= e["end"][:10]
                        and charts.hhmm(e["end"], day) != "00:00"]
            if segments:
                rows.append({"label": f"{charts.day_label(day)} {(database.get_user(uid) or {}).get('name', uid)}",
                             "segments": segments})
    for e in events:
        who = "、".join(account.display_name(u) for u in e["owners"])
        lines.append(f"{e['start'][:10]} {schedule.clock(e['start'], e['end'])} | {'忙碌' if e.get('busy') else e.get('title')} | {who}")
    if len(lines) == 2:
        lines.append("(這段時間大家都沒有排事情)")
    chart = charts.timeline(f"全組的行程 {charts.day_label(first)} ~ {charts.day_label(last)}", rows)
    return make_envelope(AGENT, "group_schedule", data={"events": len(events), "charts": [chart] if rows else []},
                         display="\n".join(lines + ["-" * 40]), input_summary=f"看全組行程 {first}~{last}",
                         arguments=args)


HANDLERS = {"add_busy": add_busy, "add_event": add_event, "find_free_time": find_free_time, "my_schedule": my_schedule,
            "set_available": set_available, "delete_schedule": delete_schedule, "edit_schedule": edit_schedule,
            "group_schedule": group_schedule}

if __name__ == "__main__":
    run(AGENT, "calendar-agent", TOOLS, HANDLERS)
