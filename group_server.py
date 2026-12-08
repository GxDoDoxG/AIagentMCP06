"""
group_server.py  小組 Agent 的 MCP Server (新)

工具：
  change_leader   換組長   「把組長換成小華」

權限 (account.change_leader)：組長、教授、管理員；新組長要是這組的組員。
換組長要二次確認：寫入保護按 y 之後，chat_service 會再列出組員清單讓使用者選一次 (new_tools.second_confirm)，
選的那個才會傳到這裡 (new_leader 是帳號名)。
"""
import account
import database
import notify
import state_store
from common import make_envelope, none_if_missing
from mcp_stdio import run

AGENT = "group"

TOOLS = [
    {"name": "change_leader",
     "description": "Change the group leader to another member (leader, teacher or admin only). "
                    "The user will be asked to confirm twice.",
     "inputSchema": {"type": "object", "properties": {
         "new_leader": {"type": "string", "description": "The new leader, exactly as written"}},
         "required": ["new_leader"]}},
]


def _member(group_id: str, value: str) -> str:
    """帳號名或名字 → 這組的人的 ID (二次確認後傳來的是帳號名)"""
    user = database.find_user_by_account(value)
    if user and user["id"] in database.get_group(group_id)["members"]:
        return user["id"]
    return state_store.member_id(group_id, value)


def change_leader(args: dict) -> dict:
    user = state_store.actor()
    if user is None:
        raise database.DataError("要先登入才能換組長")
    group_id = state_store.current_group()
    value = none_if_missing(args.get("new_leader"))
    if value is None:
        return make_envelope(AGENT, "change_leader", status="needs_clarification", display="要換成誰當組長？",
                             arguments=args)
    notify.progress("找出新組長，檢查權限")
    new_leader = _member(group_id, value)
    old = database.get_group(group_id)["leader"]
    if new_leader == old:
        return make_envelope(AGENT, "change_leader", status="needs_clarification",
                             display=f"{account.display_name(old)} 本來就是組長", arguments=args)
    group = account.change_leader(user, group_id, new_leader)
    display = f"組長已經從 {account.display_name(old)} 換成 {account.display_name(new_leader)}"
    return make_envelope(AGENT, "change_leader", data={"group_id": group_id, "leader": account.display_name(new_leader),
                                                       "previous": account.display_name(old)},
                         display=display, input_summary="換組長", arguments=args)


HANDLERS = {"change_leader": change_leader}

if __name__ == "__main__":
    run(AGENT, "group-agent", TOOLS, HANDLERS)