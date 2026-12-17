"""
reminder_server.py  催促 Agent 的 MCP Server

工具：
  nudge_member      催促組員做事   「幫我催促小張做事」
  my_notifications  看我的通知     「我有什麼通知」「通知都標成已讀」(標成已讀以外會用 result_cache)

規則都在 reminders.py (網頁組員頁的催促按鈕也用同一份)：
  只有組長可以直接催；組員、教授說的會變成請組長催；不能催自己、不能催組長；上一次還沒讀就不重複送
"""
import database
import notify
import reminders
import result_cache
import state_store
from common import make_envelope, none_if_missing, parse_bool
from mcp_stdio import run

AGENT = "reminder"

TOOLS = [
    {"name": "nudge_member",
     "description": "Remind (nudge) a team member to do their work. Only the leader can nudge directly; "
                    "for other users it becomes a request to the leader.",
     "inputSchema": {"type": "object", "properties": {
         "target": {"type": "string", "description": "Member to nudge, exactly as written"},
         "task": {"type": "string", "description": "Which task, copied from the user, or \"nothing\" (all unfinished work)"},
         "message": {"type": "string", "description": "Extra words for the member copied from the user, or \"nothing\""}},
         "required": ["target", "task", "message"]}},
    {"name": "my_notifications",
     "description": "Show the user's notifications (通知、提醒、有人找我嗎); mark_read true to mark them as read.",
     "inputSchema": {"type": "object", "properties": {
         "mark_read": {"type": "boolean", "description": "true only if the user asks to mark them read (標成已讀)"}},
         "required": []}},
]


def nudge_member(args: dict) -> dict:
    user = state_store.actor()
    if user is None:
        raise database.DataError("要先登入才能催促")
    group_id = state_store.current_group()
    notify.progress("找出要催促的人")
    target = state_store.member_id(group_id, str(args.get("target") or ""))
    if target == user:
        return make_envelope(AGENT, "nudge_member", status="needs_clarification", display="不能催促自己喔，要催誰？",
                             arguments=args)
    notify.progress("檢查是不是組長、是不是剛催過")
    result = reminders.nudge(user, group_id, target, none_if_missing(args.get("task")),
                             none_if_missing(args.get("message")))
    work = "；".join(a["title"] for a in result["unfinished"][:reminders.SHOW_TASKS]) or "(沒有)"
    if result["sent_to"] == "leader":
        display = (f"只有組長可以催促組員，已經請組長處理 {result['target']} 的事\n"
                   f"{result['target']} 還沒完成的工作：{work}")
        summary = f"請組長催促 {result['target']}"
    elif result["sent_to"] == "member":
        display, summary = f"已催促 {result['target']}\n通知內容：{result['text']}", f"催促 {result['target']}"
    else:
        display, summary = result["text"], "這次沒有送出催促"
    return make_envelope(AGENT, "nudge_member",
                         data={"sent_to": result["sent_to"], "target": result["target"],
                               "unfinished": len(result["unfinished"])},
                         display=display, input_summary=summary,
                         warnings=[] if result["sent_to"] else ["避免重複催促"], arguments=args)


NOTIFY_LIMIT = 10                                         # 最多列幾則


@result_cache.cached("my_notifications", ["notification", "account"],
                     skip=lambda args: parse_bool(args.get("mark_read")))   # 標成已讀會改資料，不用快取
def my_notifications(args: dict) -> dict:
    user = state_store.actor()
    if user is None:
        raise database.DataError("要先登入才能看通知")
    notify.progress("讀你的通知")
    unread = list(reversed(database.unread_notifications(user)))
    recent = [n for n in database.notifications_of(user, NOTIFY_LIMIT) if n.get("read")]
    lines = [f"沒看過的通知 {len(unread)} 則" + (f"，先列最新的 {NOTIFY_LIMIT} 則" if len(unread) > NOTIFY_LIMIT else ""),
             "-" * 40]
    lines += [f"● {n['created_at']} | {n['message']}" for n in unread[:NOTIFY_LIMIT]] or ["(沒有新的通知)"]
    if recent and len(unread) < NOTIFY_LIMIT:
        lines += ["", "看過的："] + [f"  {n['created_at']} | {n['message']}" for n in recent[:NOTIFY_LIMIT - len(unread)]]
    marked = 0
    if parse_bool(args.get("mark_read")):
        for n in unread:
            database.mark_read(n["id"], user)
            marked += 1
        lines.append(f"\n已經把 {marked} 則標成看過了")
    elif unread:
        lines.append("\n要標成看過，可以說「通知都標成已讀」")
    return make_envelope(AGENT, "my_notifications", data={"unread": len(unread), "marked": marked},
                         display="\n".join(lines + ["-" * 40]), input_summary="看通知", arguments=args)


HANDLERS = {"nudge_member": nudge_member, "my_notifications": my_notifications}

if __name__ == "__main__":
    run(AGENT, "reminder-agent", TOOLS, HANDLERS)
