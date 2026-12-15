"""
judgement_server.py  抱怨 Agent 的 MCP Server

工具：
  submit_complaint   反映組員或組長的問題 (一律匿名)   「小王都不做事，組長亂批准」
  list_complaints    看反映 (組長、教授看自己要處理的；組員只看自己提的) 「有哪些反映還沒處理」
  handle_complaint   處理反映：改狀態、寫結果、轉給教授 (組長、教授)  「j002 結案，已經跟他談過」

規則都在 complaints.py (網頁的反映頁也用同一份)；這裡只把名字換成 ID、整理成信封。
跟 conflict_server 的 mediate_conflict 分工：mediate_conflict 分析吵架、給建議 (不存)；
submit_complaint 是正式反映：存進 database，再通知要處理的人 (組長或教授)。
"""
import account
import complaints
import database
import notify
import result_cache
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
    {"name": "list_complaints",
     "description": "List the complaints the user can see (leader / teacher: the ones they handle; "
                    "members: only their own).",
     "inputSchema": {"type": "object", "properties": {
         "status": {"type": "string", "description": "open / in_progress / closed, or \"nothing\" (all)"}},
         "required": []}},
    {"name": "handle_complaint",
     "description": "Leader or teacher handles a complaint: change its status, write the result, or pass it to the teacher.",
     "inputSchema": {"type": "object", "properties": {
         "complaint": {"type": "string", "description": "Complaint id (e.g. j002) or words in it"},
         "status": {"type": "string", "enum": ["open", "in_progress", "closed"]},
         "result": {"type": "string", "description": "What was done, copied from the user, or \"nothing\""},
         "escalate": {"type": "boolean", "description": "true to pass it to the teacher"}},
         "required": ["complaint"]}},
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


STATUS_NAMES = {"open": "待處理", "in_progress": "處理中", "closed": "結案"}
STATUS_WORDS = {"待處理": "open", "處理中": "in_progress", "結案": "closed", "已結案": "closed", "處理完": "closed"}


def _complaint_line(j: dict) -> str:
    targets = "、".join(display_name(t) for t in j.get("targets") or [])
    where = "教授" if account.for_faculty(j) else "組長"
    return (f"{j['id']} | {STATUS_NAMES.get(j.get('status'), j.get('status'))} | 反映：{targets} | "
            f"{complaints.CATEGORY_NAMES.get(j.get('category'), j.get('category') or '')} | 在{where}手上 | {j.get('summary') or j.get('topic') or ''}"
            + (f" | 結果：{j['result']}" if j.get("result") else ""))


@result_cache.cached("list_complaints", ["judgement", "group", "account"])
def list_complaints(args: dict) -> dict:
    user = state_store.actor()
    if user is None:
        raise database.DataError("要先登入才能看反映")
    group_id = state_store.current_group()
    status = STATUS_WORDS.get(str(args.get("status") or "").strip(), args.get("status"))
    status = status if status in STATUS_NAMES else None
    notify.progress("找出你看得到的反映 (提出的人一律匿名)")
    items = [j for j in account.visible_judgements(user, group_id, status) if j.get("type") == "complaint"]
    mine = [j for j in items if account.can_handle_judgement(user, j)]
    lines = [f"你看得到的反映{('(' + STATUS_NAMES[status] + ')') if status else ''}：{len(items)} 筆，"
             f"等你處理的 {sum(j.get('status') != 'closed' for j in mine)} 筆", "-" * 40]
    lines += [_complaint_line(j) for j in items[-20:]] or ["(沒有反映)"]
    return make_envelope(AGENT, "list_complaints", data={"complaints": [j["id"] for j in items]},
                         display="\n".join(lines + ["-" * 40, "提出的人一律匿名"]), input_summary="看反映",
                         arguments=args)


def handle_complaint(args: dict) -> dict:
    user = state_store.actor()
    if user is None:
        raise database.DataError("要先登入才能處理反映")
    group_id = state_store.current_group()
    key = str(none_if_missing(args.get("complaint")) or "").strip()
    items = [j for j in account.visible_judgements(user, group_id) if j.get("type") == "complaint"
             and j.get("status") != "closed" and account.can_handle_judgement(user, j)]
    found = [j for j in items if j["id"] == key] or [j for j in items if key and key in (j.get("summary") or "")]
    if len(found) != 1:
        lines = [_complaint_line(j) for j in items[-10:]] or ["(沒有等你處理的反映)"]
        return make_envelope(AGENT, "handle_complaint", status="needs_clarification",
                             display="要處理哪一筆？(說編號，例如 j002)\n" + "\n".join(lines), arguments=args)
    status = STATUS_WORDS.get(str(args.get("status") or "").strip(), none_if_missing(args.get("status")))
    escalate = parse_bool(args.get("escalate"))
    result = none_if_missing(args.get("result"))
    if status is None and not escalate and result is None:
        return make_envelope(AGENT, "handle_complaint", status="needs_clarification",
                             display=f"{found[0]['id']} 要怎麼處理？(處理中、結案、寫結果，或轉給教授)", arguments=args)
    notify.progress("更新反映的狀態，通知相關的人")
    item = account.handle_judgement(user, found[0]["id"], status, result, escalate)
    lines = [f"已處理 {item['id']}：{STATUS_NAMES.get(item.get('status'), item.get('status'))}"]
    if result:
        lines.append(f"處理結果：{result}")
    if escalate:
        lines.append("已轉給教授")
    if item.get("status") == "closed":
        lines.append("已通知提出的人 (通知裡不會出現是誰提的)")
    return make_envelope(AGENT, "handle_complaint", data={"judgement_id": item["id"], "status": item.get("status")},
                         display="\n".join(lines), input_summary=f"處理反映 {item['id']}", arguments=args)


HANDLERS = {"submit_complaint": submit_complaint, "list_complaints": list_complaints,
            "handle_complaint": handle_complaint}

if __name__ == "__main__":
    run(AGENT, "judgement-agent", TOOLS, HANDLERS)
