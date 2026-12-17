"""
precheck.py  呼叫前檢查 (Pre-check)

在 team_client.py 把模型填好的參數送進 MCP tool 之前執行，分兩層：

1. 呼叫模型前：date_hint(user_input) 先用 Python 把原話裡的相對日期換算好，
   放進 prompt，讓模型直接照抄日期。
2. 呼叫 tool 前：run_precheck(tool, args, user_input) 比對模型填入的
   人名、地點、日期與使用者原話；資料不符或必填欄位缺漏時，當場詢問使用者，
   補好後才回傳可以送出的參數。使用者輸入「取消」則回傳 None，這次不呼叫 tool。

日期規則：
  - 一週從週一開始。「這週五」= 本週週五，「下週五」= 下一個日曆週的週五，「下下週五」再加一週。
  - 單獨說「週五」= 今天或之後最近的週五。
  - 「今天」可用環境變數 PROGRESS_TODAY=YYYY-MM-DD 固定 (與 progress_server 共用)。

自我測試：python test_precheck.py
"""
import calendar
import json
import os
import re
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from pathlib import Path

from common import none_if_missing, split_names

BASE_DIR = Path(__file__).parent
STATE_FILE = BASE_DIR / "project_state.json"

CANCEL_WORDS = {"取消", "cancel", "q"}
SELF_WORDS = {"我", "我們", "自己", "本人", "i", "me", "myself", "we", "us"}
WEEKDAY_CN = "一二三四五六日"
WEEKDAY_EN = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]


# ===== 0. 今天 =====
def get_today() -> date:
    override = os.getenv("PROGRESS_TODAY")
    return date.fromisoformat(override) if override else date.today()


# ===== 1. 中文數字 =====
_CN_DIGITS = {"零": 0, "〇": 0, "一": 1, "二": 2, "兩": 2, "三": 3, "四": 4,
              "五": 5, "六": 6, "七": 7, "八": 8, "九": 9}
NUM = r"[0-9０-９零〇一二兩三四五六七八九十]+"


def cn2int(text: str):
    """'12'、'十二'、'二十五'、'兩' -> int；看不懂回傳 None"""
    text = text.translate(str.maketrans("０１２３４５６７８９", "0123456789"))
    if text.isdigit():
        return int(text)
    if "十" in text:
        left, _, right = text.partition("十")
        tens = _CN_DIGITS.get(left, None) if left else 1
        ones = _CN_DIGITS.get(right, None) if right else 0
        if tens is None or ones is None:
            return None
        return tens * 10 + ones
    if len(text) == 1 and text in _CN_DIGITS:
        return _CN_DIGITS[text]
    return None


# ===== 2. 從文字找出日期與時間 =====
@dataclass
class DateHit:
    phrase: str   # 原話中的片語，例如「下週五」
    value: date


@dataclass
class TimeHit:
    phrase: str   # 例如「下午兩點半」
    hour: int
    minute: int

    @property
    def hhmm(self) -> str:
        return f"{self.hour:02d}:{self.minute:02d}"


WEEK_WORD = r"(?:週|周|星期|禮拜|礼拜)"
DAY_CHAR = r"([一二三四五六日天])"

# 沒辦法換算成單一日期的模糊說法
VAGUE_PATTERNS = [
    rf"下下?{WEEK_WORD}(?![一二三四五六日天])",   # 「下週」沒說星期幾
    rf"(?:這|本){WEEK_WORD}(?![一二三四五六日天末])",
    r"月初", r"月中", r"最近", r"改天", r"之後", r"過幾天", r"近期", r"盡快", r"儘快",
]


def _weekday_index(ch: str) -> int:
    return 6 if ch in "日天" else WEEKDAY_CN.index(ch)


def _safe_date(y, m, d):
    try:
        return date(y, m, d)
    except ValueError:
        return None


def find_dates(text: str, today: date = None) -> list:
    """回傳原話中可以換算成單一日期的片語 (依出現位置排序)"""
    today = today or get_today()
    monday = today - timedelta(days=today.weekday())
    hits = []   # (position, DateHit)
    used = []   # 已經匹配過的位置區間，避免「下週五」又被「週五」再算一次

    def add(m, value):
        if value is None:
            return
        span = m.span()
        if any(s < span[1] and span[0] < e for s, e in used):
            return
        used.append(span)
        hits.append((span[0], DateHit(m.group(0), value)))

    # 完整日期：2026-12-11、2026/12/11
    for m in re.finditer(r"(\d{4})[-/.](\d{1,2})[-/.](\d{1,2})", text):
        add(m, _safe_date(int(m.group(1)), int(m.group(2)), int(m.group(3))))

    # 下下週五 / 下週五 / 這週五 / 本週五 / 這週末
    for m in re.finditer(rf"(下下|下|這|本|这){WEEK_WORD}{DAY_CHAR}", text):
        offset = {"下下": 14, "下": 7}.get(m.group(1), 0)
        add(m, monday + timedelta(days=offset + _weekday_index(m.group(2))))
    for m in re.finditer(rf"(下下|下|這|本){WEEK_WORD}末", text):
        offset = {"下下": 14, "下": 7}.get(m.group(1), 0)
        add(m, monday + timedelta(days=offset + 5))

    # 下個月 N 號
    for m in re.finditer(rf"下(?:個)?月({NUM})[號号日]", text):
        n = cn2int(m.group(1))
        y, mo = (today.year + 1, 1) if today.month == 12 else (today.year, today.month + 1)
        add(m, _safe_date(y, mo, n) if n else None)

    # M/D、M月D日 / M月D號
    for m in re.finditer(rf"(?<![\d/])(\d{{1,2}})/(\d{{1,2}})(?![\d/])", text):
        add(m, _resolve_month_day(int(m.group(1)), int(m.group(2)), today))
    for m in re.finditer(rf"({NUM})月({NUM})[日號号]?", text):
        mo, d = cn2int(m.group(1)), cn2int(m.group(2))
        add(m, _resolve_month_day(mo, d, today) if mo and d else None)

    # 月底
    for m in re.finditer(r"(下(?:個)?月|這個月|本月)?月底", text):
        y, mo = today.year, today.month
        if m.group(1) and m.group(1).startswith("下"):
            y, mo = (y + 1, 1) if mo == 12 else (y, mo + 1)
        add(m, date(y, mo, calendar.monthrange(y, mo)[1]))

    # 今天、明天、後天、大後天、昨天、前天
    rel = {"大後天": 3, "大后天": 3, "後天": 2, "后天": 2, "明天": 1, "明日": 1,
           "今天": 0, "今日": 0, "昨天": -1, "前天": -2}
    for word, delta in rel.items():
        for m in re.finditer(word, text):
            add(m, today + timedelta(days=delta))

    # N 天後 / N 週後
    for m in re.finditer(rf"({NUM})\s*天(?:後|后|之後|以後)", text):
        n = cn2int(m.group(1))
        add(m, today + timedelta(days=n) if n is not None else None)
    for m in re.finditer(rf"({NUM})\s*(?:週|周|個禮拜|個星期)(?:後|后|之後|以後)", text):
        n = cn2int(m.group(1))
        add(m, today + timedelta(weeks=n) if n is not None else None)

    # 單獨的「週五」：今天或之後最近的那一天
    for m in re.finditer(rf"{WEEK_WORD}{DAY_CHAR}", text):
        target = _weekday_index(m.group(1))
        add(m, today + timedelta(days=(target - today.weekday()) % 7))

    # 單獨的「N 號」：這個月；已經過了就算下個月
    for m in re.finditer(rf"(?<![月\d])({NUM})[號号]", text):
        n = cn2int(m.group(1))
        if not n:
            continue
        value = _safe_date(today.year, today.month, n)
        if value and value < today:
            y, mo = (today.year + 1, 1) if today.month == 12 else (today.year, today.month + 1)
            value = _safe_date(y, mo, n)
        add(m, value)

    hits.sort(key=lambda x: x[0])
    return [h for _, h in hits]


def _resolve_month_day(mo, d, today):
    """沒寫年份的 M/D：今年；若比今天早超過 30 天，視為明年 (例如 12 月說 1/5)"""
    value = _safe_date(today.year, mo, d)
    if value and (today - value).days > 30:
        value = _safe_date(today.year + 1, mo, d)
    return value


def find_vague(text: str) -> list:
    """原話中無法換算成確切日期的說法，例如「下週」「月初」"""
    out = []
    for p in VAGUE_PATTERNS:
        out += [m.group(0) for m in re.finditer(p, text)]
    return out


def find_times(text: str) -> list:
    """找出時間：14:00、下午兩點半、晚上 7 點 15 分"""
    hits = []
    for m in re.finditer(r"(?<!\d)([01]?\d|2[0-3])[:：]([0-5]\d)(?!\d)", text):
        hits.append((m.start(), TimeHit(m.group(0), int(m.group(1)), int(m.group(2)))))
    pattern = rf"(凌晨|早上|上午|中午|下午|傍晚|晚上)?\s*({NUM})\s*[點点](半|({NUM})\s*分)?"
    for m in re.finditer(pattern, text):
        hour = cn2int(m.group(2))
        if hour is None or hour > 24:
            continue
        minute = 30 if m.group(3) == "半" else (cn2int(m.group(4)) if m.group(4) else 0)
        if minute is None or minute > 59:
            continue
        period = m.group(1)
        if period in ("下午", "傍晚", "晚上") and hour < 12:
            hour += 12
        elif period == "中午" and hour < 6:
            hour += 12
        hits.append((m.start(), TimeHit(m.group(0).strip(), hour % 24, minute)))
    hits.sort(key=lambda x: x[0])
    return [h for _, h in hits]


def date_hint(user_input: str, today: date = None) -> str:
    """呼叫模型前放進 system prompt 的換算結果；沒有日期時回傳空字串"""
    today = today or get_today()
    hits = find_dates(user_input, today)
    if not hits:
        return ""
    lines = ["Dates in the user's message, already computed by the program. "
             "Use these exact dates and do not calculate dates yourself:"]
    for h in hits:
        lines.append(f"- 「{h.phrase}」 = {h.value:%Y-%m-%d} ({WEEKDAY_EN[h.value.weekday()]})")
    return "\n".join(lines)


# ===== 3. 每個 tool 要檢查的欄位 =====
@dataclass
class Field:
    name: str
    label: str        # 問使用者時顯示的中文名稱
    kind: str         # "name" | "names" | "place" | "date" | "datetime"
    required: bool = False


FIELD_SPECS = {
    "save_meeting": [
        Field("start_time", "會議開始時間", "datetime", required=True),
        Field("end_time", "會議結束時間", "datetime"),
        Field("location", "會議地點", "place", required=True),
        Field("members", "會議成員", "names", required=True),
    ],
    "add_task": [
        Field("owner", "任務負責人", "name", required=True),
        Field("due", "任務期限", "date", required=True),
    ],
    "get_progress_report": [
        Field("owner", "查詢對象", "name"),
    ],
    "mediate_conflict": [
        Field("parties", "衝突成員", "names"),
    ],
}
# assign_tasks 的負責人在 assignments 陣列裡，另外處理 (見 _check_assign)


@dataclass
class Issue:
    field: str            # 參數名稱；names 類型會加上索引，例如 members[1]
    label: str
    kind: str             # missing | self | name_mismatch | place_mismatch | date_mismatch | date_unsupported | time_missing | format
    message: str
    suggestion: str = None   # 直接按 Enter 時採用的值
    required: bool = False
    item: str = None         # names 類型中有問題的那個名字

    def to_log(self) -> dict:
        """寫進執行紀錄用：只記欄位與問題種類，不記原話與人名"""
        return {"field": self.field, "kind": self.kind}


def _in_text(value: str, text: str) -> bool:
    return value.replace(" ", "") in text.replace(" ", "")


def _parse_date_value(value):
    try:
        return date.fromisoformat(str(value).strip()[:10])
    except ValueError:
        return None


def _parse_datetime_value(value):
    text = str(value).strip().replace("T", " ")
    for fmt in ("%Y-%m-%d %H:%M", "%Y-%m-%d %H:%M:%S"):
        try:
            return datetime.strptime(text, fmt)
        except ValueError:
            pass
    return None


def _check_name(f: Field, value, text, known_names=()) -> list:
    v = none_if_missing(value)
    if v is None:
        if f.required:
            return [Issue(f.name, f.label, "missing", f"原話沒有提到{f.label}", required=True)]
        return []
    if v.lower() in SELF_WORDS:
        return [Issue(f.name, f.label, "self", f"{f.label}是「{v}」，需要真實姓名",
                      required=f.required, item=v)]
    if not _in_text(v, text) and v not in known_names:
        return [Issue(f.name, f.label, "name_mismatch", f"原話裡沒有「{v}」這個名字",
                      required=f.required, item=v)]
    return []


def _check_names(f: Field, value, text, known_names=()) -> list:
    names = split_names(value)
    if not names:
        if f.required:
            return [Issue(f.name, f.label, "missing", f"原話沒有提到{f.label}", required=True)]
        return []
    issues = []
    for i, n in enumerate(names):
        sub = Field(f"{f.name}[{i}]", f.label, "name")
        for iss in _check_name(sub, n, text, known_names):
            iss.required = False   # 單一名字可以刪掉，整個欄位空了才算缺漏
            issues.append(iss)
    return issues


def _check_place(f: Field, value, text) -> list:
    v = none_if_missing(value)
    if v is None:
        if f.required:
            return [Issue(f.name, f.label, "missing", f"原話沒有提到{f.label}", required=True)]
        return []
    if not _in_text(v, text):
        return [Issue(f.name, f.label, "place_mismatch", f"原話裡沒有「{v}」這個地點",
                      required=f.required)]
    return []


def _check_date(f: Field, value, text, today) -> list:
    v = none_if_missing(value)
    dates = find_dates(text, today)
    expected = sorted({h.value for h in dates})
    suggestion = f"{expected[0]:%Y-%m-%d}" if len(expected) == 1 else None
    if v is None:
        if f.required:
            return [Issue(f.name, f.label, "missing", f"原話沒有提到{f.label}",
                          suggestion=suggestion, required=True)]
        return []
    got = _parse_date_value(v)
    if got is None:
        return [Issue(f.name, f.label, "format", f"{f.label}「{v}」不是 YYYY-MM-DD 格式",
                      suggestion=suggestion, required=f.required)]
    if got in expected:
        return []
    if expected:
        phrases = "、".join(f"「{h.phrase}」={h.value:%Y-%m-%d}" for h in dates)
        msg = f"模型填 {got:%Y-%m-%d}，依原話換算應為 {phrases}"
        return [Issue(f.name, f.label, "date_mismatch", msg, suggestion=suggestion, required=f.required)]
    vague = find_vague(text)
    if vague:
        msg = f"模型填 {got:%Y-%m-%d}，原話只說「{'、'.join(vague)}」，無法確定是哪一天"
    else:
        msg = f"模型填 {got:%Y-%m-%d}，原話沒有提到日期"
    return [Issue(f.name, f.label, "date_unsupported", msg, required=f.required)]


def _check_datetime(f: Field, value, text, today, start_issue_free=True) -> list:
    v = none_if_missing(value)
    dates = find_dates(text, today)
    times = find_times(text)
    expected_dates = sorted({h.value for h in dates})
    expected_times = [t.hhmm for t in times]
    # 結束時間要有第二個時間點才算原話有提到
    if f.name == "end_time":
        expected_times = expected_times[1:]
    suggestion = None
    if len(expected_dates) == 1 and len(expected_times) == 1:
        suggestion = f"{expected_dates[0]:%Y-%m-%d} {expected_times[0]}"

    if v is None:
        if f.required:
            return [Issue(f.name, f.label, "missing", f"原話沒有提到{f.label}",
                          suggestion=suggestion, required=True)]
        return []
    got = _parse_datetime_value(v)
    if got is None:
        return [Issue(f.name, f.label, "format", f"{f.label}「{v}」不是 YYYY-MM-DD HH:MM 格式",
                      suggestion=suggestion, required=f.required)]

    date_ok = got.date() in expected_dates
    time_ok = f"{got:%H:%M}" in expected_times
    if date_ok and time_ok:
        return []
    if not expected_dates:
        vague = find_vague(text)
        if vague:
            msg = f"模型填 {got:%Y-%m-%d %H:%M}，原話只說「{'、'.join(vague)}」，無法確定是哪一天"
        else:
            msg = f"模型填 {got:%Y-%m-%d %H:%M}，原話沒有提到日期"
        return [Issue(f.name, f.label, "date_unsupported", msg, required=f.required)]
    if not date_ok:
        phrases = "、".join(f"「{h.phrase}」={h.value:%Y-%m-%d}" for h in dates)
        msg = f"模型填 {got:%Y-%m-%d %H:%M}，依原話換算日期應為 {phrases}"
        return [Issue(f.name, f.label, "date_mismatch", msg, suggestion=suggestion, required=f.required)]
    if not expected_times:
        msg = f"模型填 {got:%Y-%m-%d %H:%M}，原話沒有提到幾點"
        return [Issue(f.name, f.label, "time_missing", msg, required=f.required)]
    msg = f"模型填 {got:%H:%M}，原話提到的時間是 {'、'.join(expected_times)}"
    return [Issue(f.name, f.label, "date_mismatch", msg, suggestion=suggestion, required=f.required)]


def load_known_names() -> set:
    """assign_tasks 會依 project_state.json 的成員名單分工，那些名字也算有來源"""
    try:  # 改：名單透過 database 的 API 拿 (state_store.py)，不讀 project_state.json
        import state_store
        group = state_store.current_group()
        return {m["name"] for m in state_store.state_of_group(group)["members"] if m.get("name")}
    except ImportError:
        pass
    except ValueError:  # 例如還沒有小組，或有好幾個小組、不知道是哪一組：當作沒有名單
        return set()
    try:
        state = json.loads(STATE_FILE.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return set()
    names = set()
    for m in state.get("members", []):
        if isinstance(m, dict) and m.get("name"):
            names.add(str(m["name"]).strip())
        elif isinstance(m, str):
            names.add(m.strip())
    return names


def _check_assign(args: dict, text: str, known_names) -> list:
    issues = []
    for i, a in enumerate(args.get("assignments") or []):
        if not isinstance(a, dict):
            continue
        f = Field(f"assignments[{i}].owner", "分派對象", "name", required=True)
        issues += _check_name(f, a.get("owner"), text, known_names)
    return issues


def check_args(tool: str, args: dict, user_input: str, today: date = None,
               skip: set = frozenset(), known_names=None) -> list:
    """只檢查，不修改；回傳 Issue 清單，空清單代表通過"""
    today = today or get_today()
    if tool == "assign_tasks":
        names = load_known_names() if known_names is None else known_names
        return [i for i in _check_assign(args, user_input, names) if i.field not in skip]

    issues = []
    for f in FIELD_SPECS.get(tool, []):
        if f.name in skip:
            continue
        value = args.get(f.name)
        if f.kind == "name":
            issues += _check_name(f, value, user_input)
        elif f.kind == "names":
            issues += [i for i in _check_names(f, value, user_input) if i.field not in skip]
        elif f.kind == "place":
            issues += _check_place(f, value, user_input)
        elif f.kind == "date":
            issues += _check_date(f, value, user_input, today)
        elif f.kind == "datetime":
            issues += _check_datetime(f, value, user_input, today)
    flagged = {i.field.split("[")[0] for i in issues}
    issues += _check_script(args, user_input, skip, flagged)
    return issues


# ===== 3b. 簡體字與亂碼 =====
# 模型有時把繁體原話抄成簡體或亂碼 (例：簡報 → 简报、圖書館 → 图竖院)。
# 繁體中文都能用 Big5 (cp950) 表示，简、报、图 這類簡體專用字不行，用這點判斷，不靠模型。
TEXT_LABELS = {"title": "標題", "location": "地點", "outline": "會議大綱", "summary": "摘要",
               "evidence": "原句", "note": "備註", "issue_summary": "問題摘要", "category": "類別",
               "goal": "目標", "message": "訊息", "skills": "技能"}


def _is_cjk(ch: str) -> bool:
    return "\u3400" <= ch <= "\u9fff" or "\uf900" <= ch <= "\ufaff"


def non_traditional_chars(text: str) -> list:
    """回傳 text 裡無法用 Big5 表示的中文字 (簡體專用字或亂碼)，不重複"""
    bad = []
    for ch in str(text):
        if _is_cjk(ch) and ch not in bad:
            try:
                ch.encode("cp950")
            except UnicodeEncodeError:
                bad.append(ch)
    return bad


def _check_script(args: dict, user_input: str, skip, already) -> list:
    """參數裡的文字出現簡體字或亂碼時提醒；使用者自己打簡體字時不檢查"""
    if non_traditional_chars(user_input):
        return []
    issues = []
    for key, value in (args or {}).items():
        if key in skip or key in already:
            continue
        values = value if isinstance(value, list) else [value]
        texts = [v for v in values if isinstance(v, str)]
        bad = [ch for t in texts for ch in non_traditional_chars(t)]
        if not bad:
            continue
        shown = "、".join(texts)
        issues.append(Issue(key, TEXT_LABELS.get(key, key), "non_traditional",
                            f"「{shown}」含有簡體字或亂碼（{''.join(dict.fromkeys(bad))}），原話是繁體中文",
                            suggestion=shown))
    return issues


# ===== 4. 詢問使用者並套用答案 =====
def _parse_answer_date(answer: str, today: date):
    hits = find_dates(answer, today)
    values = sorted({h.value for h in hits})
    if len(values) == 1:
        return values[0]
    return _parse_date_value(answer)


def _parse_answer_datetime(answer: str, today: date, fallback_date=None):
    got = _parse_datetime_value(answer)
    if got:
        return got
    d = _parse_answer_date(answer, today) or fallback_date
    times = find_times(answer)
    if d and len(times) == 1:
        return datetime(d.year, d.month, d.day, times[0].hour, times[0].minute)
    return None


def _set_value(args: dict, issue: Issue, value):
    """把答案寫回 args；value 為 None 代表刪除該名字或清空該欄位"""
    m = re.fullmatch(r"assignments\[(\d+)\]\.owner", issue.field)
    if m:
        args["assignments"][int(m.group(1))]["owner"] = value or "nothing"
        return
    m = re.fullmatch(r"(\w+)\[(\d+)\]", issue.field)
    if m:
        key, idx = m.group(1), int(m.group(2))
        original = args.get(key)
        names = split_names(original)
        if value:
            names[idx] = value
        else:
            names[idx] = None
        names = [n for n in names if n]
        args[key] = names if isinstance(original, list) else (", ".join(names) or "nothing")
        return
    if isinstance(args.get(issue.field), list) and value:
        args[issue.field] = split_names(value)
    else:
        args[issue.field] = value if value is not None else "nothing"


def _prompt_text(issue: Issue) -> str:
    lines = [f"[檢查] {issue.label}：{issue.message}"]
    if issue.kind == "self":
        lines.append(f"       「{issue.item}」是誰？請輸入姓名")
    elif issue.kind == "non_traditional":
        lines.append("       請輸入正確的繁體中文內容，直接按 Enter 保留原樣")
    elif issue.suggestion:
        lines.append(f"       直接按 Enter 採用 {issue.suggestion}，或輸入正確的值")
    elif issue.item is not None:
        lines.append("       請輸入正確姓名，直接按 Enter 會刪除這個名字")
    elif issue.required:
        lines.append(f"       請補充{issue.label}")
    else:
        lines.append(f"       請輸入正確的值，直接按 Enter 會清空{issue.label}")
    lines.append("       (輸入「取消」放棄這次操作)")
    return "\n".join(lines) + "\n> "


def _answer_for(issue: Issue, spec_kind: str, args: dict, ask, today, show):
    """反覆詢問直到得到可用的答案；回傳 (ok, value)，ok=False 代表使用者取消"""
    while True:
        answer = ask(_prompt_text(issue)).strip()
        if answer.lower() in CANCEL_WORDS:
            return False, None
        if not answer:
            if issue.suggestion:
                return True, issue.suggestion
            if issue.required or issue.kind == "self":
                show("       這個欄位必填，請輸入內容")
                continue
            return True, None

        if spec_kind == "date":
            d = _parse_answer_date(answer, today)
            if d:
                return True, f"{d:%Y-%m-%d}"
            show("       看不懂這個日期，請用 YYYY-MM-DD、12/11 或「下週五」這類寫法")
            continue
        if spec_kind == "datetime":
            current = _parse_datetime_value(args.get(issue.field) or "")
            fallback = current.date() if current and issue.kind == "time_missing" else None
            dt = _parse_answer_datetime(answer, today, fallback)
            if dt:
                return True, f"{dt:%Y-%m-%d %H:%M}"
            show("       看不懂這個時間，請用「2026-12-11 14:00」或「下週五下午兩點」這類寫法")
            continue
        if spec_kind in ("name", "names") and answer.lower() in SELF_WORDS:
            show("       請輸入真實姓名")
            continue
        return True, answer


def _kind_of(tool: str, field_name: str) -> str:
    if tool == "assign_tasks":
        return "name"
    base = field_name.split("[")[0]
    for f in FIELD_SPECS.get(tool, []):
        if f.name == base:
            return "name" if f.kind == "names" and "[" in field_name else f.kind
    return "text"


def run_precheck(tool: str, args: dict, user_input: str, ask=input, show=print,
                 today: date = None, known_names=None):
    """
    檢查並修正參數。
    回傳 (args, issues)：args 為修正後可送出的參數；使用者取消時 args 為 None。
    issues 是這次發現的問題清單 (給執行紀錄用)。
    """
    today = today or get_today()
    args = dict(args or {})
    if tool == "assign_tasks":
        args["assignments"] = [dict(a) if isinstance(a, dict) else a
                               for a in args.get("assignments") or []]
    confirmed = set()
    found = []

    for _ in range(5):   # 修正後重新檢查，最多 5 輪避免無限迴圈
        issues = check_args(tool, args, user_input, today, skip=confirmed, known_names=known_names)
        if not issues:
            return args, found
        found += issues
        # 名字清單從後面往前處理，刪除名字時前面的索引不會跑掉
        issues.sort(key=lambda i: i.field, reverse=True)
        for issue in issues:
            ok, value = _answer_for(issue, _kind_of(tool, issue.field), args, ask, today, show)
            if not ok:
                return None, found
            _set_value(args, issue, value)
            if "[" in issue.field and tool != "assign_tasks":
                # 名字清單改過後索引會變，改用「答案已確認」的方式：把答案加進原話
                if value:
                    user_input = f"{user_input}\n{value}"
            else:
                confirmed.add(issue.field)
        # 名字清單改完後，若整個欄位變空，下一輪會以「缺漏」再問一次
    return args, found
