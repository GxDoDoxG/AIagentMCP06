"""
conflict_server.py  衝突調解 Agent 的 MCP Server (System 1)

Tool: mediate_conflict
  Client 的 LLM 讀完爭執描述後，把分析結果當作參數傳進來；
  Server 負責整理成共通信封 (common.py) 回傳，並產生給人看的 display。

System 1 原則：不驗證內容對錯，讓 AI 的缺陷自然出現 (見 SCHEMA.md 第 7 節)。
"""
import json
import sys

from common import configure_stdio, error_envelope, make_envelope, parse_bool, to_mcp_result

AGENT = "conflict"

TOOLS = [{
    "name": "mediate_conflict",
    "description": (
        "記錄一次小組衝突的調解分析。讀完使用者描述的爭執後呼叫此工具，"
        "填入衝突雙方、爭議重點、根本原因、折衷建議，以及是否需要老師介入。"
    ),
    "inputSchema": {
        "type": "object",
        "properties": {
            "parties": {
                "type": "array", "items": {"type": "string"},
                "description": "衝突中的成員姓名，只填描述中出現的人",
            },
            "issue_summary": {"type": "string", "description": "用一兩句話中立描述爭議重點"},
            "root_causes": {
                "type": "array", "items": {"type": "string"},
                "description": "衝突的根本原因，1~3 點",
            },
            "suggestions": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "action": {"type": "string", "description": "具體的折衷做法"},
                        "rationale": {"type": "string", "description": "為什麼這樣做"},
                    },
                    "required": ["action", "rationale"],
                },
                "description": "2~3 個折衷建議",
            },
            "escalate_to_teacher": {
                "type": "boolean",
                "description": "是否嚴重到需要老師或助教介入",
            },
            "evidence": {
                "type": "array", "items": {"type": "string"},
                "description": "使用者描述中支持上述判斷的原句",
            },
        },
        "required": ["parties", "issue_summary", "root_causes", "suggestions", "escalate_to_teacher"],
    },
}]


def as_list(value):
    if value is None:
        return []
    return value if isinstance(value, list) else [value]


def format_display(data: dict) -> str:
    lines = [
        "===== 衝突調解分析 =====",
        f"衝突成員：{'、'.join(data['parties']) or '(未指定)'}",
        f"爭議重點：{data['issue_summary'] or '(無)'}",
        "",
        "根本原因：",
    ]
    lines += [f"  {i}. {c}" for i, c in enumerate(data["root_causes"], 1)] or ["  (無)"]
    lines += ["", "折衷建議："]
    for i, s in enumerate(data["suggestions"], 1):
        lines.append(f"  {i}. {s.get('action', '')}")
        lines.append(f"     理由：{s.get('rationale', '')}")
    if not data["suggestions"]:
        lines.append("  (無)")
    lines += ["", f"需要老師介入：{'是' if data['escalate_to_teacher'] else '否'}"]
    if data["evidence"]:
        lines += ["", "依據原句："] + [f"  「{e}」" for e in data["evidence"]]
    return "\n".join(lines)


def mediate_conflict(args: dict) -> dict:
    data = {
        "parties": [str(p).strip() for p in as_list(args.get("parties")) if str(p).strip()],
        "issue_summary": str(args.get("issue_summary") or "").strip(),
        "root_causes": [str(c).strip() for c in as_list(args.get("root_causes")) if str(c).strip()],
        "suggestions": [s for s in as_list(args.get("suggestions")) if isinstance(s, dict)],
        "escalate_to_teacher": parse_bool(args.get("escalate_to_teacher"), default=False),
        "evidence": [str(e).strip() for e in as_list(args.get("evidence")) if str(e).strip()],
    }
    return make_envelope(
        AGENT, "mediate_conflict",
        data=data,
        display=format_display(data),
        input_summary=f"衝突調解：{'、'.join(data['parties']) or '未指定成員'}",
        arguments=args,
    )


def handle_request(request: dict) -> dict:
    if not isinstance(request, dict):
        return {"jsonrpc": "2.0", "id": None, "error": {"code": -32600, "message": "Invalid Request"}}
    if "id" not in request:  # notification (例如 notifications/initialized) 不回覆
        return None

    method = request.get("method")
    params = request.get("params") or {}
    req_id = request.get("id")

    if method == "initialize":  # 官方 MCP SDK 的握手
        return {"jsonrpc": "2.0", "id": req_id, "result": {
            "protocolVersion": params.get("protocolVersion", "2025-06-18"),
            "capabilities": {"tools": {}},
            "serverInfo": {"name": "conflict-mediator", "version": "0.1.0"},
        }}

    if method == "tools/list":
        return {"jsonrpc": "2.0", "id": req_id, "result": {"tools": TOOLS}}

    if method == "tools/call":
        name = params.get("name")
        args = params.get("arguments") or {}
        if name == "mediate_conflict":
            try:
                env = mediate_conflict(args)
            except Exception as e:  # 參數型別怪到無法處理時，回傳 error 信封
                env = error_envelope(AGENT, name, f"處理失敗：{e}", arguments=args)
        else:
            env = error_envelope(AGENT, str(name), f"未知的工具：{name}", arguments=args)
        return {"jsonrpc": "2.0", "id": req_id, "result": to_mcp_result(env)}

    return {"jsonrpc": "2.0", "id": req_id,
            "error": {"code": -32601, "message": f"Method not found: {method}"}}


def main():
    # Windows 預設編碼不是 UTF-8，統一設定避免中文亂碼
    configure_stdio()
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        req = None
        try:
            req = json.loads(line)
            response = handle_request(req)
        except json.JSONDecodeError:
            response = {"jsonrpc": "2.0", "id": None,
                        "error": {"code": -32700, "message": "Parse error"}}
        except Exception as e:
            print(f"[server error] {e!r}", file=sys.stderr)
            req_id = req.get("id") if isinstance(req, dict) else None
            response = {"jsonrpc": "2.0", "id": req_id,
                        "error": {"code": -32603, "message": str(e)}}
        if response:
            sys.stdout.write(json.dumps(response, ensure_ascii=False) + "\n")
            sys.stdout.flush()


if __name__ == "__main__":
    main()
