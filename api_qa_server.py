"""
api_qa_server.py  專案 API 說明的 MCP server

讀 api.json (專案每個 .py 的 API 說明都在裡面)，提供 5 個工具給 client：
  list_modules()                     有哪些 .py，每個一句話說明          ← 第 1 次問 LLM 用 (很短)
  list_apis(module, category)        某個 .py 有哪些 API，每個一句話說明  ← 第 2 次問 LLM 用 (只有一個檔案)
  get_api(names, module)             選中的 API 的完整說明 (可以一次好幾個) ← 第 3 次問 LLM 用
  get_source(names, module)          直接讀 .py：API 在第幾行、裡面呼叫了哪些 API (誰呼叫誰)、原本的程式碼
  search_api(query, module, limit)   用關鍵字找 API (不用 LLM，LLM 沒選到時的備案)
分三次、每次只給需要的部分，就不用一次把整份 api.json 塞給 LLM (會超過 token 上限)。

get_source 怎麼讀程式碼：
  用 ast (Python 內建，把程式碼解析成樹) 找到那個函式，回傳：
    lines     在第幾行到第幾行
    calls     函式裡呼叫了哪些函式：同一個 .py 有寫說明的、別的 .py 的 API (例如 database.add_member) 是 api，
              同一個檔案其他的是 internal；
              client 把「呼叫了哪些 api」(只有名稱，英文) 交給 LLM，LLM 才能總結誰呼叫誰
    original  原本的程式碼 (include_code 時才有，給人看，不送給 LLM)
  .py 要放在這個資料夾 (或環境變數 API_QA_SRC_DIR)；說明裡寫了 "path" 就照 path 找。

api.json 格式 (每個 .py 一項；llm 是給 LLM 的英文簡短說明，zh 是給人看的中文詳細說明)：
  {"modules": [
     {"module": "database.py",
      "llm": {"description": "one short English line"},
      "zh":  {"description": "中文摘要\n詳細說明…", "details": [...], ...},
      "path": "database.py"  (可以不寫；.py 不在這個資料夾時才要寫，相對於 API_QA_SRC_DIR),
      "functions": [
        {"name", "category", "writes", "expose_to_llm", "identity_params",
         "inputSchema": {... 參數說明用英文 ...},
         "llm": {"description": "English, brief", "returns": "English, brief"},
         "zh":  {"description", "params", "returns", "errors", "steps", "notes", "expose_reason"}}]},
     ... 之後的 .py 照樣加在這裡 ...
  ]}
  送給 LLM 的只有 llm 和 inputSchema (英文)；zh 只顯示給人看，所以可以寫得很長、很詳細，不影響速度。
  zh.description 第一行是摘要 (列清單、搜尋結果只顯示這行)，第二行以後是詳細說明 (選到時全部印出來)。

加新的 .py 說明有兩種方式 (可以混用)：
  1. 加在 api.json 的 modules 裡
  2. 一個 .py 寫成一個 json，丟進 api_docs/ 資料夾 (例如 api_docs/calendar_server.json)；
     格式可以直接是一個 module，也可以是 {"modules": [...]}。範本：api_docs/_template.json (底線開頭的不會讀)
  改了或丟了新檔案不用重開 server，下次查詢會自動重新讀。

執行方式：
  python api_qa_server.py            當 MCP server (stdin / stdout，一行一個 JSON-RPC)
  python api_qa_server.py --check    檢查 api.json 的格式
  python api_qa_server.py 換組長     直接在終端機用關鍵字查，最相關的那個印出中文詳細說明 (不用 LLM)
回傳格式和組員的 server 一樣是「信封」，放在 content[0].text。
自我測試：python test_api_qa.py
"""
import ast
import json
import os
import re
import sys
import uuid
from datetime import datetime
from pathlib import Path

API_FILE = Path(os.getenv("API_QA_FILE") or Path(__file__).with_name("api.json"))
API_DIR = Path(os.getenv("API_QA_DIR") or Path(__file__).with_name("api_docs"))   # 也可以一個 .py 一個 json 丟這裡
SRC_DIR = Path(os.getenv("API_QA_SRC_DIR") or Path(__file__).parent)              # 專案的 .py 放哪裡 (get_source 讀程式碼用)
AGENT = "api_qa"
SCHEMA_VERSION = "1.0"


# ===== 1. 讀 api.json (檔案沒變就用上次讀的) =====
_cache = {"stamp": None, "modules": [], "warnings": []}


def _source_files(path=None, docs_dir=None) -> list:
    """
    要讀哪些檔案：api.json，加上 api_docs/ 資料夾裡的每個 .json (檔名底線開頭的不讀，例如 _template.json)。
    測試時只給 path 就只讀那個檔案。
    """
    files = [Path(path or API_FILE)]
    folder = Path(docs_dir) if docs_dir else (None if path else API_DIR)
    if folder and folder.is_dir():
        files += sorted(f for f in folder.glob("*.json") if not f.name.startswith("_"))
    return [f for f in files if f.exists()]


def _modules_in(data) -> list:
    """一個檔案裡的 modules：可以是 {"modules": [...]}，也可以直接是一個 module"""
    if isinstance(data, dict) and isinstance(data.get("modules"), list):
        return data["modules"]
    if isinstance(data, dict) and "functions" in data:
        return [data]
    raise ValueError("要是 {\"modules\": [...]}，或是一個有 module 和 functions 的物件")


def load_modules(path: Path = None, docs_dir: Path = None):
    """回傳 (modules, 提醒)；api.json 和 api_docs/ 裡的檔案有新增或修改才重新讀"""
    files = _source_files(path, docs_dir)
    if not files:
        return [], [f"找不到 {Path(path or API_FILE).name}，api_docs/ 裡也沒有說明檔"]
    stamp = tuple((str(f), f.stat().st_mtime_ns, f.stat().st_size) for f in files)
    if _cache["stamp"] == stamp:
        return _cache["modules"], _cache["warnings"]
    modules, warnings = [], []
    for file in files:
        try:
            raw = _modules_in(json.loads(file.read_text(encoding="utf-8-sig")))
        except (ValueError, OSError) as e:
            warnings.append(f"{file.name} 讀不了，已略過：{e}")
            continue
        for i, m in enumerate(raw):
            if not isinstance(m, dict) or not m.get("module") or not isinstance(m.get("functions"), list):
                warnings.append(f"{file.name} 第 {i + 1} 項缺少 module 或 functions，已略過")
                continue
            m.setdefault("llm", {})
            m.setdefault("zh", {})
            m["_file"] = file.name
            m["functions"] = [f for f in m["functions"] if isinstance(f, dict) and f.get("name")]
            for f in m["functions"]:
                f.setdefault("llm", {})
                f.setdefault("zh", {})
            modules.append(m)
    _cache.update(stamp=stamp, modules=modules, warnings=warnings)
    return modules, warnings


def find_module(modules, name: str):
    """用檔名找 module；大小寫、有沒有 .py 都可以"""
    key = (name or "").lower().removesuffix(".py")
    return next((m for m in modules if m["module"].lower().removesuffix(".py") == key), None)


CJK_CHAR = re.compile(r"[\u3000-\u303f\u4e00-\u9fff\uff00-\uffef]")


def _has_cjk(value) -> bool:
    return bool(CJK_CHAR.search(json.dumps(value, ensure_ascii=False)))


def check_file(path: Path = None, docs_dir: Path = None) -> list:
    """
    檢查 api.json：該有的欄位、名稱有沒有重複、參數對不對得上，
    以及送給 LLM 的部分 (llm、inputSchema) 不能有中文
    """
    modules, problems = load_modules(path, docs_dir)
    seen_modules = {}
    for m in modules:
        if m["module"] in seen_modules:
            problems.append(f"{m['module']} 出現兩次 ({seen_modules[m['module']]}、{m['_file']})")
        seen_modules[m["module"]] = m["_file"]
        if not m["llm"].get("description"):
            problems.append(f"{m['module']} 缺少 llm.description (第 1 步給 LLM 看的英文說明)")
        if not m["zh"].get("description"):
            problems.append(f"{m['module']} 缺少 zh.description (給人看的中文說明)")
        if _has_cjk(m["llm"]):
            problems.append(f"{m['module']} 的 llm 有中文，給 LLM 的要用英文")
        llm_internal, zh_internal = set(m["llm"].get("internal") or {}), set(m["zh"].get("internal") or {})
        if llm_internal and zh_internal and llm_internal != zh_internal:
            problems.append(f"{m['module']} 的 llm.internal 和 zh.internal 名稱對不上：{sorted(llm_internal ^ zh_internal)}")
        names = set()
        for f in m["functions"]:
            where = f"{m['module']} › {f['name']}"
            if f["name"] in names:
                problems.append(f"{where} 名稱重複")
            names.add(f["name"])
            if not f["llm"].get("description"):
                problems.append(f"{where} 缺少 llm.description")
            for key in ("description", "params", "returns"):
                if key not in f["zh"]:
                    problems.append(f"{where} 缺少 zh.{key}")
            if _has_cjk(f["llm"]) or _has_cjk(f.get("inputSchema") or {}):
                problems.append(f"{where} 的 llm 或 inputSchema 有中文，給 LLM 的要用英文")
            props = set(((f.get("inputSchema") or {}).get("properties") or {}))
            if set(f["zh"].get("params") or {}) != props:
                problems.append(f"{where} 的 zh.params 和 inputSchema 的參數對不上")
    return problems


# ===== 2. 關鍵字搜尋 (LLM 沒選到時的備案) =====
CJK = re.compile(r"[一-鿿]+")
WORD = re.compile(r"[a-z0-9]+")
STOP = {"怎麼", "如何", "什麼", "可以", "哪個", "哪些", "我要", "我想", "請問", "幫我", "一下", "要怎",
        "麼做", "的話", "這個", "那個", "一個", "是否", "有沒", "時候", "這份", "做到", "api"}
SYNONYMS = {
    "刪掉": ["delete", "刪除"], "刪除": ["delete"], "拿掉": ["remove", "移除"], "移除": ["remove"],
    "踢出": ["remove", "移除"], "離開": ["remove"], "新增": ["create", "add", "建立"], "加": ["add"],
    "建立": ["create", "新增"], "加入": ["add"], "註冊": ["create", "user"], "修改": ["update", "change"],
    "改成": ["update", "change"], "換": ["change"], "查": ["get", "list", "query"], "列出": ["list"],
    "找": ["find", "get", "search"], "組長": ["leader"], "小組": ["group"], "整組": ["group"],
    "組員": ["member"], "成員": ["member"], "人數": ["member"], "加人": ["add", "member"], "拉人": ["add", "member"], "教授": ["faculty"], "老師": ["faculty", "teacher"],
    "使用者": ["user"], "帳號": ["user", "account"], "事情": ["assignment"], "行程": ["assignment"],
    "任務": ["assignment"], "衝突": ["judgement"], "抱怨": ["judgement"], "提醒": ["notification"],
    "通知": ["notification"], "使用紀錄": ["usage"], "快取": ["cache"], "密碼": ["password"],
    "已讀": ["read", "標記"], "空閒": ["free"], "有空": ["free", "空閒"], "什麼時候": ["time"], "何時": ["time"], "沒空": ["busy"], "日曆": ["calendar"],
    "行事曆": ["calendar"], "會議": ["meeting"], "批准": ["approve"], "驗收": ["approve"], "催": ["nudge"],
    "公告": ["announcement"], "貢獻": ["contribution"],
}
FIELD_WEIGHTS = {"name": 5, "description_zh": 3, "description": 2, "category": 2, "params": 1,
                 "returns_zh": 1, "steps_zh": 1, "notes_zh": 1, "errors": 1, "expose_reason_zh": 1}


def terms(text: str, expand: bool = False) -> set:
    """英文拆單字；中文沒有空格，每兩個字一組 (換組長 → 換組、組長)；expand 時加上 SYNONYMS"""
    text = (text or "").lower()
    result = {w for w in WORD.findall(text) if len(w) >= 2}
    for seq in CJK.findall(text):
        if len(seq) == 1:
            result.add(seq)
        result.update(seq[i:i + 2] for i in range(len(seq) - 1))
    if expand:
        for word, extra in SYNONYMS.items():
            if word in text:
                result.update(extra)
    return result - STOP


def _field_texts(fn: dict) -> dict:
    """搜尋時看的欄位：英文 (llm、inputSchema) 和中文 (zh) 都找，使用者用中文或英文問都可以"""
    props = (fn.get("inputSchema") or {}).get("properties") or {}
    zh, llm = fn.get("zh") or {}, fn.get("llm") or {}
    return {
        "name": fn.get("name", "").replace("_", " "),
        "description_zh": zh.get("description", ""),
        "description": llm.get("description", ""),
        "category": fn.get("category", ""),
        "params": " ".join([*props, *map(str, (zh.get("params") or {}).values())]),
        "returns_zh": f"{zh.get('returns', '')} {llm.get('returns', '')}",
        "steps_zh": " ".join(map(str, zh.get("steps") or [])),
        "notes_zh": " ".join(map(str, zh.get("notes") or [])),
        "errors": " ".join(str(e.get("when", "")) for e in zh.get("errors") or [] if isinstance(e, dict)),
        "expose_reason_zh": zh.get("expose_reason", ""),
    }


def score_api(fn: dict, query: str, query_terms: set):
    """每個關鍵詞取它出現的欄位裡最高的權重，加總；直接打了 API 名稱再加 10"""
    fields = {k: v.lower() for k, v in _field_texts(fn).items()}
    score, matched = 0, []
    for t in query_terms:
        best = max((FIELD_WEIGHTS[k] for k, text in fields.items() if t in text), default=0)
        if best:
            score += best
            matched.append(t)
    if fn.get("name", "").lower() in query.lower():
        score += 10
    return score, sorted(matched)


# ===== 3. 讀程式碼 (get_source 用) =====
_ast_cache = {}   # 檔案路徑 → (修改時間和大小, 解析好的樹, 每一行)；檔案沒變就不重新解析


def source_path(module: dict) -> Path:
    """這個 module 的 .py 在哪：說明裡有 path 就用 path，沒有就是 SRC_DIR/檔名"""
    return SRC_DIR / (module.get("path") or module["module"])


def _parse(file: Path):
    """讀 .py 並用 ast 解析成樹；回傳 (樹, 每一行的 list)"""
    stamp = (file.stat().st_mtime_ns, file.stat().st_size)
    hit = _ast_cache.get(str(file))
    if hit and hit[0] == stamp:
        return hit[1], hit[2]
    text = file.read_text(encoding="utf-8-sig")
    tree = ast.parse(text)
    _ast_cache[str(file)] = (stamp, tree, text.splitlines())
    return tree, text.splitlines()


DEF_TYPES = (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)


def _find_def(tree, name: str):
    """在樹裡找函式或類別；名稱有點的是 類別.方法 (例如 ApiQA.ask)"""
    body, found = tree.body, None
    for part in name.split("."):
        found = next((n for n in body if isinstance(n, DEF_TYPES) and n.name == part), None)
        if found is None:
            return None
        body = found.body
    return found


def _calls(node, name: str, module: dict, tree, modules: list = ()) -> list:
    """
    函式裡呼叫了哪些函式 (照程式碼順序，不重複)：
      同一個 .py 裡有寫說明的是 api，其他在同一個檔案定義的是 internal (例如 _load、_writing)；
      呼叫別的 .py 的 API (例如 account.py 裡的 database.add_member(...)) 也算 api，名稱是 database.add_member
    內建的、別的套件的 (json.dumps、len…) 不列
    """
    documented = {f["name"]: f for f in module["functions"]}
    top = {n.name for n in tree.body if isinstance(n, DEF_TYPES)}
    others = {m["module"].removesuffix(".py"): m for m in modules if m is not module}      # 其他有說明的 .py
    imported = {}                                       # 程式裡 import 的名字 → 真的模組名稱 (import database as db)
    for n in ast.walk(tree):
        if isinstance(n, ast.Import):
            imported.update({a.asname or a.name: a.name for a in n.names})
    owner = name.split(".")[0] if "." in name else (name if isinstance(node, ast.ClassDef) else None)
    owner_node = _find_def(tree, owner) if owner else None
    methods = {n.name for n in getattr(owner_node, "body", []) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))}
    if isinstance(node, ast.ClassDef):                   # 類別只看 __init__ (其他方法另外查 類別.方法)
        node = ast.Module(body=[n for n in node.body if getattr(n, "name", "") == "__init__"], type_ignores=[])
    found = []
    for sub in ast.walk(node):
        if not isinstance(sub, ast.Call):
            continue
        func, called = sub.func, None
        if isinstance(func, ast.Name) and func.id in top:
            called = func.id
        elif isinstance(func, ast.Attribute) and isinstance(func.value, ast.Name) and func.value.id == "self" \
                and func.attr in methods:
            called = f"{owner}.{func.attr}"                 # self.tool(...) → ApiQA.tool (self.show 是變數不是方法，不算)
        elif isinstance(func, ast.Attribute) and isinstance(func.value, ast.Name) \
                and imported.get(func.value.id) in others:   # database.add_member(...) → 別的 .py 的 API
            other = others[imported[func.value.id]]
            if any(f["name"] == func.attr for f in other["functions"]):
                called = f"{imported[func.value.id]}.{func.attr}"
        if called and called != name:
            found.append((sub.lineno, sub.col_offset, called))
    llm_internal = module["llm"].get("internal") or {}
    zh_internal = module["zh"].get("internal") or {}
    result = []
    for _, _, called in sorted(found):
        if called in {c["name"] for c in result}:
            continue
        stem, _, attr = called.partition(".")
        fn = documented.get(called) or (next((f for f in others[stem]["functions"] if f["name"] == attr), None)
                                        if stem in others else None)
        if fn is not None:
            result.append({"name": called, "kind": "api", "description": fn["llm"].get("description", ""),
                           "description_zh": first_line(fn["zh"].get("description"))})
        else:
            short = called.split(".")[-1]
            result.append({"name": called, "kind": "internal",
                           "description": llm_internal.get(called) or llm_internal.get(short, ""),
                           "description_zh": zh_internal.get(called) or zh_internal.get(short, "")})
    return result


def get_source(names, module: str = None, include_code: bool = True, path=None) -> dict:
    """
    names 可以是一個名稱或 list。每個 API 回傳：在哪個檔案第幾行到第幾行、呼叫了哪些函式，
    include_code 時再加上 original (原本的程式碼，給人看)
    """
    modules, warnings = load_modules(path)
    all_modules = modules                               # 找「呼叫了別的 .py 的哪些 API」要用全部的說明
    names = [names] if isinstance(names, str) else [str(n) for n in names or []]
    if module:
        found = find_module(modules, module)
        modules = [found] if found else []
    sources, missing = [], []
    for name in names:
        owners = [m for m in modules if any(f["name"] == name for f in m["functions"])]
        if not owners:
            missing.append({"name": name, "reason": "說明裡沒有這個 API"})
        for m in owners:
            file = source_path(m)
            try:
                tree, lines = _parse(file)
            except FileNotFoundError:
                missing.append({"name": name, "reason": f"找不到 {file.name} (要放在 {SRC_DIR}，或在說明裡寫 path)"})
                continue
            except (SyntaxError, OSError, UnicodeDecodeError) as e:
                missing.append({"name": name, "reason": f"{file.name} 讀不了：{e}"})
                continue
            node = _find_def(tree, name)
            if node is None:
                missing.append({"name": name, "reason": f"{file.name} 裡找不到這個函式 (說明和程式碼不一致？)"})
                continue
            start = min([node.lineno, *(d.lineno for d in getattr(node, "decorator_list", []))])
            item = {"module": m["module"], "name": name, "file": file.name, "lines": [start, node.end_lineno],
                    "calls": _calls(node, name, m, tree, all_modules)}
            if include_code:
                item["original"] = "\n".join(lines[start - 1:node.end_lineno])
            sources.append(item)
    reasons = "；".join(f"{x['name']}：{x['reason']}" for x in missing)
    return {"status": "ok" if sources else "error", "sources": sources, "missing": missing,
            "warnings": warnings, "message": reasons}


# ===== 4. 五個工具 =====
def signature(fn: dict) -> str:
    schema = fn.get("inputSchema") or {}
    required = set(schema.get("required") or [])
    return f"{fn['name']}({', '.join(p if p in required else p + '=…' for p in schema.get('properties') or {})})"


def first_line(text) -> str:
    """中文說明的第一行 (摘要)；詳細說明寫在第二行以後，列清單時只顯示第一行"""
    return str(text or "").strip().split("\n", 1)[0]


def brief(module: dict, fn: dict) -> dict:
    """一個 API 的一句話：description (英文，給 LLM)、description_zh (中文摘要，給人看)"""
    return {"module": module["module"], "name": fn["name"], "category": fn.get("category"),
            "description": fn["llm"].get("description", ""), "description_zh": first_line(fn["zh"].get("description"))}


def list_modules(path=None, docs_dir=None) -> dict:
    """doc_chars：整份 api.json 有幾個字 (client 用來比較「分三次問」省了多少)"""
    modules, warnings = load_modules(path, docs_dir)
    return {"status": "ok", "warnings": warnings,
            "doc_chars": len(json.dumps(modules, ensure_ascii=False)), "modules": [
        {"module": m["module"], "file": m["_file"], "description": m["llm"].get("description", ""),
         "description_zh": first_line(m["zh"].get("description")), "count": len(m["functions"]),
         "categories": sorted({f.get("category") for f in m["functions"] if f.get("category")})}
        for m in modules]}


def list_apis(module: str = None, category: str = None, llm_only: bool = False, path=None) -> dict:
    modules, warnings = load_modules(path)
    if module:
        found = find_module(modules, module)
        if found is None:
            return {"status": "error", "apis": [], "warnings": warnings, "message": f"找不到檔案：{module}"}
        modules = [found]
    apis = [brief(m, f) for m in modules for f in m["functions"]
            if (not category or f.get("category") == category) and (not llm_only or f.get("expose_to_llm"))]
    return {"status": "ok", "apis": apis, "warnings": warnings, "message": ""}


def get_api(names, module: str = None, path=None) -> dict:
    """names 可以是一個名稱或名稱的 list；同名的 API 出現在不同檔案時全部回傳"""
    modules, warnings = load_modules(path)
    if isinstance(names, str):
        names = [names]
    names = [str(n) for n in names or []]
    if module:
        found = find_module(modules, module)
        modules = [found] if found else []
    apis = [{**f, "module": m["module"], "signature": signature(f)}
            for m in modules for f in m["functions"] if f["name"] in names]
    missing = [n for n in names if n not in {a["name"] for a in apis}]
    status = "ok" if apis else "error"
    return {"status": status, "apis": apis, "missing": missing, "warnings": warnings,
            "message": f"找不到 API：{'、'.join(missing)}" if missing else ""}


def search_api(query: str, module: str = None, limit: int = 5, path=None) -> dict:
    modules, warnings = load_modules(path)
    query_terms = terms(query, expand=True)
    if not query_terms:
        return {"status": "needs_clarification", "matches": [], "total_found": 0, "warnings": warnings,
                "message": "請用幾個關鍵字描述要找的功能，例如「換組長」"}
    if module:
        found = find_module(modules, module)
        modules = [found] if found else []
    scored = []
    for m in modules:
        for f in m["functions"]:
            score, matched = score_api(f, query, query_terms)
            if score > 0:
                scored.append((score, m, f, matched))
    scored.sort(key=lambda x: (-x[0], x[2]["name"]))
    limit = max(1, min(int(limit or 5), 20))
    matches = [{**brief(m, f), "signature": signature(f), "score": s, "matched_terms": mt}
               for s, m, f, mt in scored[:limit]]
    return {"status": "ok", "matches": matches, "total_found": len(scored), "warnings": warnings,
            "message": "" if matches else "找不到相關的 API"}


# ===== 5. 給人看的文字 =====
def display_modules(r):
    return "\n".join(f"{m['module']}：{m['description_zh']} ({m['count']} 個 API)" for m in r["modules"]) \
        or "api.json 裡還沒有任何檔案"


def display_apis(r):
    return r.get("message") or "\n".join(f"{a['module']} › {a['name']}：{a['description_zh']}" for a in r["apis"])


def numbered_code(original: str, start: int, indent: str = "  ") -> list:
    """程式碼每一行前面加行號：385 │ def change_leader(...)"""
    width = len(str(start + original.count("\n")))
    return [f"{indent}{n:>{width}} │ {line}" for n, line in enumerate(original.splitlines(), start)]


def display_lesson(api: dict, source: dict = None) -> str:
    """
    用教學的方式講一個 API (中文，給人看)：做什麼、吃什麼、回傳什麼、裡面怎麼做、
    什麼時候出錯、要注意、裡面用到哪些函式
    """
    zh = api.get("zh") or {}
    where = f" ({source['file']} 第 {source['lines'][0]}–{source['lines'][1]} 行)" if source else ""
    lines = [f"━━ {api['module']} › {api.get('signature') or signature(api)}{where}", "做什麼："]
    lines += ["  " + x for x in str(zh.get("description", "")).splitlines()]
    lines += ["", "吃什麼 (參數)："]
    params = zh.get("params") or {}
    width = max((len(k) for k in params), default=0)
    lines += [f"  {k:<{width}}  {v}" for k, v in params.items()] or ["  不用參數"]
    lines += ["回傳什麼："] + ["  " + x for x in str(zh.get("returns") or "沒有回傳值").splitlines()]
    if zh.get("steps"):
        lines += ["", "裡面怎麼做："] + [f"  {i}. {x}" for i, x in enumerate(zh["steps"], 1)]
    if zh.get("errors"):
        lines += ["", "什麼時候會出錯："] + [f"  {e.get('status')}：{e.get('when', '')}" for e in zh["errors"]]
    if zh.get("notes"):
        lines += ["", "要注意："] + [f"  {x}" for x in zh["notes"]]
    if source and source.get("calls"):
        lines += ["", "裡面用到："]
        lines += [f"  {c['name']} ({'API' if c['kind'] == 'api' else '內部'})：{c.get('description_zh') or '(沒有說明)'}"
                  for c in source["calls"]]
    return "\n".join(lines)


def display_detail(r):
    """get_api 的結果：每個 API 用教學的方式講 (要看程式碼用 get_source)"""
    blocks = [display_lesson(f) for f in r["apis"]]
    if r.get("missing"):
        blocks.append(r["message"])
    return "\n\n".join(blocks)


def display_source(r):
    """get_source 的結果：在哪個檔案第幾行、用到哪些函式、程式碼"""
    blocks = []
    for s in r["sources"]:
        lines = [f"━━ {s['module']} › {s['name']} ({s['file']} 第 {s['lines'][0]}–{s['lines'][1]} 行)"]
        if s.get("calls"):
            lines.append("裡面用到：" + "、".join(c["name"] for c in s["calls"]))
        if s.get("original"):
            lines += numbered_code(s["original"], s["lines"][0])
        blocks.append("\n".join(lines))
    if r.get("missing"):
        blocks.append("拿不到程式碼：" + r["message"])
    return "\n\n".join(blocks)


def display_search(query, r):
    if not r["matches"]:
        return r["message"]
    return "\n".join([f"「{query}」找到 {r['total_found']} 個相關的 API："] +
                     [f"{i}. {m['module']} › {m['signature']}  (相關度 {m['score']})\n   {m['description_zh']}"
                      for i, m in enumerate(r["matches"], 1)])


# ===== 6. MCP =====
TOOLS = [
    {"name": "list_modules",
     "description": "List the project's source files with a one-line description each.",
     "inputSchema": {"type": "object", "properties": {}, "required": []}},
    {"name": "list_apis",
     "description": "List the API functions of one source file with a one-line description each.",
     "inputSchema": {"type": "object", "properties": {
         "module": {"type": "string", "description": "Source file, e.g. database.py"},
         "category": {"type": "string", "description": "Only this category, e.g. group"},
         "llm_only": {"type": "boolean", "description": "Only APIs suggested for LLM use"}},
         "required": []}},
    {"name": "get_api",
     "description": "Full documentation of one or more API functions: parameters, return value, errors, steps.",
     "inputSchema": {"type": "object", "properties": {
         "names": {"type": "array", "items": {"type": "string"}, "description": "API names, e.g. [\"add_member\"]"},
         "module": {"type": "string", "description": "Only this source file"}},
         "required": ["names"]}},
    {"name": "get_source",
     "description": "Read one or more API functions from the .py file: line numbers, the functions it calls, "
                    "and the original code.",
     "inputSchema": {"type": "object", "properties": {
         "names": {"type": "array", "items": {"type": "string"}, "description": "API names, e.g. [\"change_leader\"]"},
         "module": {"type": "string", "description": "Only this source file"},
         "include_code": {"type": "boolean", "description": "Include the original code (default true); false gives only lines and calls"}},
         "required": ["names"]}},
    {"name": "search_api",
     "description": "Keyword search over all API documentation, ranked by relevance.",
     "inputSchema": {"type": "object", "properties": {
         "query": {"type": "string", "description": "What you want to do, e.g. 換組長"},
         "module": {"type": "string", "description": "Only this source file"},
         "limit": {"type": "integer", "description": "Max results (1-20, default 5)"}},
         "required": ["query"]}},
]


def envelope(tool, data, display, status="ok", input_summary="", warnings=None, arguments=None) -> dict:
    """跟組員 common.make_envelope 一樣的格式"""
    return {"agent": AGENT, "tool": tool, "schema_version": SCHEMA_VERSION,
            "run_id": f"{datetime.now():%Y%m%dT%H%M%S}-{uuid.uuid4().hex[:6]}",
            "status": status, "input_summary": input_summary, "display": display,
            "data": data or {}, "warnings": list(warnings or []), "meta": {"arguments": arguments or {}}}


def call_tool(name: str, args: dict) -> dict:
    if name == "list_modules":
        r = list_modules()
        return envelope(name, {"modules": r["modules"], "doc_chars": r["doc_chars"]}, display_modules(r), "ok",
                        f"{len(r['modules'])} 個檔案", r["warnings"], args)
    if name == "list_apis":
        r = list_apis(args.get("module"), args.get("category"), bool(args.get("llm_only")))
        return envelope(name, {"apis": r["apis"]}, display_apis(r), r["status"],
                        f"{args.get('module') or '全部'}：{len(r['apis'])} 個 API", r["warnings"], args)
    if name == "get_api":
        r = get_api(args.get("names") or args.get("name") or [], args.get("module"))
        return envelope(name, {"apis": r["apis"], "missing": r["missing"]}, display_detail(r), r["status"],
                        "、".join(a["name"] for a in r["apis"]), r["warnings"] + ([r["message"]] if r["message"] else []),
                        args)
    if name == "get_source":
        r = get_source(args.get("names") or args.get("name") or [], args.get("module"), args.get("include_code", True) is not False)
        return envelope(name, {"sources": r["sources"], "missing": r["missing"]}, display_source(r), r["status"],
                        "、".join(s["name"] for s in r["sources"]), r["warnings"] + ([r["message"]] if r["message"] else []),
                        args)
    if name == "search_api":
        query = str(args.get("query", ""))
        r = search_api(query, args.get("module"), args.get("limit", 5))
        return envelope(name, {"matches": r["matches"], "total_found": r["total_found"]},
                        display_search(query, r) if r["status"] == "ok" else r["message"], r["status"],
                        f"查詢：{query}", r["warnings"], args)
    raise KeyError(name)


def handle_request(req: dict):
    if not isinstance(req, dict):
        return {"jsonrpc": "2.0", "id": None, "error": {"code": -32600, "message": "Invalid Request"}}
    if "id" not in req:                                  # 通知不用回
        return None
    req_id, method, params = req["id"], req.get("method"), req.get("params") or {}
    if method == "initialize":
        result = {"protocolVersion": params.get("protocolVersion", "2025-06-18"),
                  "capabilities": {"tools": {}}, "serverInfo": {"name": "api-qa", "version": "0.3.0"}}
    elif method == "tools/list":
        result = {"tools": TOOLS}
    elif method == "ping":
        result = {}
    elif method == "tools/call" and params.get("name") in {t["name"] for t in TOOLS}:
        args = params.get("arguments") if isinstance(params.get("arguments"), dict) else {}
        try:
            env = call_tool(params["name"], args)
        except (ValueError, TypeError) as e:
            env = envelope(params["name"], {}, f"參數有誤：{e}", "error", warnings=[str(e)], arguments=args)
        result = {"content": [{"type": "text", "text": json.dumps(env, ensure_ascii=False)}],
                  "isError": env["status"] == "error"}
    else:
        message = f"Unknown method or tool: {method} {params.get('name') or ''}".strip()
        return {"jsonrpc": "2.0", "id": req_id, "error": {"code": -32601, "message": message}}
    return {"jsonrpc": "2.0", "id": req_id, "result": result}


def main():
    for stream in (sys.stdin, sys.stdout):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")
    if sys.argv[1:] == ["--check"]:
        problems = check_file()
        files = "、".join(f.name for f in _source_files())
        print("\n".join(problems) if problems else f"格式沒問題 (讀了：{files})")
        raise SystemExit(1 if problems else 0)
    if len(sys.argv) > 1:                                # 終端機直接查：列出相關的，最相關的那個印出中文詳細說明
        query = " ".join(sys.argv[1:])
        r = search_api(query)
        print(display_search(query, r))
        if r["matches"]:
            top = r["matches"][0]
            api = get_api([top["name"]], top["module"])["apis"][0]
            sources = get_source([top["name"]], top["module"], include_code=False)
            print(f"\n最相關的是 {top['name']}：\n")
            print(display_lesson(api, (sources["sources"] or [None])[0]))
        return
    for line in sys.stdin:
        if not line.strip():
            continue
        try:
            resp = handle_request(json.loads(line))
        except json.JSONDecodeError:
            resp = {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "Parse error"}}
        if resp is not None:
            print(json.dumps(resp, ensure_ascii=False), flush=True)


if __name__ == "__main__":
    main()
