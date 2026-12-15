"""
judgement_server.py  抱怨 Agent 的 MCP Server

工具：
  submit_complaint   反映組員或組長的問題 (一律匿名)   「小王都不做事，組長亂批准」

規則都在 complaints.py (網頁的反映頁也用同一份)；這裡只把名字換成 ID、整理成信封。
跟 conflict_server 的 mediate_conflict 分工：mediate_conflict 分析吵架、給建議 (不存)；
submit_complaint 是正式反映：存進 database，再通知要處理的人 (組長或教授)。
"""
import complaints
import database
import notify
import state_store
from account import display_name
from common import make_envelope, none_if_missing, parse_bool, split_names
from mcp_stdio import run

AGENT = "judgement"

TOOLS = [
    {"name": "submit_complaint",
     "description": "File a formal complaint about a team member or the group leader "
                    "(e.g. not doing work, leader approving unfairly, cheating). Always anonymous; "
                    "sent to the leader or teacher.",
     "inputSchema": {"type": "object", "properties": {
         "targets": {"type": "array", "items": {"type": "string"},
                     "description": "Members complained about, exactly as written (not the leader, use about_leader)"},
         "about_leader": {"type": "boolean", "description": "True if the user complains about the group leader"},
         "category": {"type": "string", "enum": list(complaints.CATEGORY_NAMES)},
         "issue_summary": {"type": "string",
                           "description": "What the user said, in Traditional Chinese, as the user's claim"},
         "evidence": {"type": "string", "description": "Evidence the user mentioned, or \"nothing\""},
         "escalate_to_teacher": {"type": "boolean",
                                 "description": "True only for serious cases: personal attacks, "
                                                "no participation at all, academic ethics problems"}},
         "required": ["targets", "about_leader", "category", "issue_summary", "escalate_to_teacher"]}},
]


def submit_complaint(args: dict) -> dict:
    user = state_store.actor()
    if user is None:
        raise database.DataError("要先登入才能反映問題")
    group_id = state_store.current_group()
    group = database.get_group(group_id)
    notify.progress("找出被反映的人")
    targets = [state_store.member_id(group_id, n) for n in split_names(args.get("targets"))]   # 字串、"nothing" 也可以
    if parse_bool(args.get("about_leader")):             # "false" 字串不能當成 True
        targets.append(group["leader"])
    targets = [t for t in dict.fromkeys(targets) if t != user and t not in group.get("faculty", [])]
    summary = none_if_missing(args.get("issue_summary"))
    if not targets or not summary:
        return make_envelope(AGENT, "submit_complaint", status="needs_clarification",
                             display="要反映誰？發生了什麼事？(不能反映自己或教授)", arguments=args)
    notify.progress("判斷交給組長還是教授，對照工作紀錄")
    result = complaints.submit(user, group_id, targets, args.get("category"), summary,
                               none_if_missing(args.get("evidence")), severe=parse_bool(args.get("escalate_to_teacher")))
    item, reasons = result["judgement"], result["reasons"]
    warnings = [] if result["handlers"] else ["這組還沒有教授，這筆反映先存著"]
    lines = [f"已送出反映 ({item['id']})：{'、'.join(display_name(t) for t in targets)}，"
             f"類別：{complaints.CATEGORY_NAMES[item['category']]}",
             "匿名：誰都看不到是你提的 (只有後台資料存著)",
             f"交給：{'教授' if result['escalated'] else '組長'}" + (f" (原因：{'；'.join(reasons)})" if reasons else ""),
             "-" * 40, "系統裡的工作紀錄 (給處理的人對照)："]
    lines += [complaints.record_line(t, result["records"][t]) for t in targets]
    lines += ["-" * 40, "這是單方說法，處理前會先聽被反映的人說明"]
    return make_envelope(AGENT, "submit_complaint",
                         data={"judgement_id": item["id"], "targets": [display_name(t) for t in targets],
                               "escalated": result["escalated"], "reasons": reasons,
                               "handled_by": len(result["handlers"])},
                         display="\n".join(lines), input_summary="反映組員問題", warnings=warnings, arguments=args)


HANDLERS = {"submit_complaint": submit_complaint}

if __name__ == "__main__":
    run(AGENT, "judgement-agent", TOOLS, HANDLERS)