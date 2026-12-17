"""
routes_judgement.py  衝突和反映

  /judgement          judgement.html 看得到的衝突和反映 (組長看不到反映自己的；提出的人一律不顯示)
                      每次打開先檢查有沒有放太久 (7 天) 沒處理的，自動轉給教授
  /judgement/<id>     處理：改狀態 (待處理 / 處理中 / 結案)、寫處理結果、轉給教授
  /complaint          complaint.html 匿名反映組員或組長 (反映組長一定交給教授)
"""
from flask import Blueprint, flash, redirect, render_template, request, url_for

import account
import complaints
import database
from web_common import group_required, ids_from_accounts, me, my_group, people_of_group

bp = Blueprint("judgement", __name__)

STATUS_NAMES = {"open": "待處理", "in_progress": "處理中", "closed": "結案"}


@bp.route("/judgement")
@group_required
def judgement():
    gid = my_group()
    moved = complaints.escalate_overdue(gid)
    if moved:
        flash(f"有 {len(moved)} 筆放太久沒處理，已經自動轉給教授", "warning")
    items = sorted(account.visible_judgements(me(), gid), key=lambda j: j.get("created_at", ""), reverse=True)
    rows = [{"item": j, "can_handle": account.can_handle_judgement(me(), j), "to_faculty": account.for_faculty(j),
             "mine": j.get("submitter") == me()} for j in items]
    return render_template("judgement.html", rows=rows, status_names=STATUS_NAMES,
                           category_names=complaints.CATEGORY_NAMES, record_line=complaints.record_line)


@bp.route("/judgement/<jid>", methods=["POST"])
@group_required
def handle(jid):
    form = request.form
    account.handle_judgement(me(), jid, status=form.get("status") or None, result=form.get("result") or None,
                             escalate=form.get("escalate") == "1")
    flash("已更新", "success")
    return redirect(url_for("judgement.judgement"))


@bp.route("/complaint", methods=["GET", "POST"])
@group_required
def complaint():
    gid = my_group()
    if request.method == "POST":
        form = request.form
        result = complaints.submit(me(), gid, ids_from_accounts(form.getlist("targets")), form.get("category"),
                                   form.get("summary", ""), form.get("evidence"), severe=form.get("severe") == "1")
        where = "教授" if result["escalated"] else "組長"
        flash(f"已送出 (匿名)，交給{where}處理" + (f"：{'；'.join(result['reasons'])}" if result["reasons"] else ""),
              "success")
        return redirect(url_for("judgement.complaint"))
    group = database.get_group(gid)
    targets = [p for p in people_of_group(gid) if p["id"] != me() and p["role"] in ("leader", "member")]
    mine = [j for j in account.visible_judgements(me(), gid) if j.get("submitter") == me()]
    return render_template("complaint.html", targets=targets, leader=group["leader"], mine=mine,
                           category_names=complaints.CATEGORY_NAMES, status_names=STATUS_NAMES)
