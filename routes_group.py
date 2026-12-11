"""
routes_group.py  建立小組、小組頁、公告、組員管理

  /group/new                        new_group.html 建立小組 (建立的學生是組長，一定要選教授)
  /team                             team.html 基本資訊、公告 (可以篩選身分、日期)、近期會議、貢獻度、工作狀態
  /announcements/new                發公告 (組長、組員、教授都可以，顏色不一樣)
  /announcements/<id>/delete        刪公告 (發的人、組長、教授)
  /team/members                     members.html 組員管理
  /team/members/add                 用帳號名加組員
  /team/members/<uid>/remove        移出組員 / 自己離開
  /team/members/<uid>/info          改技能、每週時數 (組長或本人)
  /team/leader                      換組長 (從組員清單選)
  /team/faculty                     改指導教授 (選單複選，至少一位)
  /team/nudge/<uid>                 催促 (組長直接催，其他人變成請組長催)
"""
from flask import Blueprint, flash, redirect, render_template, request, session, url_for

import account
import database
import reminders
import reports
from web_common import back, group_required, ids_from_accounts, is_admin, login_required, me, my_group, people_of_group

bp = Blueprint("group", __name__)

ROLE_NAMES = {"leader": "組長", "member": "組員", "faculty": "教授", "admin": "管理員"}


@bp.route("/group/new", methods=["GET", "POST"])
@login_required
def new_group():
    teachers = database.list_users("teacher")
    if request.method == "POST":
        form = request.form
        members = [a for a in form.get("members", "").replace(",", "\n").splitlines() if a.strip()]
        group = account.create_group(me(), form.get("name", ""), form.get("goal", ""), members,
                                     form.getlist("faculty"), leader_account=form.get("leader_account") or None)
        session["group_id"] = group["id"]
        flash(f"小組「{group['name']}」建立好了", "success")
        return redirect(url_for("group.team"))
    return render_template("new_group.html", teachers=teachers)


@bp.route("/team")
@group_required
def team():
    gid = my_group()
    group = database.get_group(gid)
    role = request.args.get("role") or None
    since, until = request.args.get("since") or None, request.args.get("until") or None
    info = database.member_info(gid)
    tasks = sorted((a for a in database.assignments_of_group(gid) if a.get("kind") == "task"),
                   key=lambda a: (a.get("due") or "9999", a["title"]))
    return render_template(
        "team.html", group=group, people=people_of_group(gid), info=info,
        announcements=database.list_announcements(gid, role=role, since=since, until=until),
        filters={"role": role or "", "since": since or "", "until": until or ""}, role_names=ROLE_NAMES,
        can_post=account.can(me(), "post_announcement", gid), can_delete=account.can_delete_announcement,
        meetings=reports.meeting_records(gid), percent=reports.contribution_percent(gid),
        contribution=reports.contribution(gid), tasks=tasks, people_of=database.people_of,
        status_text=reports.STATUS_TEXT, me=me())


@bp.route("/announcements/new", methods=["POST"])
@group_required
def post_announcement():
    account.post_announcement(me(), my_group(), request.form.get("text", ""))
    flash("公告已發出", "success")
    return redirect(url_for("group.team"))


@bp.route("/announcements/<pid>/delete", methods=["POST"])
@group_required
def delete_announcement(pid):
    account.delete_announcement(me(), pid)
    flash("公告已刪除", "success")
    return redirect(url_for("group.team"))


@bp.route("/team/members")
@group_required
def members():
    gid = my_group()
    can = {action: account.can(me(), action, gid)
           for action in ("add_member", "remove_member", "change_leader", "set_faculty")}
    return render_template("members.html", group=database.get_group(gid), people=people_of_group(gid),
                           info=database.member_info(gid), teachers=database.list_users("teacher"), can=can,
                           role_names=ROLE_NAMES, me=me())


@bp.route("/team/members/add", methods=["POST"])
@group_required
def add_member():
    account.add_member_by_account(me(), my_group(), request.form.get("account", ""))
    flash("組員已加入", "success")
    return redirect(url_for("group.members"))


@bp.route("/team/members/<uid>/remove", methods=["POST"])
@group_required
def remove_member(uid):
    gid = my_group()
    account.require(me(), "remove_member", gid, uid)
    database.remove_member(gid, uid)
    if uid == me():                                      # 自己離開：回到沒選小組的狀態
        session.pop("group_id", None)
        flash("已經離開小組", "success")
        return redirect(url_for("assignment.main"))
    flash(f"{account.display_name(uid)} 已移出小組", "success")
    return redirect(url_for("group.members"))


@bp.route("/team/members/<uid>/info", methods=["POST"])
@group_required
def member_info(uid):
    gid = my_group()
    if uid != me() and account.role_of(me(), gid) != "leader" and not is_admin():
        raise account.NotAllowed("只有組長或本人可以改")
    skills = [s.strip() for s in request.form.get("skills", "").replace("，", ",").split(",") if s.strip()]
    hours = request.form.get("hours", "").strip()
    database.set_member_info(gid, uid, skills=skills, available_hours_per_week=float(hours) if hours else None)
    flash("已更新", "success")
    return redirect(url_for("group.members"))


@bp.route("/team/leader", methods=["POST"])
@group_required
def change_leader():
    new_leader = ids_from_accounts([request.form.get("account", "")])
    if not new_leader:
        raise database.DataError("請選新組長")
    account.change_leader(me(), my_group(), new_leader[0])
    flash(f"組長換成 {account.display_name(new_leader[0])}", "success")
    return redirect(url_for("group.members"))


@bp.route("/team/faculty", methods=["POST"])
@group_required
def set_faculty():
    account.set_faculty(me(), my_group(), request.form.getlist("faculty"))
    flash("指導教授已更新", "success")
    return redirect(url_for("group.members"))


@bp.route("/team/nudge/<uid>", methods=["POST"])
@group_required
def nudge(uid):
    result = reminders.nudge(me(), my_group(), uid, request.form.get("task"), request.form.get("message"))
    if result["sent_to"] == "leader":
        flash(f"只有組長可以催促，已經請組長處理 {result['target']}", "info")
    elif result["sent_to"] == "member":
        flash(f"已催促 {result['target']}", "success")
    else:
        flash(result["text"], "warning")
    return back(url_for("group.members"))
