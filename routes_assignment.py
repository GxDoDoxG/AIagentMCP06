"""
routes_assignment.py  日曆、那天的事、新增修改刪除、交成果、批准、找空閒時間

  /main                     main.html 日曆：我的 / 小組 (勾選要看誰) / 查別人；還沒選小組時先選
  /api/events               日曆資料 (FullCalendar 用的 JSON)：?start=&end=&view=me|group|person&people=帳號名,...
  /api/free                 勾選的人都有空的時段 (JSON)：?start=&end=&people=&from=&to=&min=
  /day/<YYYY-MM-DD>         assignment.html 那天的事 (紅、黃、綠、個人、沒空的順序)；?people=帳號名,... 看別人的那天
                            (日曆「小組」「查別人」點事情進來；只顯示你能做的按鈕，交成果、改狀態這種別人的事用不到的不顯示)
  /assignment/new           assignment_form.html 新增 (行程 / 會議 / 沒空 / 工作，可以重複)
  /assignment/<id>/edit     修改：整串 / 只這一次 / 這天之後
  /assignment/<id>/delete   刪除：整串 / 只這一次 / 這天之後
  /assignment/<id>/status   改狀態 (還沒開始、進行中、卡住)
  /assignment/<id>/submit   交成果 (工作做完、會議成果)；組長交的直接批准
  /review                   review.html 等我批准的；/review/<id> 批准或退回
  /free_time                free_time.html 找勾選的人都有空的時間 (可以選早上、下午…)
"""
from datetime import datetime, timedelta

from flask import Blueprint, flash, jsonify, redirect, render_template, request, session, url_for

import account
import database
import reports
import schedule
from web_common import (back, group_required, ids_from_accounts, is_admin, login_required, me, my_group,
                        people_of_group)

bp = Blueprint("assignment", __name__)

LEVEL_ORDER = {"red": 0, "yellow": 1, "green": 2, None: 3}
KIND_NAMES = {"event": "行程", "meeting": "會議", "busy": "沒空", "task": "工作", "report": "會議成果"}
EDIT_STATUSES = ("todo", "in_progress", "blocked")       # 自己可以改的狀態；做完要用「交成果」
STATUS_NAMES = {"todo": "還沒開始", "in_progress": "進行中", "blocked": "卡住", **reports.STATUS_TEXT,
                "todo_task": "還沒交"}


def _day(value: str) -> str:
    """FullCalendar 給的 2026-12-01T00:00:00+08:00 或 2026-12-01 → 2026-12-01"""
    return schedule.parse_time(str(value)[:10]).date().isoformat()


def _owners(view: str, people: str) -> list:
    """日曆要看誰：me 自己；group 勾選的人 (預設整組)；person 指定的一個人"""
    if view == "me" or not my_group():
        return [me()]
    group_people = [p["id"] for p in people_of_group(my_group())]
    chosen = ids_from_accounts([a for a in (people or "").split(",") if a.strip()])
    if view == "person":
        if len(chosen) != 1:
            raise database.DataError("請選一個人")
        return chosen
    return [u for u in chosen if u in group_people] if chosen else group_people


def _due_items(viewer: str, owners: list, first: str, last: str) -> list:
    """只有期限的工作 (沒有時段)：放在期限那天整天；看不到內容的不放"""
    items = {}
    for owner in owners:
        for a in database.assignments_of_user(owner):
            if a.get("due") and not a.get("start") and first <= a["due"] < last and a.get("status") not in reports.APPROVED:
                items[a["id"]] = a
    visible = [a for a in account.visible_assignments(viewer, list(items.values())) if not a.get("busy")]
    return [{**a, "owners": [o for o in owners if o in database.people_of(a["id"])]} for a in visible]


def _event_json(e: dict, all_day: bool = False) -> dict:
    level = e.get("level") or ("busy" if e.get("busy") else "personal")
    owners = [(database.get_user(o) or {}).get("account") for o in e.get("owners", [])]
    if all_day:
        start, end = e["due"], None
    else:
        start, end = e["start"].replace(" ", "T"), e["end"].replace(" ", "T")
    return {"id": f"{e['id']}-{e.get('occurrence', 0)}", "title": e.get("title") or "", "start": start, "end": end,
            "allDay": all_day, "classNames": [f"lv-{level}"],
            "extendedProps": {"aid": e["id"], "kind": e.get("kind"), "level": level, "busy": bool(e.get("busy")),
                              "owners": owners, "location": e.get("location"), "status": e.get("status")}}


@bp.route("/main")
@login_required
def main():
    groups = database.list_groups() if is_admin() else database.groups_of_user(me())
    if not my_group() and len(groups) == 1 and not is_admin():
        session["group_id"] = groups[0]["id"]
    view = request.args.get("view", "me")
    if view not in ("me", "group", "person") or not my_group():
        view = "me"
    search = (request.args.get("q") or "").strip()
    if is_admin() and search:
        groups = database.find_groups(search)
    return render_template("main.html", view=view, groups=groups, choose=not my_group() and bool(groups),
                           people=people_of_group(my_group()) if my_group() else [],
                           upcoming=schedule.upcoming(me()), kind_names=KIND_NAMES, search=search,
                           me_account=session.get("account"))


@bp.route("/api/events")
@login_required
def api_events():
    first, last = _day(request.args["start"]), _day(request.args["end"])
    owners = _owners(request.args.get("view", "me"), request.args.get("people"))
    events = [_event_json(e) for e in account.calendar_events(me(), owners, first, last)]
    events += [_event_json(e, all_day=True) for e in _due_items(me(), owners, first, last)]
    return jsonify(events)


@bp.route("/api/free")
@login_required
def api_free():
    first, last = _day(request.args["start"]), _day(request.args["end"])
    owners = _owners("group", request.args.get("people"))
    for o in owners:
        if not account.can_view_calendar(me(), o):
            raise account.NotAllowed("只能看同一組的人")
    minutes = int(request.args.get("min") or 60)
    slots = schedule.common_free_time(owners, first, last, request.args.get("from") or schedule.DAY_START,
                                      request.args.get("to") or schedule.DAY_END, minutes)
    return jsonify(schedule.not_past(slots, minutes))


def _day_people(value: str) -> list:
    """那天的事要看誰：?people=帳號名,... (要是看得到行事曆的人)；沒給就是自己"""
    owners = ids_from_accounts([a for a in (value or "").split(",") if a.strip()]) or [me()]
    for owner in owners:
        if not account.can_view_calendar(me(), owner):
            raise account.NotAllowed("只能看同一組的人的行事曆")
    return list(dict.fromkeys(owners))


@bp.route("/day/<date>")
@login_required
def day(date):
    first = schedule.parse_time(date).date()
    nxt = (first + timedelta(days=1)).isoformat()
    owners = _day_people(request.args.get("people"))
    items = account.calendar_events(me(), owners, first.isoformat(), nxt)
    items += _due_items(me(), owners, first.isoformat(), nxt)
    items.sort(key=lambda a: (a.get("busy", False), LEVEL_ORDER.get(a.get("level"), 3), a.get("start") or ""))
    now = schedule.format_time(datetime.now())
    rows = []
    for a in items:
        record = a if a.get("busy") else (database.get_assignment(a["id"]) or a)   # 別人的私事：只用「沒空」那份
        group = database.get_group(a["group_id"]) if a.get("group_id") else None
        joined = me() in database.people_of(a["id"])
        can_submit = joined and (
            (a.get("kind") == "task" and record.get("status") not in ("pending_review", *reports.APPROVED))
            or (a.get("kind") == "meeting" and record.get("needs_report") and not record.get("report_id")
                and (a.get("end") or "") <= now))
        rows.append({"item": a, "record": record, "group": group,
                     "can_edit": not a.get("busy") and account.can_edit(me(), record),
                     "can_status": joined and record.get("kind") == "task", "can_submit": can_submit,
                     "people": database.people_of(a["id"]), "owners": a.get("owners") or [],
                     "time": schedule.clock(a["start"], a["end"]) if a.get("start") else f"期限 {a.get('due')}"})
    others = [o for o in owners if o != me()]
    view = request.args.get("view") if request.args.get("view") in ("group", "person") else "me"
    return render_template("assignment.html", date=first.isoformat(), rows=rows, kind_names=KIND_NAMES,
                           status_names=STATUS_NAMES, edit_statuses=EDIT_STATUSES, owners=owners, others=others,
                           back_url=url_for("assignment.main", view=view))


def _form_fields(form) -> dict:
    """表單 → 事情的欄位 (開始、結束、期限、重複)"""
    fields = {}
    for key in ("location", "description"):
        if form.get(key, "").strip():
            fields[key] = form[key].strip()
    if form.get("start_date") and form.get("start_time"):
        fields["start"] = schedule.format_time(schedule.at_clock(form["start_date"], form["start_time"]))
        end_date = form.get("end_date") or form["start_date"]
        end_time = form.get("end_time") or form["start_time"]
        fields["end"] = schedule.format_time(schedule.at_clock(end_date, end_time))
        if fields["end"] <= fields["start"]:
            fields["end"] = schedule.format_time(schedule.parse_time(fields["start"]) + timedelta(hours=1))
    if form.get("due"):
        fields["due"] = schedule.parse_time(form["due"]).date().isoformat()
    freq = form.get("repeat")
    if freq in ("daily", "weekly") and fields.get("start"):
        rule = {"freq": freq}
        if form.get("until"):
            rule["until"] = schedule.parse_time(form["until"]).date().isoformat()
        if freq == "weekly" and form.getlist("weekdays"):
            rule["weekdays"] = sorted(int(d) for d in form.getlist("weekdays"))
        fields["repeat"] = rule
    elif freq == "none":
        fields["repeat"] = None
    return fields


@bp.route("/assignment/new", methods=["GET", "POST"])
@login_required
def new():
    if request.method == "POST":
        form = request.form
        kind = form.get("kind") if form.get("kind") in KIND_NAMES and form.get("kind") != "report" else "event"
        group_id = my_group() if form.get("scope") == "group" and my_group() else None
        people = ids_from_accounts(form.getlist("people")) if group_id else [me()]
        fields = _form_fields(form)
        if kind != "task" and not fields.get("start"):
            raise database.DataError("要填開始的日期和時間")
        if kind == "task" and not fields.get("due") and not fields.get("start"):
            raise database.DataError("工作要填期限")
        if kind == "meeting":
            fields.update(reports.meeting_fields(fields["end"]))
        title = form.get("title", "").strip() or ("沒空" if kind == "busy" else KIND_NAMES[kind])
        item = account.add_assignment(me(), title, people or [me()], group_id, kind=kind,
                                      **{k: v for k, v in fields.items() if v is not None})
        flash(f"已新增「{item['title']}」", "success")
        day_of = (item.get("start") or item.get("due"))[:10]
        return redirect(url_for("assignment.day", date=day_of))
    return render_template("assignment_form.html", item=None, people=people_of_group(my_group()) if my_group() else [],
                           chosen=[session.get("account")], kind_names=KIND_NAMES, periods=schedule.PERIODS,
                           date=request.args.get("date") or datetime.now().date().isoformat(), occurrence=None,
                           form_start="", form_end="")


@bp.route("/assignment/<aid>/edit", methods=["GET", "POST"])
@login_required
def edit(aid):
    item = database.get_assignment(aid)
    if item is None:
        raise database.DataError("找不到這件事", 404)
    if not account.can_edit(me(), item):
        raise account.NotAllowed("沒有權限修改這件事")
    if request.method == "POST":
        form = request.form
        fields = _form_fields(form)
        fields["title"] = form.get("title", "").strip() or item["title"]
        if item.get("group_id"):
            fields["people"] = ids_from_accounts(form.getlist("people")) or database.people_of(aid)
        scope, date = form.get("scope", "all"), form.get("occurrence")
        if scope == "all" or not item.get("repeat") or not date:
            account.edit_assignment(me(), aid, **fields)
        else:
            fields.pop("repeat", None)
            account.edit_occurrences(me(), aid, date, date if scope == "one" else None, **fields)
        flash("已修改", "success")
        return redirect(url_for("assignment.day", date=(fields.get("start") or fields.get("due") or date or "")[:10]
                                or datetime.now().date().isoformat()))
    occurrence = request.args.get("date") if item.get("repeat") else None
    form_start, form_end = item.get("start") or "", item.get("end") or ""
    if occurrence and form_start:                        # 重複的事：表單先填那一次的時間
        hits = schedule.occurrences(item, occurrence, schedule.parse_time(occurrence) + timedelta(days=1))
        if hits:
            form_start, form_end = schedule.format_time(hits[0][0]), schedule.format_time(hits[0][1])
    chosen = [(database.get_user(u) or {}).get("account") for u in database.people_of(aid)]
    return render_template("assignment_form.html", item=item, people=people_of_group(item["group_id"]) if item.get("group_id") else [],
                           chosen=chosen, kind_names=KIND_NAMES, periods=schedule.PERIODS, occurrence=occurrence,
                           date=occurrence or (item.get("start") or item.get("due") or "")[:10],
                           form_start=form_start, form_end=form_end)


@bp.route("/assignment/<aid>/delete", methods=["POST"])
@login_required
def delete(aid):
    item = database.get_assignment(aid)
    if item is None:
        raise database.DataError("找不到這件事", 404)
    scope, date = request.form.get("scope", "all"), request.form.get("occurrence")
    if scope == "all" or not item.get("repeat") or not date:
        account.remove_assignment(me(), aid)
        flash(f"已刪除「{item['title']}」", "success")
    else:
        n = account.remove_occurrences(me(), aid, date, date if scope == "one" else None)
        flash(f"已刪除「{item['title']}」{n} 次", "success")
    return redirect(url_for("assignment.day", date=date or (item.get("start") or item.get("due") or "")[:10]))


@bp.route("/assignment/<aid>/status", methods=["POST"])
@login_required
def status(aid):
    value = request.form.get("status")
    if value not in EDIT_STATUSES:
        raise database.DataError("做完請用「交成果」")
    account.edit_assignment(me(), aid, status=value)
    flash("狀態已更新", "success")
    return back()


@bp.route("/assignment/<aid>/submit", methods=["POST"])
@login_required
def submit(aid):
    item = database.get_assignment(aid)
    if item is None:
        raise database.DataError("找不到這件事", 404)
    note, link = request.form.get("note"), request.form.get("link")
    if item.get("kind") == "meeting":
        result = reports.submit_report(me(), item["group_id"], item["title"], note, meeting_id=aid, link=link)
    else:
        result = reports.submit_task(me(), aid, note, link)
    if result["approved"]:
        flash("已交出 (組長交的，直接批准)", "success")
    else:
        flash("已交出，等組長或教授批准" + ("" if result["on_time"] else "；超過期限，算遲交"), "success")
    return back()


@bp.route("/review")
@group_required
def review():
    items = account.pending_approvals(me(), my_group())
    return render_template("review.html", items=items, people_of=database.people_of, kind_names=KIND_NAMES)


@bp.route("/review/<aid>", methods=["POST"])
@group_required
def review_one(aid):
    approve = request.form.get("decision") == "approve"
    result = reports.review(me(), aid, approve, request.form.get("comment"))
    flash(f"已{'批准' if approve else '退回'}「{result['item']['title']}」", "success")
    return redirect(url_for("assignment.review"))


@bp.route("/free_time")
@group_required
def free_time():
    people = people_of_group(my_group())
    args = request.args
    today = datetime.now().date()
    form = {"start": args.get("start") or today.isoformat(), "end": args.get("end") or (today + timedelta(days=6)).isoformat(),
            "period": args.get("period", "all"), "from": args.get("from") or schedule.DAY_START,
            "to": args.get("to") or schedule.DAY_END, "min": int(args.get("min") or 60),
            "people": args.getlist("people") or [p["account"] for p in people if p["role"] != "faculty"]}
    if form["period"] in schedule.PERIODS:
        form["from"], form["to"] = schedule.PERIODS[form["period"]]
    elif form["period"] == "all":
        form["from"], form["to"] = schedule.DAY_START, schedule.DAY_END
    slots = None
    if args.get("search"):
        owners = [u for u in ids_from_accounts(form["people"]) if u in {p["id"] for p in people}]
        if not owners:
            raise database.DataError("至少要勾一個人")
        slots = schedule.not_past(schedule.common_free_time(owners, form["start"], form["end"], form["from"], form["to"],
                                                            form["min"]), form["min"])
    return render_template("free_time.html", people=people, form=form, slots=slots, periods=schedule.PERIODS,
                           clock=schedule.clock)