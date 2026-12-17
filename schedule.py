"""
schedule.py  規則層：算時間 (展開重複行程、空閒時間、時間衝突、近期的事)

沒有畫面，資料都從 database.py 拿；網頁的行事曆和 MCP (例如找大家什麼時候有空) 都呼叫這裡。
這裡只算時間，「誰看得到」交給 account.visible_assignments (別人的私事只顯示忙碌)。

時間格式 (跟 database 一樣)：
  start、end   "YYYY-MM-DD HH:MM"    有開始和結束的才算「佔用時間」(行程、會議、沒空的時段)
  due          "YYYY-MM-DD"          只有期限的工作不佔用時間，但會出現在近期的事
重複規則 repeat (放在事情的 repeat 欄位，dict)：
  {"freq": "daily"}                                         每天
  {"freq": "daily", "until": "2026-12-13"}                  每天，到 12/13 (含)
  {"freq": "weekly", "weekdays": [0, 2]}                    每週一、三 (0 是週一 … 6 是週日)
  {"freq": "weekly", "interval": 2, "count": 5}             每兩週一次，共 5 次
  時間 (幾點到幾點) 用事情本身的 start、end，例如「這週每天 08:00-12:00」：
  start "2026-12-07 08:00"、end "2026-12-07 12:00"、repeat {"freq": "daily", "until": "2026-12-13"}
  repeat 不是這種格式 (例如一句中文) 就當作不重複，結果會標 repeat_unknown
沒說幾點時的預設時段 (PERIODS)：早上 07:00-12:00、中午 12:00-13:30、下午 13:30-18:00、晚上 19:30-24:00
  24:00 存成隔天 00:00 (顯示時用 clock 換回 24:00)
「只有下午有空」：busy_complement 算出一天 07:00~24:00 裡其他的時段 (登記成沒空)

自我測試：python test_schedule.py
"""
import re
from datetime import date, datetime, time, timedelta

import database

TIME_FORMAT = "%Y-%m-%d %H:%M"
DATE_FORMAT = "%Y-%m-%d"
DAY_START, DAY_END = "08:00", "22:00"   # 找空閒時間時，一天從幾點算到幾點
MIN_MINUTES = 30                         # 空閒時間至少要幾分鐘才列出來
UPCOMING_LIMIT = 10                      # 近期的事最多幾筆
MAX_OCCURRENCES = 1000                   # 一個重複行程最多展開幾次 (保險，避免寫錯規則跑不完)
FINISHED = {"approved", "done"}          # 已經完成的工作不算進近期的事
PERIODS = {                              # 沒說幾點時的預設時段 (上午當作早上)
    "早上": ("07:00", "12:00"), "上午": ("07:00", "12:00"), "中午": ("12:00", "13:30"),
    "下午": ("13:30", "18:00"), "晚上": ("19:30", "24:00"),
}


# ===== 1. 時間 =====
def parse_time(value):
    """字串轉成 datetime："YYYY-MM-DD HH:MM" 或 "YYYY-MM-DD" (當天 00:00)；本來就是 datetime 直接回傳"""
    if isinstance(value, datetime):
        return value
    if isinstance(value, date):
        return datetime.combine(value, time())
    text = str(value).strip()
    if text.endswith(" 24:00"):                          # 「一整天」LLM 常寫 24:00 → 隔天 00:00 (datetime 沒有 24 點)
        return parse_time(text[:-6]) + timedelta(days=1)
    try:
        return datetime.strptime(text, TIME_FORMAT)
    except ValueError:
        try:
            return datetime.strptime(text, DATE_FORMAT)
        except ValueError:
            raise database.DataError(f"時間格式要是 YYYY-MM-DD HH:MM 或 YYYY-MM-DD：{text}")


def format_time(dt: datetime) -> str:
    return dt.strftime(TIME_FORMAT)


def find_periods(text: str) -> list:
    """原話裡的時段字 (早上、中午、下午、晚上…)，照出現的順序"""
    hits = sorted((m.start(), word) for word in PERIODS for m in re.finditer(word, text or ""))
    return [word for _, word in hits]


def period_hours(first: str, last: str = None) -> tuple:
    """從 first 時段開始、到 last 時段結束的 (HH:MM, HH:MM)；last 比 first 早 (例如「晚上到早上」) 就只用 first"""
    start_hm, end_hm = PERIODS[first][0], PERIODS[last or first][1]
    if end_hm <= start_hm:
        end_hm = PERIODS[first][1]
    return start_hm, end_hm


def at_clock(day, hm: str) -> datetime:
    """某一天的 HH:MM；"24:00" 是隔天 00:00"""
    d = parse_time(day).date()
    if hm == "24:00":
        return datetime.combine(d + timedelta(days=1), time())
    return datetime.combine(d, datetime.strptime(hm, "%H:%M").time())


def period_range(day, first: str, last: str = None) -> tuple:
    """某一天從 first 時段開始、到 last 時段結束的 (start, end) 字串 (沒給 last 就是同一個時段)；24:00 換成隔天 00:00"""
    start_hm, end_hm = period_hours(first, last)
    return format_time(at_clock(day, start_hm)), format_time(at_clock(day, end_hm))


def clock(start, end) -> str:
    """顯示用的時間範圍，例如 12:00~13:30；結束在隔天 00:00 時顯示 24:00"""
    s, e = parse_time(start), parse_time(end)
    end_text = "24:00" if e.time() == time() and e.date() > s.date() else f"{e:%H:%M}"
    return f"{s:%H:%M}~{end_text}"


def _day_range(start_date, end_date):
    """把 start_date 到 end_date (都含) 的每一天列出來"""
    day, last = parse_time(start_date).date(), parse_time(end_date).date()
    while day <= last:
        yield day
        day += timedelta(days=1)


# ===== 2. 展開重複行程 =====
def _repeat_rule(repeat):
    """repeat 是合格的規則就回傳 dict，不是 (沒有、或是一句文字) 回傳 None"""
    if isinstance(repeat, dict) and repeat.get("freq") in ("daily", "weekly"):
        return repeat
    return None


def occurrences(assignment: dict, start, end) -> list:
    """
    這件事在 [start, end) 這段時間裡佔用的時段 (重複的會展開成好幾段)；
    沒有 start、end 的事 (只有期限的工作) 不佔用時間，回傳 []
    """
    if not assignment.get("start") or not assignment.get("end"):
        return []
    first, first_end = parse_time(assignment["start"]), parse_time(assignment["end"])
    window_start, window_end = parse_time(start), parse_time(end)
    length = first_end - first
    rule = _repeat_rule(assignment.get("repeat"))
    if rule is None:                                    # 不重複：有重疊就回傳這一段
        return [(first, first_end)] if first < window_end and first_end > window_start else []
    interval = max(int(rule.get("interval") or 1), 1)
    weekdays = set(rule.get("weekdays") or [])
    until = parse_time(rule["until"]).date() if rule.get("until") else None
    count = int(rule["count"]) if rule.get("count") else None
    result, made, day = [], 0, first.date()
    week_start = first.date() - timedelta(days=first.weekday())     # 第一次那週的週一
    while made < MAX_OCCURRENCES:
        if (until and day > until) or (count and made >= count):
            break
        begin = datetime.combine(day, first.time())
        if begin >= window_end:
            break
        days_from_first = (day - first.date()).days
        if rule["freq"] == "daily":
            hit = days_from_first % interval == 0
        elif weekdays:                                  # 每週的某幾天
            hit = day.weekday() in weekdays and ((day - week_start).days // 7) % interval == 0
        else:                                           # 每週同一天
            hit = days_from_first % (7 * interval) == 0
        if hit:
            made += 1                                   # 窗口之前的也要算次數 (count 才會對)
            if begin + length > window_start:
                result.append((begin, begin + length))
        day += timedelta(days=1)
    return result


def expand(assignments: list, start, end) -> list:
    """
    把好幾件事在 [start, end) 裡的每一次都列出來 (行事曆用)，照開始時間排序。
    每一筆是原本的事情加上這一次的 start、end，多了 occurrence (第幾次，從 1 開始)
    """
    result = []
    for a in assignments:
        times = occurrences(a, start, end)
        for n, (s, e) in enumerate(times, 1):
            item = {**a, "start": format_time(s), "end": format_time(e), "occurrence": n}
            if a.get("repeat") and _repeat_rule(a["repeat"]) is None:
                item["repeat_unknown"] = True           # 看不懂的重複規則，只算第一次
            result.append(item)
    return sorted(result, key=lambda x: (x["start"], x.get("id") or ""))


# ===== 3. 空閒時間 =====
def merge_busy(intervals: list) -> list:
    """把重疊或相連的忙碌時段合併：[(8,10), (9,11), (13,14)] → [(8,11), (13,14)]"""
    merged = []
    for s, e in sorted(intervals):
        if merged and s <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], e))
        else:
            merged.append((s, e))
    return merged


def free_slots(busy: list, start_date, end_date, day_start: str = DAY_START, day_end: str = DAY_END,
               min_minutes: int = MIN_MINUTES) -> list:
    """
    從忙碌時段 [(開始, 結束), ...] 算出每天 day_start 到 day_end 之間的空閒時段；
    少於 min_minutes 分鐘的不列。day_end 可以是 "24:00" (到半夜)
    """
    busy = merge_busy(busy)
    slots = []
    for day in _day_range(start_date, end_date):
        cursor, close = at_clock(day, day_start), at_clock(day, day_end)
        for s, e in busy:
            if e <= cursor or s >= close:
                continue
            if s > cursor:
                slots.append((cursor, s))
            cursor = max(cursor, e)
        if cursor < close:
            slots.append((cursor, close))
    return [{"start": format_time(s), "end": format_time(e), "minutes": int((e - s).total_seconds() // 60)}
            for s, e in slots if (e - s) >= timedelta(minutes=min_minutes)]


def not_past(slots: list, min_minutes: int = MIN_MINUTES, now=None) -> list:
    """已經過去的空閒時段不列；今天正在進行的從現在開始算 (往後取整到 10 分鐘)，剩下不到 min_minutes 也不列"""
    now = parse_time(now) if now else datetime.now().replace(second=0, microsecond=0)
    now += timedelta(minutes=-now.minute % 10)
    result = []
    for s in slots:
        start, end = max(parse_time(s["start"]), now), parse_time(s["end"])
        if (end - start) >= timedelta(minutes=min_minutes):
            result.append({"start": format_time(start), "end": s["end"],
                           "minutes": int((end - start).total_seconds() // 60)})
    return result


def busy_complement(free: list, day_start: str = "07:00", day_end: str = "24:00") -> list:
    """
    一天裡 day_start~day_end 扣掉有空的時段 free [(HH:MM, HH:MM), ...]，剩下的就是沒空的時段
    例如只有下午有空 [("13:30", "18:00")] → [("07:00", "13:30"), ("18:00", "24:00")]
    """
    def minutes(hm):
        return 24 * 60 if hm == "24:00" else int(hm[:2]) * 60 + int(hm[3:5])

    def hm(m):
        return "24:00" if m >= 24 * 60 else f"{m // 60:02d}:{m % 60:02d}"
    result, cursor, stop = [], minutes(day_start), minutes(day_end)
    for s, e in sorted((minutes(a), minutes(b)) for a, b in free):
        if s > cursor:
            result.append((hm(cursor), hm(min(s, stop))))
        cursor = max(cursor, e)
        if cursor >= stop:
            break
    if cursor < stop:
        result.append((hm(cursor), hm(stop)))
    return [(a, b) for a, b in result if a < b or b == "24:00"]


def _busy_of(user_ids, start, end) -> list:
    """這些人在 [start, end) 的所有忙碌時段 (每個人的事情都展開)"""
    seen, busy = set(), []
    for uid in user_ids:
        for a in database.assignments_of_user(uid):
            if a["id"] in seen:                         # 好幾個人都有的事只算一次
                continue
            seen.add(a["id"])
            busy += occurrences(a, start, end)
    return busy


def common_free_time(user_ids: list, start_date, end_date, day_start: str = DAY_START,
                     day_end: str = DAY_END, min_minutes: int = MIN_MINUTES) -> list:
    """這些人「全部都有空」的時段 (排會議用)"""
    window_end = parse_time(end_date) + timedelta(days=1)          # end_date 當天也要算
    busy = _busy_of(user_ids, parse_time(start_date), window_end)
    return free_slots(busy, start_date, end_date, day_start, day_end, min_minutes)


def group_free_time(group_id: str, start_date, end_date, include_faculty: bool = False,
                    day_start: str = DAY_START, day_end: str = DAY_END, min_minutes: int = MIN_MINUTES) -> list:
    """整組都有空的時段；include_faculty=True 時連教授一起算 (要找教授開會)"""
    group = database.get_group(group_id)
    if group is None:
        raise database.DataError("找不到小組", 404)
    people = list(group["members"]) + (list(group.get("faculty", [])) if include_faculty else [])
    return common_free_time(people, start_date, end_date, day_start, day_end, min_minutes)


# ===== 4. 時間衝突 =====
def conflicts(user_ids: list, start, end) -> list:
    """
    這些人在 [start, end) 裡的時間衝突：兩件事時間重疊、而且有同一個人要參加。
    回傳 [{first, second, users, start, end}]，first、second 是兩件事的 ID，start、end 是重疊的那段
    """
    people, items = {}, {}                              # 事情 ID → 這些人裡有誰參加；事情 ID → 事情
    for uid in user_ids:
        for a in database.assignments_of_user(uid):
            people.setdefault(a["id"], set()).add(uid)
            items[a["id"]] = a
    slots = sorted((s, e, aid) for aid, a in items.items() for s, e in occurrences(a, start, end))
    found, active = {}, []                              # active：還沒結束的時段 (掃描線)
    for s, e, aid in slots:
        active = [x for x in active if x[1] > s]        # 已經結束的拿掉
        for s2, e2, aid2 in active:
            shared = people[aid] & people[aid2]
            if aid2 != aid and shared:
                key = tuple(sorted((aid, aid2))) + (format_time(max(s, s2)),)
                found[key] = {"first": key[0], "second": key[1], "users": sorted(shared),
                              "start": format_time(max(s, s2)), "end": format_time(min(e, e2))}
        active.append((s, e, aid))
    return sorted(found.values(), key=lambda c: (c["start"], c["first"], c["second"]))


def group_conflicts(group_id: str, start, end) -> list:
    """
    小組行事曆要標出來的衝突：至少有一件是這組的事 (跟組員自己的事撞到，或兩件小組的事撞到)；
    組員兩件私事互撞不算 (那是他自己的行事曆的事)
    """
    group = database.get_group(group_id)
    if group is None:
        raise database.DataError("找不到小組", 404)
    ours = {a["id"] for a in database.assignments_of_group(group_id)}
    people = list(group["members"]) + list(group.get("faculty", []))
    return [c for c in conflicts(people, start, end) if c["first"] in ours or c["second"] in ours]


# ===== 5. 近期的事 =====
def upcoming(user_id: str, now=None, limit: int = UPCOMING_LIMIT, days: int = 30) -> list:
    """
    這個人接下來的事，最多 limit 筆 (首頁用)：還沒結束的行程 (重複的展開)，加上還沒完成、期限還沒過的工作。
    每筆多了 when (排序用的時間) 和 type (event 有時段 / due 只有期限)
    """
    now = parse_time(now) if now else datetime.now().replace(second=0, microsecond=0)
    until = now + timedelta(days=days)
    result = []
    for a in database.assignments_of_user(user_id):
        if a.get("start") and a.get("end"):
            for item in expand([a], now, until):
                result.append({**item, "when": item["start"], "type": "event"})
        elif a.get("due") and a.get("status") not in FINISHED:
            due = parse_time(a["due"])
            if now.date() <= due.date() <= until.date():
                result.append({**a, "when": a["due"] + " 23:59", "type": "due"})
    return sorted(result, key=lambda x: x["when"])[:max(int(limit), 0)]