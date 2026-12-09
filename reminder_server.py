"""
reminder_server.py  催促 Agent 的 MCP Server

工具：
  nudge_member   催促組員做事   「幫我催促小張做事」

規則都在 reminders.py (網頁組員頁的催促按鈕也用同一份)：
  只有組長可以直接催；組員、教授說的會變成請組長催；不能催自己、不能催組長；上一次還沒讀就不重複送
"""
import database
import notify
import reminders
import state_store
from common import make_envelope, none_if_missing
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


HANDLERS = {"nudge_member": nudge_member}

if __name__ == "__main__":
    run(AGENT, "reminder-agent", TOOLS, HANDLERS)