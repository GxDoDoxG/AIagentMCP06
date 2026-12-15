"""
reports.py  交成果、批准、小組貢獻度 (網頁和 MCP 共用；progress_server 的三個工具也在這裡)

規則：
  會議 (kind 是 meeting) 結束後 REPORT_DAYS (3) 天內要回報成果 (meeting_fields 設期限)
  預定的工作 (kind 是 task) 做完也要交，期限是工作的 due
  交了 → 送審中 (pending_review)，通知可以批准的人；組長交的直接是已批准 (所以檢舉組長作弊一定交給教授)
  批准 / 退回：紅色教授；黃、綠組長或教授；不能批准自己有參加的；退回後可以重新交
  還沒批准前大家都看得到「送審中」(下一個人才知道能不能接著做)
  交成果只是紀錄和通知：內容、連結都可以不填，組長、教授之後自己去確認
貢獻度 (教授、管理員不算)：
  每件批准的工作或會議成果，參加的每個人各 SCORE (1) 分；遲交 LATE_SCORE (工作 0.5、會議成果 0.8)
  百分比 = 個人分數 ÷ 全組分數，加起來一直是 100%；沒有任何分數時是「None 100%」
分工和交件 (team_status)：每個組員的工作狀態、準時 / 遲交 / 過期還沒交，回傳圖表 (charts.py)
等批准的 (pending_approvals)：列出等你批准的；approve_pending 回傳同一份清單，chat_service 接著進「批准模式」一件一件問
交工作 (submit_work)：在聊天裡交自己負責的工作 (可以附說明、連結)
查詢的工具 (team_status、get_contribution、pending_approvals) 算好的結果存在 result_cache，資料沒變就直接用
progress_server 用法：TOOLS += reports.TOOLS、HANDLERS.update(reports.HANDLERS)
"""
from datetime import datetime, timedelta

import account
import charts
import database
import notify
import result_cache
import schedule
import state_store
from common import error_envelope, make_envelope, none_if_missing, parse_bool, split_names

AGENT = "progress"
REPORT_DAYS = 3                                          # 會議結束後幾天內要回報
SCORE = 1.0                                              # 準時、批准的一件
LATE_SCORE = {"task": 0.5, "report": 0.8}                # 遲交、批准的一件
APPROVED = {"approved", "done"}                          # done 是舊資料 (改規則前就完成的工作)
STATUS_TEXT = {"pending_review": "送審中", "approved": "已批准", "done": "已完成", "in_progress": "退回 / 進行中",
               "todo": "還沒交", "blocked": "卡住"}


def _now() -> str:
    return schedule.format_time(datetime.now().replace(second=0, microsecond=0))


def _name(uid: str) -> str:
    return account.display_name(uid)


# ===== 1. 會議 =====
def meeting_fields(end) -> dict:
    """排會議時要加的欄位：要回報成果、結束後 REPORT_DAYS 天的期限 (網頁和聊天排會議都用)"""
    due = schedule.parse_time(end) + timedelta(days=REPORT_DAYS)
    return {"needs_report": True, "report_due": schedule.format_time(due)}


def _approvers(group: dict, level: str, user: str) -> list:
    """要通知誰批准：紅色給教授；黃、綠給組長 (組長交的不用批准，這裡不會用到)"""
    if level != "red" and group["leader"] != user:
        return [group["leader"]]
    return sorted(group.get("faculty", []))


def _check_member(actor: str, group_id: str) -> dict:
    group = database.get_group(group_id)
    if group is None:
        raise database.DataError("找不到小組", 404)
    if account.role_of(actor, group_id) is None and not account.is_admin(actor):
        raise account.NotAllowed("不是這組的人")
    return group


def submit_report(actor: str, group_id: str, title: str, outcome: str = None, people=(), meeting_id: str = None,
                  link: str = None) -> dict:
    """
    回報會議成果。有 meeting_id 就回報那個會議；沒有就建一筆剛結束的會議 (例如「我剛剛和小華討論了大綱」)。
    組長交的直接批准，其他人送審並通知可以批准的人。
    回傳 {report, meeting, on_time, approved, approvers}
    """
    group = _check_member(actor, group_id)
    now = _now()
    if meeting_id:
        meeting = database.get_assignment(meeting_id)
        if meeting is None or meeting.get("kind") != "meeting" or meeting.get("group_id") != group_id:
            raise database.DataError("找不到這個會議", 404)
        if meeting.get("report_id"):
            raise database.DataError("這個會議已經回報過了")
        if actor not in database.people_of(meeting_id) and not account.is_admin(actor):
            raise account.NotAllowed("只有參加會議的人可以回報")
        members = database.people_of(meeting_id)
    else:
        members = list(dict.fromkeys([actor, *people]))
        start = schedule.format_time(schedule.parse_time(now) - timedelta(hours=1))
        meeting = account.add_assignment(actor, title or "討論", members, group_id, kind="meeting",
                                         start=start, end=now, **meeting_fields(now))
    on_time = now <= (meeting.get("report_due") or now)
    report = account.add_assignment(actor, f"成果：{meeting['title']}", members, group_id, kind="report",
                                    status="pending_review", outcome=none_if_missing(outcome),
                                    description=none_if_missing(outcome), link=none_if_missing(link),
                                    report_of=meeting["id"], on_time=on_time, submitted_at=now)
    database.update_assignment(meeting["id"], report_id=report["id"])
    approved = actor == group["leader"]
    approvers = []
    if approved:                                         # 組長交的不用批准
        report = database.update_assignment(report["id"], status="approved", reviewed_by=actor,
                                            review_comment="組長回報，直接批准")
    else:
        approvers = _approvers(group, report.get("level"), actor)
        for a in approvers:
            database.add_notification(a, "report", f"{_name(actor)} 回報了「{meeting['title']}」的成果，請批准",
                                      assignment_id=report["id"])
    return {"report": report, "meeting": database.get_assignment(meeting["id"]), "on_time": on_time,
            "approved": approved, "approvers": approvers}


# ===== 2. 工作 =====
def submit_task(actor: str, task_id: str, note: str = None, link: str = None) -> dict:
    """
    交工作 (做完了)：組長交的直接批准，其他人送審並通知可以批准的人；過了 due 才交算遲交。
    回傳 {task, on_time, approved, approvers}
    """
    task = database.get_assignment(task_id)
    if task is None or task.get("kind") != "task" or not task.get("group_id"):
        raise database.DataError("找不到這件工作", 404)
    group = _check_member(actor, task["group_id"])
    if actor not in database.people_of(task_id) and not account.can_edit(actor, task):
        raise account.NotAllowed("只有負責的人可以交這件工作")
    if task.get("status") in APPROVED:
        raise database.DataError("這件工作已經批准了")
    now = _now()
    on_time = not task.get("due") or now[:10] <= task["due"]
    approved = actor == group["leader"]
    fields = {"submitted_at": now, "on_time": on_time, "outcome": none_if_missing(note), "link": none_if_missing(link)}
    if approved:
        fields.update(status="approved", reviewed_by=actor, review_comment="組長交的，直接批准")
    else:
        fields["status"] = "pending_review"
    task = database.update_assignment(task_id, **fields)
    approvers = [] if approved else _approvers(group, task.get("level"), actor)
    for a in approvers:
        database.add_notification(a, "report", f"{_name(actor)} 交了「{task['title']}」，請批准", assignment_id=task_id)
    return {"task": task, "on_time": on_time, "approved": approved, "approvers": approvers}


# ===== 3. 批准、退回 =====
def review(actor: str, assignment_id: str, approve: bool, comment: str = None) -> dict:
    """批准或退回送審中的工作、會議成果；退回的會議成果可以重新回報。回傳 {item, score}"""
    item = database.get_assignment(assignment_id)
    if item is None:
        raise database.DataError("找不到這件事", 404)
    if item.get("status") != "pending_review" or not account.needs_approval(item):
        raise database.DataError("這件事不是送審中")
    if actor in database.people_of(assignment_id):
        raise account.NotAllowed("不能批准或退回自己有參加的")
    if not account.can_set_status(actor, item, "approved"):
        raise account.NotAllowed("沒有權限批准這件事")
    comment = none_if_missing(comment)
    if approve:
        item = database.update_assignment(assignment_id, status="approved", reviewed_by=actor, review_comment=comment)
    else:
        item = database.update_assignment(assignment_id, status="in_progress", reviewed_by=actor, review_comment=comment)
        if item.get("kind") == "report" and item.get("report_of"):
            database.update_assignment(item["report_of"], report_id=None)
    verb = "批准" if approve else "退回"
    for uid in database.people_of(assignment_id):
        database.add_notification(uid, "report", f"「{item['title']}」被{verb}了" + (f"：{comment}" if comment else ""),
                                  assignment_id=assignment_id)
    return {"item": item, "score": score_of(item)}


# ===== 4. 貢獻度 =====
def score_of(item: dict) -> float:
    """一件事算幾分：批准了才算；準時 SCORE，遲交 LATE_SCORE"""
    if item.get("status") not in APPROVED or item.get("kind") not in LATE_SCORE:
        return 0.0
    return SCORE if item.get("on_time") is not False else LATE_SCORE[item["kind"]]


def contribution(group_id: str) -> dict:
    """
    每個組員的貢獻 {user_id: {score, counted, late, pending, items}}：
    counted 準時批准幾件、late 遲交批准幾件、pending 送審中幾件、items 算進去的 (標題、分數、成果、日期)
    """
    group = database.get_group(group_id) or {}
    result = {uid: {"score": 0.0, "counted": 0, "late": 0, "pending": 0, "items": []} for uid in group.get("members", [])}
    people = database.people_map()                      # 一次反查，不要每件事都讀一次整張表
    for a in database.assignments_of_group(group_id):
        if a.get("kind") not in LATE_SCORE:
            continue
        for uid in people.get(a["id"], []):
            row = result.get(uid)
            if row is None:                              # 教授、已經離開的人不算
                continue
            if a.get("status") == "pending_review":
                row["pending"] += 1
                continue
            score = score_of(a)
            if not score:
                continue
            row["score"] += score
            row["counted" if a.get("on_time") is not False else "late"] += 1
            row["items"].append({"title": a["title"], "score": score, "outcome": a.get("outcome"),
                                 "date": (a.get("submitted_at") or a.get("created_at") or "")[:10]})
    return result


def contribution_percent(group_id: str) -> list:
    """
    每個人的百分比，加起來是 100% (四捨五入的差補在最後一位)，分數高的在前面：
    [{user_id, score, percent}]；全組都沒有分數時回傳 [{user_id: None, score: 0, percent: 100.0}]
    """
    table = contribution(group_id)
    total = sum(r["score"] for r in table.values())
    if not total:
        return [{"user_id": None, "score": 0.0, "percent": 100.0}]
    rows = sorted(({"user_id": uid, "score": r["score"], "percent": round(r["score"] * 100 / total, 1)}
                   for uid, r in table.items()), key=lambda x: (-x["score"], x["user_id"]))
    rows[-1]["percent"] = round(100.0 - sum(r["percent"] for r in rows[:-1]), 1)
    return rows


def meeting_records(group_id: str, limit: int = 10) -> list:
    """小組近期 (已經開始的) 會議，新的在前面：[{meeting, people, report, status}]；status 是給人看的文字"""
    now = _now()
    meetings = [a for a in database.assignments_of_group(group_id)
                if a.get("kind") == "meeting" and (a.get("start") or "") <= now]
    result = []
    for m in sorted(meetings, key=lambda a: a["start"], reverse=True)[:max(int(limit), 0)]:
        report = database.get_assignment(m["report_id"]) if m.get("report_id") else None
        if report:
            status = STATUS_TEXT.get(report.get("status"), report.get("status")) + ("" if report.get("on_time") else " (遲交)")
        elif m.get("needs_report") and m.get("report_due") and now > m["report_due"]:
            status = "超過期限還沒回報"
        else:
            status = "還沒回報" if m.get("needs_report") else "不用回報"
        result.append({"meeting": m, "people": database.people_of(m["id"]), "report": report, "status": status})
    return result


# ===== 5. MCP 工具 (progress_server) =====
TOOLS = [
    {"name": "report_done",
     "description": "Report the result of a meeting or discussion that already happened "
                    "(e.g. \"I just discussed the outline with X\"). Saved for approval and counted as contribution.",
     "inputSchema": {"type": "object", "properties": {
         "title": {"type": "string", "description": "What was discussed, copied from the user"},
         "outcome": {"type": "string", "description": "The result or decision, copied from the user, or \"nothing\""},
         "people": {"type": "array", "items": {"type": "string"},
                    "description": "Other people in the discussion (not the speaker), exactly as written"}},
         "required": ["title", "outcome", "people"]}},
    {"name": "review_report",
     "description": "Approve or reject a submitted task or meeting result (leader or teacher).",
     "inputSchema": {"type": "object", "properties": {
         "report": {"type": "string", "description": "Item id (e.g. a012) or its title"},
         "approve": {"type": "boolean"},
         "comment": {"type": "string", "description": "Reason copied from the user, or \"nothing\""}},
         "required": ["report", "approve"]}},
    {"name": "team_status",
     "description": "Show the group's division of work (each member's tasks by status) and the on-time / late "
                    "submission ratio, as charts. Use for questions about 分工狀態, who is doing what, "
                    "or how many submissions were on time or late.",
     "inputSchema": {"type": "object", "properties": {
         "member": {"type": "string", "description": "Only this member, name exactly as written, or \"nothing\" for the whole group"}},
         "required": []}},
    {"name": "get_contribution",
     "description": "Show each member's contribution percentage (approved tasks and meeting results). "
                    "Use for questions about who contributed or to check a dispute.",
     "inputSchema": {"type": "object", "properties": {}, "required": []}},
    {"name": "pending_approvals",
     "description": "List the submitted tasks and meeting results waiting for the user's approval (只是看有哪些要批改).",
     "inputSchema": {"type": "object", "properties": {}, "required": []}},
    {"name": "approve_pending",
     "description": "Start going through the items waiting for approval one by one, asking approve or reject for each "
                    "(全部批准、一個個批准、開始批改).",
     "inputSchema": {"type": "object", "properties": {}, "required": []}},
    {"name": "submit_work",
     "description": "The user hands in (submits) one of their own tasks as finished, with an optional note or link.",
     "inputSchema": {"type": "object", "properties": {
         "task": {"type": "string", "description": "Task id (e.g. a012) or its title, copied from the user"},
         "note": {"type": "string", "description": "Note about the work copied from the user, or \"nothing\""},
         "link": {"type": "string", "description": "A link (URL) copied from the user, or \"nothing\""}},
         "required": ["task"]}},
]


def _who() -> str:
    user = state_store.actor()
    if user is None:
        raise database.DataError("要先登入才能用")
    return user


def _safe(handler):
    """規則不符、名字找不到時回傳錯誤信封 (不要讓 progress_server 當掉)"""
    def run(args: dict) -> dict:
        try:
            return handler(args)
        except (database.DataError, ValueError) as e:
            return error_envelope(AGENT, handler.__name__, str(e), args)
    run.__name__ = handler.__name__
    return run


def _waiting_meetings(group_id: str, user: str, now: str) -> list:
    """這個人參加、已經開始、還沒回報成果的會議 (參加的人在 database.people_of，不在事情本身)"""
    return [{**a, "people": database.people_of(a["id"])} for a in database.assignments_of_user(user)
            if a.get("group_id") == group_id and a.get("kind") == "meeting" and a.get("needs_report")
            and not a.get("report_id") and (a.get("start") or "") <= now]


def _pick_meeting(meetings: list, title: str, people: set) -> list:
    """用標題 (互相包含) 和參加的人找對應的會議"""
    if people:
        meetings = [m for m in meetings if people <= set(m.get("people") or [])]
    by_title = [m for m in meetings if title and (title in m["title"] or m["title"] in title)]
    return by_title or meetings


@_safe
def report_done(args: dict) -> dict:
    user = _who()
    group_id = state_store.current_group()
    title = none_if_missing(args.get("title")) or "討論"
    notify.progress("找對應的會議")
    people = {state_store.member_id(group_id, n) for n in split_names(args.get("people"))} - {user}   # 字串、"nothing" 也可以
    found = _pick_meeting(_waiting_meetings(group_id, user, _now()), title, people)
    if len(found) > 1:
        lines = [f"{m['id']} | {m['start']} | {m['title']}" for m in found[:5]]
        return make_envelope(AGENT, "report_done", status="needs_clarification",
                             display="有好幾個還沒回報的會議，是哪一個？\n" + "\n".join(lines), arguments=args)
    notify.progress("存成果" if found else "沒有排過這個會議，建一筆剛結束的會議再存成果")
    result = submit_report(user, group_id, title, args.get("outcome"), sorted(people),
                           meeting_id=found[0]["id"] if found else None)
    report, meeting = result["report"], result["meeting"]
    warnings = [] if result["on_time"] else [f"已經超過回報期限 {meeting['report_due']}，算遲交 ({LATE_SCORE['report']} 分)"]
    if result["approved"]:
        state = "組長回報，直接批准"
    else:
        state = f"送審中，等 {'、'.join(_name(a) for a in result['approvers'])} 批准"
    lines = [f"已回報成果 ({report['id']})：{meeting['title']}",
             f"參加：{'、'.join(_name(u) for u in database.people_of(meeting['id']))}",
             f"成果：{report.get('outcome') or '(沒有寫)'}", f"狀態：{state}"]
    return make_envelope(AGENT, "report_done", data={"report": report, "meeting_id": meeting["id"],
                                                     "on_time": result["on_time"], "approved": result["approved"]},
                         display="\n".join(lines), input_summary=f"回報成果 {meeting['title']}",
                         warnings=warnings, arguments=args)


@_safe
def review_report(args: dict) -> dict:
    user = _who()
    group_id = state_store.current_group()
    key = str(none_if_missing(args.get("report")) or "").strip()
    pending = account.pending_approvals(user, group_id)
    found = [r for r in pending if r["id"] == key] or [r for r in pending if key and key in r["title"]]
    if len(found) != 1:
        lines = [f"{r['id']} | {_name(r['created_by'])} | {r['title']}" for r in pending[:10]] or ["(沒有等你批准的)"]
        return make_envelope(AGENT, "review_report", status="needs_clarification",
                             display="要批准哪一件？等你批准的：\n" + "\n".join(lines), arguments=args)
    notify.progress("檢查批准權限，更新狀態")
    approve = parse_bool(args.get("approve"))            # "true" 字串也算批准
    result = review(user, found[0]["id"], approve, args.get("comment"))
    item = result["item"]
    verb = "批准" if approve else "退回"
    lines = [f"已{verb}：{item['title']}",
             f"算 {result['score']} 分進貢獻度" if approve else "對方可以重新交"]
    return make_envelope(AGENT, "review_report", data={"item": item, "score": result["score"]},
                         display="\n".join(lines), input_summary=f"{verb} {item['id']}", arguments=args)


WORK_STATES = [("done", "完成"), ("pending", "送審中"), ("doing", "進行中"), ("blocked", "卡住"), ("todo", "還沒開始")]
WORK_OF = {"approved": "done", "done": "done", "pending_review": "pending", "in_progress": "doing",
           "blocked": "blocked", "todo": "todo"}
TIMING = [("ontime", "準時交"), ("late", "遲交"), ("overdue", "過期還沒交")]


def team_numbers(group_id: str, now: str = None) -> dict:
    """
    每個組員 (教授、管理員不算) 的分工和交件：{user_id: {"work": {done, pending, doing, blocked, todo},
                                                      "timing": {ontime, late, overdue}}}
    work：工作 (task) 現在的狀態。timing：工作和會議成果，交了的看準不準時，沒交又過了期限的算過期還沒交
    """
    now = now or _now()
    group = database.get_group(group_id) or {}
    result = {uid: {"work": {k: 0 for k, _ in WORK_STATES}, "timing": {k: 0 for k, _ in TIMING}}
              for uid in group.get("members", [])}

    def add(uid, part, key):
        if uid in result:
            result[uid][part][key] += 1

    links = database.people_map()                       # 一次反查，不要每件事都讀一次整張表 (事情多會卡很久)
    for a in database.assignments_of_group(group_id):
        kind, status = a.get("kind"), a.get("status")
        if kind not in ("task", "report", "meeting"):
            continue
        people = links.get(a["id"], [])
        if kind == "task":
            for uid in people:
                add(uid, "work", WORK_OF.get(status, "todo"))
        if kind in ("task", "report") and (status in APPROVED or status == "pending_review"):
            for uid in people:
                add(uid, "timing", "late" if a.get("on_time") is False else "ontime")
        elif kind == "task" and a.get("due") and a["due"] < now[:10]:
            for uid in people:
                add(uid, "timing", "overdue")
        elif kind == "meeting" and a.get("needs_report") and not a.get("report_id") and (a.get("report_due") or now) < now:
            for uid in people:
                add(uid, "timing", "overdue")
    return result


CACHE_SOURCES = ["assignment", "user_assignment", "group", "group_assignment", "account"]   # 這些檔案沒變就用快取


@_safe
@result_cache.cached("team_status", CACHE_SOURCES)
def team_status(args: dict) -> dict:
    user = _who()
    group_id = state_store.current_group()               # 小組是登入時選的，看不到別組
    group = database.get_group(group_id)
    _check_member(user, group_id)
    numbers = team_numbers(group_id)
    member = none_if_missing(args.get("member"))
    if member:
        uid = state_store.member_id(group_id, member)    # 不在這組 → 直接擋
        if uid not in group["members"]:
            raise database.DataError("教授和管理員沒有分工和交件紀錄，只能看組員的")
        numbers = {uid: numbers[uid]}
    notify.progress("統計每個人的工作狀態和交件時間")
    ids = list(numbers)
    names = [_name(uid) for uid in ids]
    who = names[0] if member else "全組"
    work = charts.stacked_bar(f"分工狀態：{who}", names,
                              [{"name": text, "kind": key, "values": [numbers[u]["work"][key] for u in ids]}
                               for key, text in WORK_STATES])
    totals = {key: sum(numbers[u]["timing"][key] for u in ids) for key, _ in TIMING}
    ratio = charts.donut(f"交件準時比例：{who}",
                         [{"name": text, "kind": key, "value": totals[key]} for key, text in TIMING])
    each = charts.stacked_bar("每個人交件", names,
                              [{"name": text, "kind": key, "values": [numbers[u]["timing"][key] for u in ids]}
                               for key, text in TIMING])
    done = sum(totals.values())
    lines = [f"{who}的分工和交件 (工作看現在的狀態；交件算工作和會議成果)", "-" * 40]
    for uid, name in zip(ids, names):
        w, t = numbers[uid]["work"], numbers[uid]["timing"]
        lines.append(f"{name}：工作 {sum(w.values())} 件 (" + "、".join(f"{text} {w[k]}" for k, text in WORK_STATES) + ")；"
                     + "、".join(f"{text} {t[k]}" for k, text in TIMING))
    lines.append(f"準時比例：{round(totals['ontime'] * 100 / done)}% ({totals['ontime']}/{done})" if done else "還沒有交過任何東西")
    found = [work, ratio] + ([each] if not member else [])
    return make_envelope(AGENT, "team_status", data={"numbers": numbers, "charts": found},
                         display="\n".join(lines + ["-" * 40]), input_summary=f"查分工和交件 ({who})", arguments=args)


@_safe
@result_cache.cached("get_contribution", CACHE_SOURCES)
def get_contribution(args: dict) -> dict:
    group_id = state_store.current_group()
    notify.progress("統計每個人批准的工作和會議成果")
    table = contribution(group_id)
    rows = contribution_percent(group_id)
    lines = [f"小組貢獻度 (批准才算；準時 {SCORE:g} 分，遲交：工作 {LATE_SCORE['task']}、會議成果 {LATE_SCORE['report']})",
             "-" * 40]
    for r in rows:
        if r["user_id"] is None:
            lines.append("None 100%")
            continue
        t = table[r["user_id"]]
        lines.append(f"{_name(r['user_id'])}：{r['percent']}% ({r['score']:g} 分；準時 {t['counted']}、遲交 {t['late']}、"
                     f"送審中 {t['pending']})")
        lines += [f"    {i['date']} {i['title']} ({i['score']:g})" for i in t["items"][-3:]]
    scored = [r for r in rows if r["user_id"] is not None]
    found = [charts.bar("貢獻度 (%)", [_name(r["user_id"]) for r in scored], [r["percent"] for r in scored], "%")] if scored else []
    return make_envelope(AGENT, "get_contribution", data={"contribution": table, "percent": rows, "charts": found},
                         display="\n".join(lines + ["-" * 40]), input_summary="查小組貢獻度", arguments=args)


KIND_TEXT = {"task": "工作", "report": "會議成果"}


def approval_item(a: dict) -> dict:
    """一件等批准的事，給聊天看的欄位 (批准模式每一件都顯示這些)"""
    people = database.people_of(a["id"])
    return {"id": a["id"], "title": a["title"], "kind": KIND_TEXT.get(a.get("kind"), a.get("kind")),
            "people": [_name(u) for u in people] or [_name(a["created_by"])],
            "submitted_at": a.get("submitted_at") or "", "on_time": a.get("on_time") is not False,
            "due": a.get("due") or a.get("report_due") or "", "outcome": a.get("outcome") or "", "link": a.get("link") or ""}


def approval_lines(item: dict) -> list:
    """一件等批准的事排成幾行 (pending_approvals 和批准模式共用)"""
    lines = [f"「{item['title']}」({item['kind']}，{item['id']})",
             f"交的人：{'、'.join(item['people'])}",
             f"交的時間：{item['submitted_at'] or '不知道'}" + ("" if item["on_time"] else " (遲交)")]
    if item["outcome"]:
        lines.append(f"內容：{item['outcome']}")
    if item["link"]:
        lines.append(f"連結：{item['link']}")
    return lines


def _approval_list(tool: str, args: dict) -> dict:
    user = _who()
    group_id = state_store.current_group()
    notify.progress("找出等你批准的工作和會議成果")
    items = [approval_item(a) for a in account.pending_approvals(user, group_id)]
    lines = [f"等你批准的有 {len(items)} 件" + ("" if items else "，沒有要批改的")]
    for n, item in enumerate(items, 1):
        lines += [f"{n}. " + approval_lines(item)[0]] + [f"   {x}" for x in approval_lines(item)[1:]]
    if items and tool == "pending_approvals":
        lines.append("要一件一件批准，可以說「全部批准」")
    return make_envelope(AGENT, tool, data={"items": items}, display="\n".join(lines),
                         input_summary="看等批准的", arguments=args)


@_safe
@result_cache.cached("pending_approvals", CACHE_SOURCES)
def pending_approvals(args: dict) -> dict:
    return _approval_list("pending_approvals", args)


@_safe
def approve_pending(args: dict) -> dict:
    """批准模式的清單 (不快取：一定要拿最新的)；真正批准是 chat_service 一件一件呼叫 review_report"""
    return _approval_list("approve_pending", args)


@_safe
def submit_work(args: dict) -> dict:
    user = _who()
    group_id = state_store.current_group()
    key = str(none_if_missing(args.get("task")) or "").strip()
    mine = [a for a in database.assignments_of_user(user)
            if a.get("group_id") == group_id and a.get("kind") == "task" and a.get("status") not in APPROVED
            and a.get("status") != "pending_review"]
    found = [a for a in mine if a["id"] == key] or [a for a in mine if key and (key in a["title"] or a["title"] in key)]
    if len(found) != 1:
        lines = [f"{a['id']} | {a['title']} | 期限 {a.get('due') or '沒有'}" for a in mine[:10]] or ["(你沒有要交的工作)"]
        return make_envelope(AGENT, "submit_work", status="needs_clarification",
                             display="要交哪一件？你還沒交的工作：\n" + "\n".join(lines), arguments=args)
    notify.progress("交出去，通知可以批准的人")
    result = submit_task(user, found[0]["id"], args.get("note"), args.get("link"))
    task = result["task"]
    lines = [f"已交出「{task['title']}」" + ("" if result["on_time"] else " (過了期限，算遲交)")]
    if result["approved"]:
        lines.append("你是組長，直接算批准")
    else:
        lines.append(f"等 {'、'.join(_name(a) for a in result['approvers'])} 批准，批准後才會算進貢獻度")
    return make_envelope(AGENT, "submit_work", data={"task": task, "on_time": result["on_time"]},
                         display="\n".join(lines), input_summary=f"交工作 {task['id']}", arguments=args)


HANDLERS = {"report_done": report_done, "review_report": review_report, "team_status": team_status,
            "get_contribution": get_contribution, "pending_approvals": pending_approvals,
            "approve_pending": approve_pending, "submit_work": submit_work}
