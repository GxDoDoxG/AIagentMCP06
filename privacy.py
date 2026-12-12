"""
privacy.py  執行紀錄的隱私處理 (紀錄與隱私)

common.log_run() 寫入 agent_runs.jsonl 之前，用 sanitize_run() 處理整份紀錄：

1. 不保存原始輸入：user_input 只留字數；信封裡任何地方出現的原話 (例如寫入保護擋下
   提示注入時，meta.arguments.user_input 會放整句原話) 也換成 [原話已移除]。
2. 遮蔽組員姓名：姓名和帳號名換成「成員1、成員2…」，同一筆紀錄內同一人用同一個代號。
   - 名單來源：網頁版的帳號資料 (data/account.json 的姓名與帳號)、命令列版的
     project_state.json，以及信封內 parties / members / owner / name 這類欄位的值。
   - name_mask 的代號 (USER_u003) 本身不是姓名，保留，方便對照使用紀錄。
   - 另外記錄每個代號「是否出現在使用者原話中」(names_in_input)，
     原話不保存，仍然可以從紀錄看出模型是否編造了原話沒提到的人。
3. 遮蔽金鑰：.env 與環境變數中名稱含 KEY / TOKEN / SECRET / PASSWORD 的值，
   以及看起來像 token 的字串，一律換成 [REDACTED]。

遞迴處理整份信封 (display、data、warnings、input_summary、meta…)，
之後新增的欄位也會自動遮蔽。不修改傳進來的原始信封。

自我測試：python test_privacy.py
"""
import copy
import json
import os
import re
from pathlib import Path

BASE_DIR = Path(__file__).parent
STATE_FILE = BASE_DIR / "project_state.json"
ENV_FILE = BASE_DIR / ".env"

REDACTED = "[REDACTED]"
INPUT_REMOVED = "[原話已移除]"
NAME_LABEL = "成員"
INPUT_KEYS = {"user_input", "original_input", "raw_input", "utterance"}  # 這些欄位的值一定是原話
MIN_ECHO_LEN = 4  # 原話至少幾個字才去信封裡找 (太短會誤刪一般字)

# 信封中存放人名的欄位 (任何層級)
NAME_KEYS = {"parties", "members", "owner", "name", "attendees", "assignee"}
# 這些不是組員姓名，不遮蔽
NOT_NAMES = {"我", "我們", "自己", "本人", "大家", "全組", "i", "me", "we", "us",
             "nothing", "none", "null", "n/a", "not mentioned", "unknown"}
SECRET_ENV_HINTS = ("KEY", "TOKEN", "SECRET", "PASSWORD")
MIN_SECRET_LEN = 6

# 看起來像金鑰的字串
SECRET_PATTERNS = [
    re.compile(r"(?i)\bbearer\s+[A-Za-z0-9._~+/=-]{8,}"),
    re.compile(r"\b(?:sk|pk|rk|ghp|gho|ghu|ghs|github_pat|xox[abprs])[-_][A-Za-z0-9_-]{8,}"),
    re.compile(r"(?i)\b(?:api[_-]?key|token|secret|password)\s*[:=]\s*['\"]?[^\s'\",]{6,}"),
    # 32 字元以上、同時有英文與數字的連續字串 (Cloudflare token、hex 金鑰等)
    re.compile(r"\b(?=[A-Za-z0-9_-]*[A-Za-z])(?=[A-Za-z0-9_-]*\d)[A-Za-z0-9_-]{32,}\b"),
]


# ===== 1. 金鑰 =====
def _read_env_file(path: Path) -> dict:
    values = {}
    try:
        text = path.read_text(encoding="utf-8-sig")
    except OSError:
        return values
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        values[key.strip().removeprefix("export ").strip()] = value.strip().strip("'\"")
    return values


def load_secrets(env_file: Path = None) -> list:
    """收集所有金鑰的值；長的排前面，避免只遮到一部分"""
    candidates = dict(_read_env_file(env_file or ENV_FILE))
    candidates.update(os.environ)
    secrets = {
        value for key, value in candidates.items()
        if any(hint in key.upper() for hint in SECRET_ENV_HINTS)
        and isinstance(value, str) and len(value.strip()) >= MIN_SECRET_LEN
    }
    return sorted((s.strip() for s in secrets), key=len, reverse=True)


def redact_secrets(text: str, secrets: list) -> str:
    for secret in secrets:
        text = text.replace(secret, REDACTED)
    for pattern in SECRET_PATTERNS:
        text = pattern.sub(REDACTED, text)
    return text


# ===== 2. 姓名 =====
def _split(value) -> list:
    if isinstance(value, (list, tuple)):
        out = []
        for v in value:
            out += _split(v)
        return out
    if not isinstance(value, str):
        return []
    # 不用「和、與、跟」切開：會把「林和平」這種名字切壞
    return [p.strip() for p in re.split(r"[,，、;；/]|\band\b", value) if p.strip()]


def _is_name(text: str) -> bool:
    if text.lower() in NOT_NAMES or REDACTED in text or text.startswith("USER_u"):
        return False
    if len(text) > 20:  # 太長的是句子，不是名字
        return False
    # 單一中文字或單一英文字母容易誤遮 (例如「明」「I」)，不當成名字
    return len(text) >= 2


def load_state_names(state_file: Path = None) -> list:
    try:
        state = json.loads((state_file or STATE_FILE).read_text(encoding="utf-8-sig"))
    except (OSError, json.JSONDecodeError):
        return []
    names = []
    for m in state.get("members", []) or []:
        if isinstance(m, dict):
            names += _split(m.get("name"))
        else:
            names += _split(m)
    for t in state.get("tasks", []) or []:
        if isinstance(t, dict):
            names += _split(t.get("owner"))
    return names


def load_account_names() -> list:
    """網頁版：data/account.json 裡每個人的姓名與帳號名；讀不到 (例如命令列版) 就回傳空清單"""
    try:
        import database
        users = database.list_users()
    except Exception:
        return []
    names = []
    for u in users:
        names += _split(u.get("name"))
        names += _split(u.get("account"))
    return names


def collect_names(obj) -> list:
    """遞迴找出信封中 NAME_KEYS 欄位的值 (依出現順序)"""
    names = []
    if isinstance(obj, dict):
        for key, value in obj.items():
            if key in NAME_KEYS:
                names += _split(value)
            names += collect_names(value)
    elif isinstance(obj, list):
        for item in obj:
            names += collect_names(item)
    return names


def _name_pattern(name: str) -> re.Pattern:
    escaped = re.escape(name)
    if re.fullmatch(r"[A-Za-z][A-Za-z .'-]*", name):
        # 英文名字要整個字相符，「Lin」不能遮到「Linux」
        return re.compile(rf"(?<![A-Za-z]){escaped}(?![A-Za-z])", re.IGNORECASE)
    return re.compile(escaped)


class NameMasker:
    def __init__(self, names, involved=()):
        """names：要遮蔽的所有名字；involved：這次信封裡實際出現的名字 (只對它們記錄 names_in_input)"""
        self.labels = {}  # 原名 -> 代號
        self.involved = {n.lower() for n in involved}
        for name in names:
            if _is_name(name) and name.lower() not in {n.lower() for n in self.labels}:
                self.labels[name] = f"{NAME_LABEL}{len(self.labels) + 1}"
        # 長的名字先換，避免「小明華」被「小明」換掉一半
        self._ordered = sorted(self.labels.items(), key=lambda kv: len(kv[0]), reverse=True)

    def mask(self, text: str) -> str:
        for name, label in self._ordered:
            text = _name_pattern(name).sub(label, text)
        return text

    def presence(self, user_input: str) -> dict:
        """這次信封裡出現的每個人：代號 -> 是否出現在使用者原話中"""
        return {label: bool(_name_pattern(name).search(user_input or ""))
                for name, label in self.labels.items() if name.lower() in self.involved}


# ===== 3. 原話 =====
def remove_input(obj, user_input: str):
    """拿掉信封裡的原話：INPUT_KEYS 欄位整個換掉；其他字串裡出現整句原話的部分也換掉"""
    text = (user_input or "").strip()

    def walk(o):
        if isinstance(o, dict):
            return {k: (INPUT_REMOVED if k in INPUT_KEYS and isinstance(v, str) and v.strip() else walk(v))
                    for k, v in o.items()}
        if isinstance(o, list):
            return [walk(v) for v in o]
        if isinstance(o, str) and len(text) >= MIN_ECHO_LEN and text in o:
            return o.replace(text, INPUT_REMOVED)
        return o

    return walk(obj)


# ===== 4. 遞迴遮蔽 =====
def _walk(obj, fn):
    if isinstance(obj, str):
        return fn(obj)
    if isinstance(obj, dict):
        return {(fn(k) if isinstance(k, str) else k): _walk(v, fn) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_walk(v, fn) for v in obj]
    return obj


def sanitize_run(envelope: dict, user_input: str = "", model: str = "",
                 state_file: Path = None, env_file: Path = None) -> dict:
    """回傳可以寫進紀錄的內容：不含原始輸入、姓名、金鑰"""
    env = copy.deepcopy(envelope) if isinstance(envelope, dict) else {"raw": str(envelope)}
    user_input = user_input or ""
    secrets = load_secrets(env_file)

    # 順序：先拿掉原話，再遮金鑰，最後遮名字 (避免金鑰被當成名字)
    env = remove_input(env, user_input)
    env = _walk(env, lambda s: redact_secrets(s, secrets))
    involved = collect_names(env)
    masker = NameMasker(involved + load_state_names(state_file) + load_account_names(), involved)
    env = _walk(env, masker.mask)

    return {
        "input": {
            "chars": len(user_input),
            "names_in_input": masker.presence(user_input),
        },
        "model": redact_secrets(model or "", secrets),
        "envelope": env,
    }
