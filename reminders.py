"""
reminders.py  催促組員 (網頁 members.html 的按鈕和 MCP 的 nudge_member 共用)

規則 (只有組長可以催促別人；管理員什麼都能做，也可以直接催)：
  組長說      → 直接通知那個組員，附上他還沒完成的工作
  組員、教授說 → 不會直接催，改成通知組長「某某請你催促小張」，由組長決定
  不能催促自己；不能催促組長 (組長不做事請用反映，會交給教授)
  同一個人前一次的催促還沒讀，就不再重複送 (避免洗版)
"""
import account
import database

FINISHED = {"approved", "done"}
SHOW_TASKS = 5                                           # 通知裡最多列幾件沒完成的工作


def unfinished(group_id: str, uid: str, task: str = None) -> list:
    """這個人在這組還沒完成的工作 (有期限的先列)；有給 task 就只留標題或代號對得上的"""
    items = [a for a in database.assignments_of_user(uid)
             if a.get("group_id") == group_id and a.get("status") not in FINISHED
             and (a.get("due") or a.get("kind") in ("task", "report") or a.get("task_code"))]
    if task:
        items = [a for a in items if task in a["title"] or a["title"] in task or a.get("task_code") == task] or items
    return sorted(items, key=lambda a: (a.get("due") or "9999", a["title"]))


def nudge(actor: str, group_id: str, target_id: str, task: str = None, message: str = None) -> dict:
    """
    催促：組長 (或管理員) 直接通知對方；其他人改成請組長催。
    回傳 {sent_to: "member" / "leader" / None (剛催過、這次沒送), target, unfinished, text}
    """
    group = database.get_group(group_id)
    if group is None:
        raise database.DataError("找不到小組", 404)
    role = account.role_of(actor, group_id)
    direct = role == "leader" or account.is_admin(actor)
    if role is None and not direct:
        raise account.NotAllowed("不是這組的人")
    if target_id == actor:
        raise database.DataError("不能催促自己")
    if target_id == group["leader"]:
        raise account.NotAllowed("不能催促組長；組長沒做事可以用「反映問題」，會交給教授處理")
    if target_id not in group["members"]:
        raise account.NotAllowed("只能催促組員")
    task, message = (task or "").strip() or None, (message or "").strip() or None
    work = unfinished(group_id, target_id, task)
    work_text = "；".join(a["title"] + (f" (期限 {a['due']})" if a.get("due") else "") for a in work[:SHOW_TASKS])
    target = account.display_name(target_id)

    if not direct:                                       # 組員、教授：請組長催
        text = f"{account.display_name(actor)} 請你催促 {target}" + (f"：{task}" if task else "") + \
               (f" ({message})" if message else "")
        database.add_notification(group["leader"], "nudge_request", text, target=target_id)
        return {"sent_to": "leader", "target": target, "unfinished": work, "text": text}

    pending = [n for n in database.unread_notifications(target_id) if n.get("type") == "nudge"]
    if pending:
        return {"sent_to": None, "target": target, "unfinished": work,
                "text": f"{target} 還沒看上一次的催促 ({pending[-1]['created_at'][:16]})，這次先不重複送"}
    text = "組長提醒你：" + (message or (f"記得完成「{task}」" if task else "記得完成你的工作"))
    if work_text:
        text += f"。還沒完成：{work_text}"
    database.add_notification(target_id, "nudge", text, from_user=actor)
    return {"sent_to": "member", "target": target, "unfinished": work, "text": text}
