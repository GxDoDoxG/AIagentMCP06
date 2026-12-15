"""
charts.py  MCP 工具回傳的圖表 (放在信封 data["charts"])，和終端機用的文字版

MCP server 決定「要畫什麼圖、資料是什麼」，畫圖的地方 (網頁、終端機) 只照著畫：
  timeline     時間軸：每天一列，一段一段的時間       find_free_time、my_schedule
  stacked_bar  堆疊長條：每個人一條，分成好幾段        team_status (分工狀態、每個人交件)
  donut        甜甜圈：整體的比例                      team_status (全組準時 / 遲交)
  bar          長條：每個人一個數字                    get_contribution (貢獻度 %)

格式 (都是 dict，可以直接 json)：
  {"type": "timeline", "title", "start": "07:00", "end": "24:00",
   "rows": [{"label": "12/16 (三)", "segments": [{"from", "to", "text", "kind"}], "marks": [{"at", "text", "kind"}]}]}
  {"type": "stacked_bar", "title", "unit": "件", "labels": [名字], "series": [{"name", "kind", "values": [...]}]}
  {"type": "donut", "title", "unit": "件", "parts": [{"name", "kind", "value"}]}
  {"type": "bar", "title", "unit": "%", "labels": [名字], "values": [...]}
kind 是給畫圖的地方選顏色用的 (例如 free、busy、done、late)，不用顯示
"""
import unicodedata
from datetime import date

WEEKDAYS = "一二三四五六日"
TEXT_WIDTH = 34                                         # 終端機長條最長幾格


# ===== 1. 做圖表 (server 用) =====
def day_label(day) -> str:
    """date 或 "YYYY-MM-DD" → "12/16 (三)" """
    if isinstance(day, str):
        day = date.fromisoformat(day[:10])
    return f"{day.month}/{day.day} ({WEEKDAYS[day.weekday()]})"


def hhmm(value: str, day: str) -> str:
    """"YYYY-MM-DD HH:MM" 在 day 這天是幾點：前一天開始的算 00:00，隔天結束的算 24:00"""
    text = str(value)
    if text[:10] < day:
        return "00:00"
    if text[:10] > day:
        return "24:00"
    return text[11:16] or "00:00"


def timeline(title: str, rows: list, start: str = "07:00", end: str = "24:00") -> dict:
    """rows：[{"label", "segments": [...], "marks": [...]}]；有比 start 早的時段就從那個整點開始畫"""
    earliest = min([s["from"] for r in rows for s in r.get("segments", [])] + [start])
    return {"type": "timeline", "title": title, "start": f"{earliest[:2]}:00", "end": end,
            "rows": [{"label": r["label"], "segments": r.get("segments", []), "marks": r.get("marks", [])} for r in rows]}


def stacked_bar(title: str, labels: list, series: list, unit: str = "件") -> dict:
    """series：[{"name", "kind", "values"}]，values 跟 labels 一樣長"""
    return {"type": "stacked_bar", "title": title, "unit": unit, "labels": list(labels), "series": series}


def donut(title: str, parts: list, unit: str = "件") -> dict:
    """parts：[{"name", "kind", "value"}]"""
    return {"type": "donut", "title": title, "unit": unit, "parts": parts}


def bar(title: str, labels: list, values: list, unit: str = "") -> dict:
    return {"type": "bar", "title": title, "unit": unit, "labels": list(labels), "values": list(values)}


# ===== 2. 文字版 (終端機用) =====
def _width(text: str) -> int:
    """終端機上佔幾格：中文 2 格、英文數字 1 格"""
    return sum(2 if unicodedata.east_asian_width(c) in "WF" else 1 for c in str(text))


def _pad(text: str, width: int) -> str:
    return str(text) + " " * max(width - _width(text), 0)


def _minutes(hm: str) -> int:
    h, m = str(hm).split(":")[:2]
    return int(h) * 60 + int(m)


def _unit(c: dict) -> str:
    """數字後面的單位：% 直接接，其他 (件) 前面空一格"""
    unit = c.get("unit", "")
    return unit if unit in ("", "%") else f" {unit}"


def _num(v) -> str:
    return f"{v:g}" if isinstance(v, float) else str(v)


def _timeline_text(c: dict) -> list:
    start, end = _minutes(c["start"]), _minutes(c["end"])
    hours = max((end - start) // 60, 1)
    per = max(TEXT_WIDTH // hours, 1)                    # 一小時幾格
    width = hours * per
    labels = [r["label"] for r in c["rows"]]
    lw = max([_width(x) for x in labels] + [4])
    scale = [" "] * (width + 2)
    for h in range(0, hours + 1, 3):
        text = f"{(start // 60 + h) % 25:02d}"
        for i, ch in enumerate(text):
            if h * per + i < len(scale):
                scale[h * per + i] = ch
    lines = [_pad("", lw) + " " + "".join(scale).rstrip()]
    for r in c["rows"]:
        cells = ["·"] * width
        for s in r.get("segments", []):
            a = max((_minutes(s["from"]) - start) * per // 60, 0)
            b = min(max((_minutes(s["to"]) - start) * per // 60, a + 1), width)
            for i in range(a, b):
                cells[i] = "█"
        for m in r.get("marks", []):
            i = min(max((_minutes(m["at"]) - start) * per // 60, 0), width - 1)
            cells[i] = "◆"
        notes = [s.get("text", "") for s in r.get("segments", [])] + [m.get("text", "") for m in r.get("marks", [])]
        lines.append(_pad(r["label"], lw) + " " + "".join(cells) + "  " + ("、".join(x for x in notes if x) or "(沒有)"))
    return lines


BLOCKS = "█▓▒░·"                                        # 堆疊長條每一段用的字


def _stacked_text(c: dict) -> list:
    totals = [sum(s["values"][i] for s in c["series"]) for i in range(len(c["labels"]))]
    biggest = max(totals + [1])
    lw = max([_width(x) for x in c["labels"]] + [4])
    lines = ["  ".join(f"{BLOCKS[i % len(BLOCKS)]} {s['name']}" for i, s in enumerate(c["series"]))]
    for i, label in enumerate(c["labels"]):
        cells = "".join(BLOCKS[k % len(BLOCKS)] * round(s["values"][i] * TEXT_WIDTH / biggest)
                        for k, s in enumerate(c["series"]))
        detail = "、".join(f"{s['name']} {_num(s['values'][i])}{_unit(c)}" for s in c["series"] if s["values"][i])
        lines.append(f"{_pad(label, lw)} {cells}  {detail or '0' + _unit(c)}")
    return lines


def _parts_text(names: list, values: list, unit: str, percent: bool) -> list:
    total = sum(values) or 1
    biggest = max(values + [1])
    lw = max([_width(x) for x in names] + [4])
    lines = []
    for name, v in zip(names, values):
        share = f"{round(v * 100 / total)}% ({_num(v)}{_unit({'unit': unit})})" if percent else f"{_num(v)}{_unit({'unit': unit})}"
        lines.append(f"{_pad(name, lw)} {'█' * round(v * TEXT_WIDTH / biggest)}  {share}")
    return lines


def to_text(c: dict) -> str:
    """圖表 → 終端機看得懂的文字長條"""
    kind = c.get("type")
    if kind == "timeline":
        body = _timeline_text(c)
    elif kind == "stacked_bar":
        body = _stacked_text(c)
    elif kind == "donut":
        parts = c.get("parts", [])
        body = _parts_text([p["name"] for p in parts], [p["value"] for p in parts], c.get("unit", ""), True)
    elif kind == "bar":
        body = _parts_text(c.get("labels", []), c.get("values", []), c.get("unit", ""), False)
    else:
        return ""
    return "\n".join([f"[圖] {c.get('title', '')}"] + body)