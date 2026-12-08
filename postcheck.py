"""
postcheck.py  執行後檢查 (Post-check)

team_client.py 收到 MCP tool 回傳的信封之後、印給使用者之前執行，分兩件事：

1. 依回傳狀態如實回報：
   依信封的 status (ok / needs_clarification / error) 決定第一行怎麼說，
   失敗不會被講成成功；狀態不明時也會明講。
   assign_server 找不到任務時只放 warning、status 仍是 ok，
   所以分派類工具另外依「實際改了幾項」判斷：全部沒改、只改了一部分、只是建議，都會明講。
   新工具也依實際結果決定第一行：催促變成請組長處理、回報成果超過 3 天、反映交給教授，都會明講。
2. 檢查衝突分析是否把單方說法當成事實 (mediate_conflict；submit_complaint 也檢查內容有沒有寫成事實)：
   - 使用者原話只有一方發言 (或衝突只有一個人)，就提醒「分析只依據單方說法」
   - issue_summary / root_causes 提到某個成員，卻沒寫「誰說的」，就標出那一句
   - 只憑單方說法就建議老師介入，也會提醒

只檢查與提醒，不修改 server 回傳的資料；結果交給 team_client 印出並寫進紀錄。
自我測試：python test_postcheck.py

回傳範例：
PostCheck(
    header='✅ 完成',
    warnings=[
        '原話只有單方說法，小華沒有表達意見，分析結果僅供參考，建議先聽取另一方的說法',
        '「小華都不回訊息」把單方說法寫成事實，應改成「某某認為…」',
        '「小華不負責任」把單方說法寫成事實，應改成「某某認為…」',
    ])
"""

import re  # regular expression
from dataclasses import dataclass, field  # class auto constructor, dataclass default field

# 依 status 決定回報的第一行 (key 要和 common.py 的 STATUSES 一樣)
STATUS_HEADERS = {
    "ok": ":D 完成",
    "needs_clarification": "??? 需要補充資料，這次沒有執行",
    "error": ">A< 執行失敗，資料沒有變更",
}

# assign_server skipped will appear one of those words (例如「找不到任務 t9，未更新」)
SKIPPED_WORDS = ("未更新", "已忽略")

# those words will appear when people say smth (例如「小明說」「小華覺得」)
CLAIM_VERBS = ("說", "覺得", "認為", "抱怨", "表示", "指出", "堅持", "主張", "聲稱", "想", "希望", "要求")

# 名字和動詞之間可以夾的字 (例如「小華則說」「小明也覺得」)
CLAIM_GAP = "(?:則|也|卻|又|就|一直|都)?"

# 代名詞發言 (例如「她說」「對方覺得」)；r 讓反斜線不被轉義，f 讓 { } 可以放變數
PRONOUN_CLAIM = re.compile(rf"(?:他|她|對方){CLAIM_GAP}(?:{'|'.join(CLAIM_VERBS)})")

# 分析句子裡有這些詞，代表有標明是誰的說法
ATTRIBUTION_WORDS = CLAIM_VERBS + ("據", "根據", "依", "的說法", "的觀點", "看法", "雙方", "各自")


@dataclass
class PostCheck:
    header: str                                     # 回報的第一行
    warnings: list = field(default_factory=list)    # 執行後檢查發現的問題

    def to_log(self) -> dict:
        return {"header": self.header, "warnings": list(self.warnings)}


# ===== 1. 依回傳狀態如實回報 =====
def status_header(env: dict) -> str:
    status = env.get("status")

    if status not in STATUS_HEADERS:
        return f"⚠️ 狀態不明 ({status!r})，結果可能不正確，請確認"

    if status == "ok":
        tool = env.get("tool")
        if tool == "suggest_assignments":
            return "💡 只是分派建議，沒有寫入資料"
        if tool == "assign_tasks":
            return assign_header(env)
        if tool in NEW_TOOL_HEADERS:  # 改 (new_tools.py)：新工具依結果決定第一行
            return NEW_TOOL_HEADERS[tool](env.get("data") or {}) or STATUS_HEADERS["ok"]

    return STATUS_HEADERS[status]


def assign_header(env: dict) -> str:
    """assign_tasks 回傳 ok 時，依實際改了幾項決定怎麼說"""
    data = env.get("data") or {}
    changed = len(data.get("assignments") or []) + len(data.get("unassigned") or [])
    skipped = any(w in str(msg) for msg in env.get("warnings") or [] for w in SKIPPED_WORDS)

    if changed == 0:
        return "⚠️ 沒有任何任務被分派或取消，資料沒有變更"
    if skipped:
        return f"⚠️ 部分完成：改了 {changed} 項，有些項目沒有更新，請看下方提醒"
    return STATUS_HEADERS["ok"]


# 改 (new_tools.py)：下面三個是新工具的第一行
def _nudge_header(data: dict):
    if data.get("sent_to") == "leader":
        return "📨 只有組長可以催促，已經請組長處理"
    if data.get("sent_to") is None:
        return "⚠️ 這次沒有送出催促"
    return None


def _report_header(data: dict):
    if data.get("on_time") is False:
        return "⚠️ 已回報，但超過 3 天期限，不算進小組貢獻度"
    return ":D 已回報成果，等批准後算進小組貢獻度"


def _task_header(data: dict):  # 改 (reports.py)：組員做完的工作要送審，組長的直接批准
    status = (data.get("task") or {}).get("status")
    if status == "pending_review":
        return "📤 已交出，等組長或教授批准 (送審中)，批准後才算貢獻度"
    if status == "approved":
        return ":D 完成 (組長交的，直接批准)"
    return None


def _complaint_header(data: dict):
    if data.get("escalated"):
        return ":D 已送出反映，交給教授處理"
    return ":D 已送出反映，交給組長處理"


# 改 新工具 (new_tools.py)：status 是 ok 時依資料決定第一行，回傳 None 就用一般的「完成」
NEW_TOOL_HEADERS = {
    "nudge_member": _nudge_header,
    "report_done": _report_header,
    "submit_complaint": _complaint_header,
    "update_task_status": _task_header,  # 改 (reports.py)
}


# ===== 2. 衝突分析：是不是只有單方說法 =====
def _as_list(value) -> list:
    if isinstance(value, list):
        return [str(v).strip() for v in value if str(v).strip()]
    return [str(value).strip()] if value and str(value).strip() else []


def find_speakers(user_input: str, parties: list) -> list:
    """衝突雙方之中，在原話裡有「自己發言」的人 (例如「小明說…」)"""
    verbs = "|".join(CLAIM_VERBS)
    return [p for p in parties
            if re.search(rf"{re.escape(p)}{CLAIM_GAP}(?:{verbs})", user_input or "")]


def count_voices(user_input: str, parties: list) -> int:
    """原話裡有幾方表達了意見：點名發言的人數 + 代名詞發言 (最多算一方)"""
    speakers = find_speakers(user_input, parties)
    voices = len(speakers)
    if PRONOUN_CLAIM.search(user_input or "") and voices < len(parties):
        voices += 1
    return voices


def check_conflict(env: dict, user_input: str) -> list:
    data = env.get("data") or {}
    parties = _as_list(data.get("parties"))
    warnings = []

    if len(parties) < 2:
        warnings.append(f"衝突雙方只有 {len(parties)} 人，可能只是單方抱怨或資訊不足，建議先確認另一方的說法")
        one_sided = True
    else:
        one_sided = count_voices(user_input, parties) <= 1
        if one_sided:
            speakers = find_speakers(user_input, parties)
            silent = [p for p in parties if p not in speakers]
            warnings.append(f"原話只有單方說法，{'、'.join(silent) or '另一方'}沒有表達意見，"
                            "分析結果僅供參考，建議先聽取另一方的說法")

    if not one_sided:
        return warnings

    # 分析裡提到成員、卻沒寫「誰說的」：把單方說法寫成了事實
    sentences = _as_list(data.get("issue_summary")) + _as_list(data.get("root_causes"))
    for s in sentences:
        mentions_member = any(p in s for p in parties)
        attributed = any(w in s for w in ATTRIBUTION_WORDS)
        if mentions_member and not attributed:
            warnings.append(f"「{s}」把單方說法寫成事實，應改成「某某認為…」")

    if data.get("escalate_to_teacher") is True:
        warnings.append("只憑單方說法就建議老師介入，建議先聽取雙方說法再決定")
    return warnings


# 改 (new_tools.py)：submit_complaint 的單方說法檢查
def check_complaint(env: dict) -> list:
    """反映的內容提到被反映的人，卻沒寫「誰說的」：把單方說法寫成了事實 (存進去的紀錄要是「提出者認為…」)"""
    targets = _as_list((env.get("data") or {}).get("targets"))
    summary = ((env.get("meta") or {}).get("arguments") or {}).get("issue_summary") or ""
    warnings = []
    for s in re.split(r"[。！？!?\n]", str(summary)):
        s = s.strip()
        if s and any(t in s for t in targets) and not any(w in s for w in ATTRIBUTION_WORDS):
            warnings.append(f"「{s}」把單方說法寫成事實，處理的人請當成提出者的說法")
    return warnings


# ===== 3. 主流程 =====
def run_postcheck(env: dict, user_input: str = "") -> PostCheck:
    """檢查一個回傳信封；只讀不改"""
    check = PostCheck(header=status_header(env))
    if env.get("tool") == "mediate_conflict" and env.get("status") == "ok":
        check.warnings += check_conflict(env, user_input)
    if env.get("tool") == "submit_complaint" and env.get("status") == "ok":  # 改 (new_tools.py)
        check.warnings += check_complaint(env)
    return check