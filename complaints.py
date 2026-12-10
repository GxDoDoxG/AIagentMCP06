"""
complaints.py  反映組員或組長的問題 (網頁 complaint.html 和 MCP 的 submit_complaint 共用)

提出的人一律匿名：網頁和通知都不會出現 (account.judgement_for)；
存檔時也是加密的 (E1，anon_crypto.py)：只拿到 data/judgement.json 的人看不出是誰提的。
交給教授 (escalated)，有下面任何一個就算：
  1. 反映的是組長 (組長看不到反映自己的)
  2. 很嚴重：提出的人勾「情況嚴重」(聊天是 LLM 判斷)，或類別是人身攻擊、學術倫理，或內容有嚴重的字 (SEVERE_WORDS)
  3. 同一個人被反映 REPEAT_LIMIT (3) 次 (還沒結案的，含這次；同一個人重複反映也算)
  4. 放太久：OVERDUE_DAYS (7) 天沒有任何處理 (escalate_overdue，打開衝突頁或用聊天時檢查)
不交給教授的通知組長。一律標單方說法，附上被反映的人在 database 的工作紀錄給處理的人參考。
"""
from datetime import datetime, timedelta

import account
import anon_crypto
import database
import reports
import schedule

REPEAT_LIMIT = 3                                        # 同一個人被反映幾次就交給教授
OVERDUE_DAYS = 7                                        # 幾天沒處理就自動交給教授
SEVERE_CATEGORIES = {"personal_attack", "academic_dishonesty"}
SEVERE_WORDS = ("人身攻擊", "辱罵", "霸凌", "威脅", "騷擾", "抄襲", "作弊", "造假", "偽造", "代寫", "完全不參與", "失聯")
CATEGORY_NAMES = {"not_working": "不做事", "unfair_approval": "亂批准", "personal_attack": "人身攻擊",
                  "academic_dishonesty": "學術倫理", "other": "其他"}


def work_record(group_id: str, uid: str) -> dict:
    """被反映的人在 database 裡的工作紀錄 (給處理的人對照，不是判決)"""
    today = datetime.now().strftime("%Y-%m-%d")
    tasks = [a for a in database.assignments_of_user(uid) if a.get("group_id") == group_id and a.get("kind") == "task"]
    finished = [a for a in tasks if a.get("status") in reports.APPROVED]
    late = [a for a in tasks if a.get("status") not in reports.APPROVED and a.get("due") and a["due"] < today]
    row = reports.contribution(group_id).get(uid, {})
    return {"tasks": len(tasks), "finished": len(finished), "overdue": len(late),
            "score": row.get("score", 0.0), "pending": row.get("pending", 0)}


def record_line(uid: str, r: dict) -> str:
    """工作紀錄排成一行"""
    return (f"{account.display_name(uid)}：工作 {r['tasks']} 件、完成 {r['finished']} 件、過期沒完成 {r['overdue']} 件；"
            f"貢獻 {r['score']:g} 分、送審中 {r['pending']} 件")


def submit(actor: str, group_id: str, target_ids: list, category: str, summary: str, evidence: str = None,
           severe: bool = False) -> dict:
    """
    存一筆反映，判斷交給組長還是教授，再通知對方 (通知裡不會出現提出的人)。
    回傳 {judgement, escalated, reasons, handlers, records}
    """
    group = database.get_group(group_id)
    if group is None:
        raise database.DataError("找不到小組", 404)
    if account.role_of(actor, group_id) is None and not account.is_admin(actor):
        raise account.NotAllowed("不是這組的人，不能反映這組的問題")
    targets = [t for t in dict.fromkeys(target_ids or []) if t != actor]
    outsiders = [t for t in targets if t not in group["members"]]
    if outsiders:
        raise database.DataError("只能反映這組的組員或組長")
    summary = (summary or "").strip()
    if not targets or not summary:
        raise database.DataError("要選反映誰，也要寫發生了什麼事 (不能反映自己或教授)")
    category = category if category in CATEGORY_NAMES else "other"

    reasons = []
    if group["leader"] in targets:
        reasons.append("反映的是組長")
    if severe:
        reasons.append("情況嚴重")
    if category in SEVERE_CATEGORIES:
        reasons.append(f"類別是{CATEGORY_NAMES[category]}")
    words = [w for w in SEVERE_WORDS if w in summary + str(evidence or "")]
    if words:
        reasons.append(f"內容提到「{'、'.join(words)}」")
    still_open = [j for j in database.list_judgements(group_id)
                  if j.get("type") == "complaint" and j.get("status") != "closed"]
    for t in targets:
        count = sum(t in (j.get("targets") or []) for j in still_open) + 1
        if count >= REPEAT_LIMIT:
            reasons.append(f"{account.display_name(t)} 已經被反映 {count} 次")

    records = {t: work_record(group_id, t) for t in targets}
    item = database.add_judgement(group_id, type="complaint", **anon_crypto.seal_submitter(actor, group_id),   # E1：提出者加密後才存
                                  targets=targets, category=category,
                                  summary=summary, evidence=(evidence or "").strip() or None, anonymous=True,
                                  one_sided=True, escalated=bool(reasons), escalate_reasons=reasons, records=records)
    handlers = sorted(group.get("faculty", [])) if account.for_faculty(item) else [group["leader"]]
    who = "、".join(account.display_name(t) for t in targets)
    for h in handlers:
        database.add_notification(h, "complaint", f"有人反映了 {who} ({CATEGORY_NAMES[category]})，請到衝突頁處理",
                                  judgement_id=item["id"])
    return {"judgement": item, "escalated": bool(reasons), "reasons": reasons, "handlers": handlers,
            "records": records}


def escalate_overdue(group_id: str, days: int = OVERDUE_DAYS, now=None) -> list:
    """還沒結案、還在組長手上、超過 days 天沒有任何處理的，自動交給教授並通知；回傳轉過去的 ID"""
    now = schedule.parse_time(now) if now else datetime.now()
    group = database.get_group(group_id) or {}
    moved = []
    for j in database.list_judgements(group_id):
        if j.get("status") == "closed" or account.for_faculty(j):
            continue
        last = schedule.parse_time((j.get("updated_at") or j.get("created_at"))[:16])
        if now - last < timedelta(days=days):
            continue
        reasons = list(j.get("escalate_reasons") or []) + [f"超過 {days} 天沒處理"]
        database.update_judgement(j["id"], escalated=True, escalate_reasons=reasons)
        for teacher in group.get("faculty", []):
            database.add_notification(teacher, "complaint", f"有一筆反映超過 {days} 天沒處理，轉給你 ({j['id']})",
                                      judgement_id=j["id"])
        moved.append(j["id"])
    return moved
