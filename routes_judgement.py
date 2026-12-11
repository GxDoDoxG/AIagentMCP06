"""
routes_judgement.py  衝突和反映

  /complaint          complaint.html 衝突與反映 (原本的「衝突處理」和「匿名反映」合併成一頁)
                      左邊：匿名反映組員或組長 (反映組長一定交給教授)
                      右邊：「我提過的」，組長 / 教授多一區「交給我處理的」；
                            每筆是可展開的清單，收起時跟原本一樣一行，展開看案件資訊、處理
                      每次打開先檢查有沒有放太久 (7 天) 沒處理的，自動轉給教授
  /judgement          舊網址，導到 /complaint (提醒或書籤裡的舊連結還能用)
  /judgement/<id>     處理：改狀態 (待處理 / 處理中 / 結案)、寫處理結果、轉給教授
"""
from flask import Blueprint, flash, redirect, render_template, request, url_for

import account
import complaints
import database
from web_common import group_required, ids_from_accounts, me, my_group, people_of_group

bp = Blueprint("judgement", __name__)

STATUS_NAMES = {"open": "待處理", "in_progress": "處理中", "closed": "結案"}


def _rows(gid: str) -> list:
    """看得到的衝突和反映 (組長看不到反映自己的；提出的人一律不顯示)，新的在前面"""
    items = sorted(account.visible_judgements(me(), gid), key=lambda j: j.get("created_at", ""), reverse=True)
    return [{"item": j, "can_handle": account.can_handle_judgement(me(), j), "to_faculty": account.for_faculty(j),
             "mine": j.get("submitter") == me()} for j in items]


@bp.route("/judgement")
@group_required
def judgement():
    return redirect(url_for("judgement.complaint", open=request.args.get("open")))


@bp.route("/judgement/<jid>", methods=["POST"])
@group_required
def handle(jid):
    form = request.form
    account.handle_judgement(me(), jid, status=form.get("status") or None, result=form.get("result") or None,
                             escalate=form.get("escalate") == "1")
    flash("已更新", "success")
    return redirect(url_for("judgement.complaint", open=jid) + f"#j-{jid}")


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
    moved = complaints.escalate_overdue(gid)
    if moved:
        flash(f"有 {len(moved)} 筆放太久沒處理，已經自動轉給教授", "warning")
    group = database.get_group(gid)
    targets = [p for p in people_of_group(gid) if p["id"] != me() and p["role"] in ("leader", "member")]
    rows = _rows(gid)
    return render_template("complaint.html", targets=targets, leader=group["leader"],
                           mine=[r for r in rows if r["mine"]], others=[r for r in rows if not r["mine"]],
                           open_id=request.args.get("open"),
                           category_names=complaints.CATEGORY_NAMES, status_names=STATUS_NAMES,
                           record_line=complaints.record_line)
