"""
mcp_stdio.py  新的 MCP server (calendar、judgement、reminder) 共用的 stdin / stdout 迴圈

跟組員的 server 一樣是一行一個 JSON-RPC (initialize、tools/list、tools/call)，
多做了三件事 (都交給 state_store)：
  1. state_store.begin：拿出 chat_service 加的 _group_id、_actor，並記住進度通知的 progressToken
  2. state_store.denied：看 account.TOOL_RULES，這個人能不能用這個工具
  3. 工具丟出的錯誤 (例如名字不在這組) 變成錯誤信封，不會讓 server 當掉
"""
import json
import sys

import database
import state_store
from common import configure_stdio, error_envelope, to_mcp_result


def handle_request(req: dict, agent: str, server_name: str, tools: list, handlers: dict):
    """處理一個 JSON-RPC 請求；通知 (沒有 id) 回傳 None"""
    if not isinstance(req, dict):
        return {"jsonrpc": "2.0", "id": None, "error": {"code": -32600, "message": "Invalid Request"}}
    if "id" not in req:
        return None
    req_id, method, params = req["id"], req.get("method"), req.get("params") or {}
    if method == "initialize":
        result = {"protocolVersion": params.get("protocolVersion", "2025-06-18"),
                  "capabilities": {"tools": {}}, "serverInfo": {"name": server_name, "version": "0.1.0"}}
    elif method == "tools/list":
        result = {"tools": tools}
    elif method == "tools/call" and params.get("name") in handlers:
        name = params["name"]
        args = params.get("arguments") or {}
        state_store.begin(args, params)
        try:
            envelope = state_store.denied(agent, name, args) or handlers[name](args)
        except (database.DataError, ValueError) as e:            # 規則不符、名字找不到…
            envelope = error_envelope(agent, name, str(e), args)
        result = to_mcp_result(envelope)
    else:
        message = f"Unknown method or tool: {method} {params.get('name') or ''}".strip()
        return {"jsonrpc": "2.0", "id": req_id, "error": {"code": -32601, "message": message}}
    return {"jsonrpc": "2.0", "id": req_id, "result": result}


def run(agent: str, server_name: str, tools: list, handlers: dict):
    """一直讀 stdin，每行一個請求，結果印到 stdout (跟組員的 server 的 main 一樣)"""
    configure_stdio()
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        req = None
        try:
            req = json.loads(line)
            res = handle_request(req, agent, server_name, tools, handlers)
        except json.JSONDecodeError:
            res = {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "Parse error"}}
        except Exception as e:                                    # 回報錯誤而不是當掉，client 才不會一直等
            print(f"[server error] {e!r}", file=sys.stderr)
            req_id = req.get("id") if isinstance(req, dict) else None
            res = {"jsonrpc": "2.0", "id": req_id, "error": {"code": -32603, "message": str(e)}}
        if res:
            print(json.dumps(res, ensure_ascii=False), flush=True)