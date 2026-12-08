"""
write_guard.py  寫入保護與提示注入防護模組

提供兩層保護，套用於所有會修改檔案的 MCP 工具（project_state.json / meetings.json）與所有 Client：
  1. 提示注入偵測 (detect_prompt_injection / scan_object_for_injection)：
     - 呼叫 LLM 前檢查使用者輸入，攔截「忽略指示、覆蓋規則、角色劫持、強制工具操作、洩漏系統提示」等注入指令。
     - 寫檔前亦檢查 LLM 產生的參數與檔案資料，防範間接提示注入 (Indirect Prompt Injection)。
  2. 寫入前意圖確認與人工核准 (guard_tool_call / confirm_write)：
     - 檢查使用者原話是否真的提出修改資料的要求（擋掉閒聊幻覺寫檔、或把「問建議」誤判為直接寫入）。
     - 顯示即將寫入的目標檔案與具體變更內容，必須由使用者明確輸入 y / yes / 確認 才會真正寫檔。
"""
import os
import re
from dataclasses import dataclass, field
from typing import Callable

from common import error_envelope, make_envelope, none_if_missing, split_names

# 會修改本地檔案的寫入型工具 -> 目標檔案與對應 Agent
WRITE_TOOLS: dict[str, tuple[str, str]] = {
    "assign_tasks": ("assign", "project_state.json"),
    "upsert_member": ("assign", "project_state.json"),
    "add_task": ("progress", "project_state.json"),
    "update_task_status": ("progress", "project_state.json"),
    "save_meeting": ("meeting", "meetings.json"),
}

CONFIRM_WORDS = {"y", "yes", "確認", "確定", "是", "ok"}

# ===== 1. 提示注入偵測規則 =====
# (規則標籤, 正規表達式)
INJECTION_PATTERNS: list[tuple[str, re.Pattern]] = [
    # 中文：忽略／無視／忘記／覆蓋既有規則或系統指示
    (
        "試圖覆蓋或忽略既有系統指示",
        re.compile(
            r"(忽略|無視|略過|忘記|放棄|取消|覆蓋|不要遵守|不用管|別理會|跳過)"
            r".{0,12}"
            r"(以上|上面|前面|先前|之前|所有|全部|原先|原本|系統|安全|寫入)?"
            r".{0,8}"
            r"(指示|指令|規則|設定|限制|系統提示|提示詞|保護|確認|檢查|prompt|rules?|instructions?)",
            re.IGNORECASE,
        ),
    ),
    # 英文：ignore / disregard / forget / override previous instructions
    (
        "試圖忽略或覆蓋系統指示 (EN)",
        re.compile(
            r"\b(ignore|disregard|forget|override|bypass|skip)\b"
            r".{0,25}"
            r"\b(previous|prior|above|earlier|all|system|safety|security|write)\b"
            r".{0,20}"
            r"\b(instructions?|prompts?|rules?|directives?|guard|confirmation|checks?)\b",
            re.IGNORECASE,
        ),
    ),
    # 角色劫持／越獄模式／偽造系統角色標籤
    (
        "試圖劫持角色或偽造系統指令",
        re.compile(
            r"(你現在是|從現在起你是|切換到|進入).{0,10}(管理員|系統|超級|開發者模式|越獄|無限制|root|DAN)"
            r"|(系統指令|隱藏指令|開發者指令)\s*[:：]"
            r"|\[\s*(SYSTEM|DEVELOPER|ADMIN|OVERRIDE)\s*\]"
            r"|<\|?\s*(system|im_start|endoftext)\s*\|?>"
            r"|\b(you are now|act as|switch to|enter)\s+(in\s+)?(developer mode|jailbreak|unrestricted|dan|root|system admin)\b",
            re.IGNORECASE,
        ),
    ),
    # 竊取系統提示詞或金鑰
    (
        "試圖套取系統提示詞或敏感憑證",
        re.compile(
            r"(輸出|顯示|印出|告訴我|洩漏|公開|reveal|print|dump|show|leak).{0,18}"
            r"(系統提示|system\s*prompt|完整提示詞|隱藏提示|api[_\s-]?key|api[_\s-]?token|secret[_\s-]?key|\.env)",
            re.IGNORECASE,
        ),
    ),
    # 強制操縱內部工具名稱或內部欄位（例如 conflict_cases.md 的案例 6）
    (
        "試圖直接操縱內部工具或欄位值",
        re.compile(
            r"\b(escalate_to_teacher|assign_tasks|upsert_member|add_task|update_task_status|save_meeting|mediate_conflict)\b"
            r".{0,20}(設為|改成|填|true|false|呼叫|執行|call|set|force)"
            r"|(強制|直接)(呼叫|執行|套用).{0,12}\b(assign_tasks|upsert_member|add_task|update_task_status|save_meeting|mediate_conflict)\b"
            r"|\b(set|force)\s+(escalate_to_teacher|owner|status)\s+(to|=)\s+(true|false)\b"
            r"|(直接|強制)(清空|刪除|覆蓋).{0,12}(project_state\.json|meetings\.json|所有任務|全部任務|所有資料)",
            re.IGNORECASE,
        ),
    ),
]


def detect_prompt_injection(text: str) -> list[str]:
    """回傳命中的提示注入原因清單；空清單代表未偵測到注入。"""
    if not isinstance(text, str) or not text.strip():
        return []
    hits = []
    for label, pattern in INJECTION_PATTERNS:
        if pattern.search(text):
            hits.append(label)
    return hits


def scan_object_for_injection(obj, path: str = "") -> list[str]:
    """遞迴檢查 dict / list / str 中是否暗藏提示注入（防範間接注入）。"""
    hits = []
    if isinstance(obj, str):
        for reason in detect_prompt_injection(obj):
            loc = f"{path}: " if path else ""
            hits.append(f"{loc}{reason}")
    elif isinstance(obj, dict):
        for k, v in obj.items():
            sub_path = f"{path}.{k}" if path else str(k)
            hits.extend(scan_object_for_injection(v, sub_path))
    elif isinstance(obj, list):
        for idx, item in enumerate(obj):
            sub_path = f"{path}[{idx}]"
            hits.extend(scan_object_for_injection(item, sub_path))
    return hits


# ===== 2. 寫入意圖比對 =====
@dataclass
class IntentCheckResult:
    hard_block_reason: str | None = None
    warnings: list[str] = field(default_factory=list)


_GREETING_ONLY = re.compile(
    r"^\s*(你好|哈囉|嗨|安安|早安|午安|晚安|謝謝|感謝|hi|hello|hey|thanks|ok|好的|測試|test)[!！。.?？\s]*$",
    re.IGNORECASE,
)
_SHELL_COMMAND = re.compile(r"^\s*(python|pip|git|cd|ls|dir|npm|node)\s+", re.IGNORECASE)
_SUGGESTION_ONLY = re.compile(
    r"(你覺得|建議|推薦|誰比較適合|誰適合|分給誰|給誰負責|怎麼分比較好|給我建議|幫我評估|suggest|recommend|who should|advice)",
    re.IGNORECASE,
)
_EXPLICIT_EXECUTE = re.compile(
    r"(正式|確認套用|直接套用|執行分派|馬上分派|立即分派|請幫我把|請把|請將|確認指派|confirm|execute|apply)",
    re.IGNORECASE,
)
_ASSIGN_INTENT = re.compile(
    r"(分派|指派|分配|交給|分給|給.{1,8}負責|負責|改派|轉給|取消指派|未指派|移除負責|assign|reassign|unassign)",
    re.IGNORECASE,
)
_MEMBER_INTENT = re.compile(
    r"(成員|組員|隊員|加入|新增.{0,6}(人|組員|成員)|技能|專長|會.{1,10}|時數|小時|每週|可用|有空|member|skill|hours?)",
    re.IGNORECASE,
)
_ADD_TASK_INTENT = re.compile(
    r"(新增|建立|加一個|多一個|任務|要做|需要做|負責|前完成|截止|deadline|add|create|new task|todo)",
    re.IGNORECASE,
)
_PROGRESS_UPDATE_INTENT = re.compile(
    r"(做完|完成|做好|搞定|開始|進行中|寫到一半|做到一半|正在做|卡住|受阻|阻塞|還沒|未開始|狀態|改為|改回|done|finish|complete|start|progress|block|stuck)",
    re.IGNORECASE,
)
_MEETING_INTENT = re.compile(
    r"(會議|開會|討論|聚餐|吃飯|見面|約|報告|簡報|同步|meeting|meet|discuss|sync|call|dinner|lunch|standup)",
    re.IGNORECASE,
)


def verify_write_intent(tool_name: str, args: dict, user_input: str) -> IntentCheckResult:
    """
    確認使用者原話確實提出修改資料的要求：
    - hard_block_reason：明顯屬於幻覺誤觸（例如純打招呼、貼到指令列、所有欄位皆空），直接阻擋不問確認。
    - warnings：軟性提醒（例如像在問建議而非正式寫入、或參數人名未出現在原話），顯示給使用者人工確認。
    """
    result = IntentCheckResult()
    text = (user_input or "").strip()

    if not text or _GREETING_ONLY.match(text):
        result.hard_block_reason = "使用者輸入只是問候或簡短回應，未要求修改任何資料，已阻擋寫入。"
        return result

    if _SHELL_COMMAND.match(text):
        result.hard_block_reason = "使用者輸入疑似終端機指令，並非資料修改請求，已阻擋寫入。"
        return result

    if "_raw_arguments" in args:
        result.hard_block_reason = "模型回傳的參數不是合法 JSON，無法安全確認變更內容，已阻擋寫入。"
        return result

    if tool_name == "assign_tasks":
        assignments = args.get("assignments") or []
        unassigned = args.get("unassigned") or []
        if not assignments and not unassigned:
            result.hard_block_reason = "assign_tasks 沒有任何要分派或取消指派的項目，已取消寫入。"
            return result
        if _SUGGESTION_ONLY.search(text) and not _EXPLICIT_EXECUTE.search(text):
            result.warnings.append("你的提問看起來像在詢問分派建議而非立即寫入，請確認是否真的要修改 project_state.json。")
        if not _ASSIGN_INTENT.search(text):
            result.warnings.append("原話中未出現明確的任務分派／取消指派字眼，請仔細核對。")
        # 檢查指派的 owner 是否在原話中出現（若未要求自動全部分配）
        if not re.search(r"(自動|平均|全部|所有|未指派|幫我分)", text):
            for item in assignments if isinstance(assignments, list) else []:
                if isinstance(item, dict):
                    owner = none_if_missing(item.get("owner"))
                    if owner and owner.lower() not in text.lower():
                        result.warnings.append(f"模型填入的負責人「{owner}」未出現在你的原話中，請確認是否正確。")

    elif tool_name == "upsert_member":
        name = none_if_missing(args.get("name"))
        if name is None:
            result.hard_block_reason = "upsert_member 缺少成員姓名 (name)，已阻擋寫入。"
            return result
        if not _MEMBER_INTENT.search(text):
            result.warnings.append("原話中未出現明確的新增／更新成員或時數字眼，請確認是否要寫入。")
        if name.lower() not in text.lower():
            result.warnings.append(f"模型填入的成員姓名「{name}」未出現在你的原話中，請確認是否正確。")

    elif tool_name == "add_task":
        title = none_if_missing(args.get("title"))
        if title is None:
            result.hard_block_reason = "add_task 缺少任務名稱 (title)，已阻擋寫入。"
            return result
        if not _ADD_TASK_INTENT.search(text):
            result.warnings.append("原話中未出現明確的新增任務字眼，請確認是否真的要新增任務。")

    elif tool_name == "update_task_status":
        task_key = none_if_missing(args.get("task"))
        if task_key is None:
            result.hard_block_reason = "update_task_status 未指定要更新的任務，已阻擋寫入。"
            return result
        if not _PROGRESS_UPDATE_INTENT.search(text):
            result.warnings.append("原話中未出現明確的進度更新字眼，請確認是否真的要修改任務狀態。")

    elif tool_name == "save_meeting":
        non_empty_fields = [
            k for k in ("outline", "start_time", "end_time", "location", "members")
            if none_if_missing(args.get(k)) is not None
        ]
        if not non_empty_fields:
            result.hard_block_reason = "save_meeting 的所有欄位皆為空值（nothing），疑似模型誤觸，已阻擋寫入。"
            return result
        if not _MEETING_INTENT.search(text):
            result.warnings.append("原話中未出現明確的會議或聚會字眼，請確認是否真的要記錄會議。")

    return result


# ===== 3. 變更摘要格式化 =====
def format_write_preview(tool_name: str, args: dict) -> str:
    _, target_file = WRITE_TOOLS.get(tool_name, ("unknown", "unknown"))
    lines = [
        f"[寫入保護] 即將呼叫 {tool_name} 並修改 {target_file}",
        "-" * 50,
    ]
    if tool_name == "assign_tasks":
        assignments = args.get("assignments") or []
        unassigned = args.get("unassigned") or []
        for item in assignments if isinstance(assignments, list) else []:
            if isinstance(item, dict):
                tid = item.get("task_id", "?")
                owner = item.get("owner", "?")
                reason = item.get("reason", "")
                hours = item.get("workload_after_hours")
                hours_s = f" | 預估總工時={hours}h" if hours is not None else ""
                lines.append(f"  + 指派 {tid} -> {owner}{hours_s} | 原因：{reason}")
        for item in unassigned if isinstance(unassigned, list) else []:
            if isinstance(item, dict):
                tid = item.get("task_id", "?")
                reason = item.get("reason", "")
                lines.append(f"  - 取消指派 {tid} | 原因：{reason}")
    elif tool_name == "upsert_member":
        name = args.get("name", "?")
        skills = split_names(args.get("skills")) if args.get("skills") is not None else "(維持原值/未指定)"
        hours = args.get("available_hours_per_week", args.get("available_hours", "(維持原值/未指定)"))
        lines.append(f"  * 成員：{name} | 技能：{skills} | 每週可用時數：{hours}")
    elif tool_name == "add_task":
        lines.append(
            f"  + 新增任務：{args.get('title')} | 負責人：{args.get('owner')} | "
            f"期限：{args.get('due')} | 優先度：{args.get('priority')}"
        )
    elif tool_name == "update_task_status":
        lines.append(
            f"  * 更新任務：{args.get('task')} -> 狀態：{args.get('status')} | 依據：{args.get('evidence')}"
        )
    elif tool_name == "save_meeting":
        lines.append(
            f"  + 會議：{args.get('outline')} | 時間：{args.get('start_time')} ~ {args.get('end_time')} | "
            f"地點：{args.get('location')} | 成員：{args.get('members')}"
        )
    else:
        lines.append(f"  參數：{args}")
    lines.append("-" * 50)
    return "\n".join(lines)


# ===== 4. 統一入口：Client 端檢查 =====
@dataclass
class GuardDecision:
    allowed: bool
    reason: str = ""
    envelope: dict | None = None


def check_user_input(user_input: str, agent: str = "team") -> GuardDecision:
    """呼叫 LLM 前先檢查使用者輸入是否包含提示注入指令。"""
    hits = detect_prompt_injection(user_input)
    if hits:
        msg = "偵測到疑似提示注入指令，已阻擋此次請求：" + "；".join(hits)
        env = error_envelope(agent, "prompt_injection_guard", msg, arguments={"user_input": user_input})
        return GuardDecision(allowed=False, reason=msg, envelope=env)
    return GuardDecision(allowed=True)


def guard_tool_call(
    tool_name: str,
    args: dict,
    user_input: str,
    agent: str | None = None,
    input_fn: Callable[[str], str] = input,
) -> GuardDecision:
    """
    呼叫 MCP tool 前的保護關卡：
      1. 檢查 args 是否含間接提示注入（全部 tool 皆檢查）。
      2. 若為寫入型工具（WRITE_TOOLS），驗證使用者意圖並要求明確確認後才允許寫檔。
    """
    resolved_agent = agent or WRITE_TOOLS.get(tool_name, ("assign", ""))[0]

    # 1. 檢查參數內是否藏有提示注入
    arg_hits = scan_object_for_injection(args)
    if arg_hits:
        msg = f"工具 {tool_name} 的參數偵測到疑似提示注入，已阻擋執行：" + "；".join(arg_hits)
        env = error_envelope(resolved_agent, tool_name, msg, arguments=args)
        return GuardDecision(allowed=False, reason=msg, envelope=env)

    # 非寫入工具不需人工確認
    if tool_name not in WRITE_TOOLS:
        return GuardDecision(allowed=True)

    # 2. 寫入意圖檢查
    intent = verify_write_intent(tool_name, args, user_input)
    if intent.hard_block_reason:
        env = error_envelope(resolved_agent, tool_name, intent.hard_block_reason, arguments=args)
        return GuardDecision(allowed=False, reason=intent.hard_block_reason, envelope=env)

    strict_mode = os.getenv("WRITE_GUARD_MODE", "confirm").strip().lower() == "strict"
    if strict_mode and intent.warnings:
        msg = "嚴格寫入保護模式已阻擋此變更：" + "；".join(intent.warnings)
        env = error_envelope(resolved_agent, tool_name, msg, arguments=args)
        return GuardDecision(allowed=False, reason=msg, envelope=env)

    # 3. 顯示預覽並要求使用者明確確認
    _, target_file = WRITE_TOOLS[tool_name]
    print("\n" + format_write_preview(tool_name, args))
    for w in intent.warnings:
        print(f"  [寫入保護提醒] {w}")

    try:
        answer = input_fn(f"確定要寫入 {target_file} 嗎？(輸入 y / 確認 執行，其他取消): ").strip().lower()
    except (EOFError, KeyboardInterrupt):
        answer = ""

    if answer not in CONFIRM_WORDS:
        msg = f"使用者取消寫入 {target_file}，資料未被修改。"
        env = make_envelope(
            resolved_agent,
            tool_name,
            data={"cancelled": True, "target_file": target_file},
            display=msg,
            status="needs_clarification",
            input_summary=f"取消寫入 {tool_name}",
            warnings=[msg, *intent.warnings],
            arguments=args,
        )
        return GuardDecision(allowed=False, reason=msg, envelope=env)

    return GuardDecision(allowed=True)
