"""
api_qa_client.py  問專案「這是怎麼做到的」的 MCP client

每個 API 的說明分兩份：
  給 LLM 的：英文、簡短 (api.json 的 llm 和 inputSchema)，選 API、寫總結都只用這份，所以快
  給人看的：中文、詳細 (api.json 的 zh)，只印在畫面上，不送給 LLM，所以寫多長都不影響速度

一個問題分四步：
  第 1 步 (問 LLM 一次)：給「每個 .py 的檔名和它負責的事」(英文)
                         → LLM 把問題改寫成英文，選出要用哪些 .py、每個 .py 這次要做什麼 (英文)
  第 2 步 (每個 .py 問一次)：給「這個 .py 這次要做的事」和「它的每個 API 的一句話說明」(英文)
                         → 是哪些 API 負責，以及總共選了幾個
  第 3 步 (不用 LLM)：拿選中的 API 的說明 (get_api) 和它們之間誰呼叫誰 (get_source 的 calls)
  第 4 步 (最終回覆)：請 LLM 總結這些 API 之間的關係：先後順序、誰的回傳值傳給誰的哪個參數、誰呼叫誰
     選的 API 不多、說明不會太長 → 全部 (英文簡短版) 一次交給 LLM
     太多 (例如問「這個 app 是怎麼做到的」) → 每個 .py 分開交給 LLM 統整
         (太長再切段，每段不超過 MAX_CONTEXT_CHARS 字)，最後只把各檔的統整交給 LLM 寫最終回覆
     只有最終回覆用繁體中文 (ANSWER_LANGUAGE)；前面每一步送給 LLM、LLM 回傳的都是英文
LLM 選的名稱都會檢查是不是真的存在；選錯或格式不對，就改用 server 的關鍵字搜尋 (備案)。

畫面上印出來的順序：
  每個 .py 這次要做什麼 → 選到的每個 API，後面接它的中文詳細說明 (全部都印) → 最後是 LLM 的關係總結

執行：
  python api_qa_client.py                     一直問，輸入 exit 離開
  python api_qa_client.py 怎麼加人到小組      只問一題
需要 .env 的 CLOUDFLARE_ACCOUNT_ID、CLOUDFLARE_API_TOKEN。
自我測試：python test_api_qa.py (用假的 LLM，不用金鑰)
"""
import asyncio
import json
import os
import re
import sys
import time
from pathlib import Path

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

BASE_DIR = Path(__file__).parent
SERVER = BASE_DIR / "api_qa_server.py"
MODEL_NAME = "@cf/meta/llama-3.3-70b-instruct-fp8-fast"

MAX_MODULES = 5              # 第 1 步最多選幾個 .py
MAX_APIS_PER_MODULE = 15     # 第 2 步每個 .py 最多選幾個 API
MAX_FULL_APIS = 40           # 總共不超過這麼多個 API，才把說明一次給 LLM
MAX_CONTEXT_CHARS = 8000     # 一次送給 LLM 的說明最多幾個字 (超過就切開)；每個 API 一行英文，平均約 110 字
ANSWER_MAX_TOKENS = 1500     # 最終回覆最多幾個 token (Cloudflare 預設只有 256，會被切掉)
MIN_FALLBACK_SCORE = 5       # 第 1 步備案 (關鍵字搜尋) 至少要這麼相關才算，避免只對到一個詞就硬答
ANSWER_LANGUAGE = "Traditional Chinese (Taiwan)"   # 只有最終回覆用中文；其他送給 LLM、LLM 回傳的都是英文

PICK_TEMPERATURE = 0                                     # 第 1、2 步是「選」：不要隨機，同一個問題每次選一樣的
ROUTE_MODULES = (
    "You help answer questions about a student software project. "
    "Below is every source file and what it is responsible for. "
    "First rewrite the question in English. Then decide which files are needed and what each chosen file "
    "has to do for the question. "
    'Reply with JSON only, like {"question_en": "How is a user added to a group?", '
    '"modules": [{"module": "database.py", "task": "add the user to the group member list"}]}. '
    f"Write everything in English. Pick 1 to {MAX_MODULES} files from the list "
    "(for questions about the whole app, pick every file that matters). "
    'If none fits, reply {"question_en": "...", "modules": []}.'
)
ROUTE_APIS = (
    "Below is one source file, the task it has to do, and every API function in it with a one-line description. "
    "Pick the functions responsible for that task and count how many you picked. "
    'Reply with JSON only, like {"apis": ["add_member", "change_leader"], "count": 2}. '
    f"Pick only what is needed, most relevant first; for broad questions you may pick up to {MAX_APIS_PER_MODULE}. "
    'If none fits, reply {"apis": [], "count": 0}.'
)
FINAL_FULL = (
    "You explain how the chosen API functions of a student software project work together. "
    "The user already sees a detailed description of every function, so do NOT explain each function again. "
    f"Answer in {ANSWER_LANGUAGE}, using ONLY the documentation provided, as a short summary of:\n"
    "1. The order the functions are used for this question (a numbered flow).\n"
    "2. How data is passed between them: which function's return value (or which field of it) becomes which "
    "parameter of another function, e.g. `create_group` returns the group id -> `add_member(group_id, user_id)`.\n"
    "3. Which function calls which (from \"Calls\"), and what data they share.\n"
    "Name functions in backticks. If a relationship is not shown in the documentation, say so instead of guessing."
)
FILE_SUMMARY = (
    "Below is brief documentation of some API functions in one source file, and the task this file does "
    "for a question. Summarize in English how these functions relate to each other: the order they are used, "
    "which return value is passed to which parameter, which function calls which (from \"Calls\"), "
    "and what data they share. Do not describe each function on its own. "
    "Name functions in backticks. Use ONLY the documentation. At most 8 bullet points."
)
FINAL_FROM_SUMMARIES = (
    "You explain how the source files of a student software project work together. "
    "Below are summaries, written per file, of how the chosen API functions relate. "
    "The user already sees a detailed description of every function, so do NOT explain each function again. "
    f"Write the final answer in {ANSWER_LANGUAGE}, using ONLY these summaries, as a short summary of:\n"
    "1. The overall flow across files, in order.\n"
    "2. How data is passed between files: which function's return value goes to which function in another file.\n"
    "3. Inside each file, the key relationships between its functions.\n"
    "Name functions in backticks. If something is not covered, say so instead of guessing."
)


def llm_doc(d: dict) -> str:
    """
    送給 LLM 的一個 API：只有一行英文
      - add_member(group_id, user_id): Add a student to a group. Returns object (group + members). Calls get_group.
    名稱和參數 (signature)、一句話說明、回傳什麼、會呼叫哪些 API；
    回傳和 Calls 是給 LLM 總結「誰的回傳值傳給誰、誰呼叫誰」用的
    """
    llm = d.get("llm") or {}
    line = f"- {d['signature']}: {llm.get('description', '').strip()}"
    if llm.get("returns"):
        line += f" Returns {llm['returns']}."
    calls = [c["name"] for c in (d.get("source") or {}).get("calls") or [] if c.get("kind") == "api"]
    if calls:
        line += f" Calls {', '.join(calls)}."
    return line


def llm_docs_text(details: list) -> str:
    """好幾個 API 排成送給 LLM 的文字：每個 .py 一行標題，底下每個 API 一行 (llm_doc)"""
    lines, current = [], None
    for d in details:
        if d["module"] != current:
            current = d["module"]
            lines.append(f"{current}:")
        lines.append(llm_doc(d))
    return "\n".join(lines)


# ===== 1. 金鑰和 LLM =====
def make_llm():
    """
    讀 .env 的 Cloudflare 金鑰 (這個資料夾或上層)，建立 LLM client。
    專案裡有 common.py 就用它的 load_project_env (跟其他 client 讀金鑰的方式一樣)，沒有才用 python-dotenv
    """
    try:
        from common import load_project_env
        load_project_env(BASE_DIR)
    except ImportError:
        try:
            from dotenv import load_dotenv
            for folder in [BASE_DIR, *BASE_DIR.parents]:
                if (folder / ".env").exists():
                    load_dotenv(folder / ".env")
                    break
        except ImportError:
            pass
    account, token = os.getenv("CLOUDFLARE_ACCOUNT_ID"), os.getenv("CLOUDFLARE_API_TOKEN")
    if not account or not token:
        raise SystemExit("找不到 CLOUDFLARE_ACCOUNT_ID 或 CLOUDFLARE_API_TOKEN，請檢查 .env")
    from openai import OpenAI
    return OpenAI(base_url=f"https://api.cloudflare.com/client/v4/accounts/{account}/ai/v1", api_key=token)


# ===== 2. 從 LLM 的回答挑出名稱 (一定要是清單裡有的) =====
def _norm(name) -> str:
    return str(name).strip().lower().removesuffix(".py")


def _json_obj(reply: str):
    """把回答裡的 {...} 當 JSON 讀；讀不了回傳 {}"""
    text = reply or ""
    start, end = text.find("{"), text.rfind("}")
    if start == -1 or end <= start:
        return {}
    try:
        obj = json.loads(text[start:end + 1])
        return obj if isinstance(obj, dict) else {}
    except json.JSONDecodeError:
        return {}


def _scan_text(reply: str, valid: list) -> list:
    """在文字裡找清單上的名稱，依出現位置排序 (名稱是別的名稱的一部分時不算)"""
    hits = []
    for v in valid:
        m = re.search(rf"(?<![A-Za-z0-9_]){re.escape(_norm(v))}(?:\.py)?(?![A-Za-z0-9_])", (reply or "").lower())
        if m:
            hits.append((m.start(), v))
    return [v for _, v in sorted(hits)]


def pick_names(reply: str, valid: list, key: str, limit: int) -> list:
    """回答是 {"apis": [...]} 就照它；不是 JSON 就在文字裡找；不在清單裡的 (LLM 編的) 丟掉"""
    by_norm = {_norm(v): v for v in valid}
    value = _json_obj(reply).get(key)
    picked = [by_norm[_norm(v)] for v in value if _norm(v) in by_norm] if isinstance(value, list) else []
    return list(dict.fromkeys(picked or _scan_text(reply, valid)))[:limit]


def pick_modules(reply: str, valid: list, question: str, limit: int = MAX_MODULES) -> list:
    """第 1 步的回答 → [(檔名, 這次要做什麼), ...]；只給檔名或不是 JSON 時，要做的事先用原本的問題"""
    by_norm = {_norm(v): v for v in valid}
    value = _json_obj(reply).get("modules")
    plan = []
    if isinstance(value, list):
        for item in value:
            name = item.get("module") if isinstance(item, dict) else item
            if _norm(name) in by_norm:
                task = item.get("task") if isinstance(item, dict) else None
                plan.append((by_norm[_norm(name)], str(task).strip() if task else question))
    if not plan:
        plan = [(m, question) for m in _scan_text(reply, valid)]
    seen, result = set(), []
    for module, task in plan:
        if module not in seen:
            seen.add(module)
            result.append((module, task))
    return result[:limit]


def chunk_docs(docs: list, max_chars: int) -> list:
    """把說明 (每個 API 一行) 切成好幾段，每段接起來都不超過 max_chars 字 (一行本身就超過的話，自己一段)"""
    chunks, current = [], []
    for d in docs:
        if current and len("\n".join(current + [d])) > max_chars:
            chunks.append(current)
            current = []
        current.append(d)
    if current:
        chunks.append(current)
    return chunks


# ===== 3. 問答流程 =====
class ApiQA:
    def __init__(self, session: ClientSession, llm, model: str = MODEL_NAME, show=print,
                 max_full_apis: int = MAX_FULL_APIS, max_context_chars: int = MAX_CONTEXT_CHARS):
        self.session, self.llm, self.model, self.show = session, llm, model, show
        self.max_full_apis, self.max_context_chars = max_full_apis, max_context_chars

    async def tool(self, name: str, args: dict = None) -> dict:
        """呼叫 server 的工具，回傳信封 (dict)"""
        result = await self.session.call_tool(name, arguments=args or {})
        return json.loads(result.content[0].text)

    async def chat(self, system: str, user: str, max_tokens: int, **extra) -> str:
        """extra：多給 LLM 的參數，例如 temperature=0 (選檔案、選 API 這種「選擇」每次選得一樣)"""
        def call():
            r = self.llm.chat.completions.create(
                model=self.model, max_tokens=max_tokens, **extra,
                messages=[{"role": "system", "content": system}, {"role": "user", "content": user}])
            return r.choices[0].message.content or ""
        return await asyncio.to_thread(call)                 # LLM 是同步的，丟到另一個執行緒才不會卡住

    def step(self, steps, title, started, sent, detail):
        seconds = time.perf_counter() - started
        steps.append({"step": title, "seconds": round(seconds, 2), "chars_sent": sent, "detail": detail})
        self.show(f"  [{len(steps)}] {title}：{detail}  ({seconds:.1f} 秒，送出 {sent} 字)")

    async def ask(self, question: str) -> dict:
        steps, notes = [], []

        # --- 第 1 步：哪些 .py、每個這次要做什麼 ---
        t = time.perf_counter()
        env = await self.tool("list_modules")
        modules, doc_chars = env["data"]["modules"], env["data"].get("doc_chars", 0)
        listing = "\n".join(f"- {m['module']}: {m['description']}" for m in modules)      # 英文
        user = f"Question: {question}\n\nSource files and what each is responsible for:\n{listing}"
        reply = await self.chat(ROUTE_MODULES, user, 400, temperature=PICK_TEMPERATURE)
        question_en = str(_json_obj(reply).get("question_en") or "").strip() or question   # 之後都用英文的問題
        chosen = pick_modules(reply, [m["module"] for m in modules], question_en)
        if not chosen:                                      # 備案：關鍵字搜尋，看結果在哪些檔案
            matches = (await self.tool("search_api", {"query": question, "limit": 5}))["data"]["matches"]
            matches = [x for x in matches if x["score"] >= MIN_FALLBACK_SCORE]      # 太弱的不算
            chosen = [(m, question_en) for m in dict.fromkeys(x["module"] for x in matches)][:MAX_MODULES]
            notes.append("選檔案：LLM 沒選到，改用關鍵字搜尋")
        self.step(steps, "選檔案", t, len(ROUTE_MODULES) + len(user),
                  "；".join(f"{m} → {task}" for m, task in chosen) or "(沒有相關的檔案)")
        if not chosen:
            return self._result(question, question_en, [], steps, notes, doc_chars, "none",
                                "專案的 API 說明裡找不到跟這個問題有關的內容。")

        # --- 第 2 步：每個 .py 各問一次，是哪些 API 負責、選了幾個 ---
        plan = []
        for module, task in chosen:
            t = time.perf_counter()
            apis = (await self.tool("list_apis", {"module": module}))["data"]["apis"]
            listing = "\n".join(f"- {a['name']} ({a['category']}): {a['description']}" for a in apis)   # 英文
            user = f"Question: {question_en}\nFile: {module}\nTask for this file: {task}\n\nAPIs in {module}:\n{listing}"
            reply = await self.chat(ROUTE_APIS, user, 400, temperature=PICK_TEMPERATURE)
            names = pick_names(reply, [a["name"] for a in apis], "apis", MAX_APIS_PER_MODULE)
            claimed = _json_obj(reply).get("count")
            if isinstance(claimed, int) and claimed != len(names):
                notes.append(f"{module}：LLM 說選了 {claimed} 個，檢查後實際有效的是 {len(names)} 個")
            if not names:                                   # 備案：在這個檔案裡，用「要做的事」和問題當關鍵字找
                for query in dict.fromkeys([question, task, question_en]):
                    matches = (await self.tool("search_api", {"query": query, "module": module, "limit": 3}))["data"]["matches"]
                    names += [m["name"] for m in matches]
                names = list(dict.fromkeys(names))[:5]
                notes.append(f"{module} 選 API：LLM 沒選到，改用關鍵字搜尋")
            self.step(steps, f"{module} 選 API", t, len(ROUTE_APIS) + len(user), f"{len(names)} 個：{'、'.join(names) or '(沒有)'}")
            plan.append({"module": module, "task": task, "apis": names})

        # --- 第 3 步：拿說明 (不用 LLM)，和這些 API 之間誰呼叫誰 ---
        t = time.perf_counter()
        for item in plan:
            if not item["apis"]:
                item["details"] = []
                continue
            args = {"names": item["apis"], "module": item["module"]}
            item["details"] = (await self.tool("get_api", args))["data"]["apis"]
            src = (await self.tool("get_source", {**args, "include_code": False}))["data"]   # 只要行號和 calls
            by_name = {x["name"]: x for x in src["sources"]}
            for d in item["details"]:
                d["source"] = by_name.get(d["name"])        # .py 不在資料夾就是 None，只是少了 calls 和行號
        total = sum(len(i["details"]) for i in plan)
        self.step(steps, "拿說明", t, 0, f"總共 {total} 個 API")
        if total == 0:
            return self._result(question, question_en, plan, steps, notes, doc_chars, "none",
                                "找到相關的檔案，但沒有找到負責這件事的 API。")

        # --- 第 4 步：最終回覆 (總結這些 API 之間的關係) ---
        full = llm_docs_text([d for i in plan for d in i["details"]])               # 每個 API 一行英文
        if total <= self.max_full_apis and len(full) <= self.max_context_chars:
            mode = "full"                                   # 不多：全部說明一次給 LLM
            t = time.perf_counter()
            user = f"Question: {question_en}\n\nAPI documentation:\n{full}"
            answer = (await self.chat(FINAL_FULL, user, ANSWER_MAX_TOKENS)).strip()
            self.step(steps, "最終回覆", t, len(FINAL_FULL) + len(user), f"{total} 個 API 的簡短說明一次給 LLM，總結它們的關係")
        else:
            mode = "by_file"                                # 太多：每個 .py 分開統整，再寫最終回覆
            for item in plan:
                item_docs = [llm_doc(d) for d in item["details"]]
                parts = []
                for n, chunk in enumerate(chunk_docs(item_docs, self.max_context_chars), 1):
                    t = time.perf_counter()
                    user = (f"Question: {question_en}\nFile: {item['module']}\nTask for this file: {item['task']}\n\n"
                            f"API documentation:\n" + "\n".join(chunk))
                    parts.append((await self.chat(FILE_SUMMARY, user, 600)).strip())
                    self.step(steps, f"{item['module']} 統整 (第 {n} 段)", t, len(FILE_SUMMARY) + len(user), f"{len(chunk)} 個 API")
                item["summary"] = "\n".join(parts)
            t = time.perf_counter()
            summaries = "\n\n".join(f"## {i['module']} (task: {i['task']}; functions: {', '.join(i['apis'])})\n{i['summary']}"
                                    for i in plan if i.get("summary"))
            user = f"Question: {question_en}\n\nPer-file summaries:\n{summaries}"
            answer = (await self.chat(FINAL_FROM_SUMMARIES, user, ANSWER_MAX_TOKENS)).strip()
            self.step(steps, "最終回覆", t, len(FINAL_FROM_SUMMARIES) + len(user),
                      f"{total} 個 API 太多，用 {len(plan)} 個檔案的統整回答")
        return self._result(question, question_en, plan, steps, notes, doc_chars, mode, answer)

    @staticmethod
    def _result(question, question_en, plan, steps, notes, doc_chars, mode, answer) -> dict:
        sent = [s["chars_sent"] for s in steps if s["chars_sent"]]
        return {"question": question, "question_en": question_en, "plan": plan, "answer": answer, "mode": mode, "steps": steps, "notes": notes,
                "total_apis": sum(len(i.get("details") or []) for i in plan),
                "llm_calls": len(sent), "chars_sent": sum(sent), "max_single_call": max(sent, default=0),
                "doc_chars": doc_chars, "seconds": round(sum(s["seconds"] for s in steps), 2)}


# ===== 4. 印出來 =====
CIRCLED = "①②③④⑤⑥⑦⑧⑨⑩"


def indent_text(text: str, prefix: str) -> list:
    """多行的文字每一行前面都加上縮排 (詳細說明可能有好幾段)"""
    return [prefix + line for line in str(text).splitlines()] or [prefix]


def format_api(n: int, d: dict) -> list:
    """
    給人看的一個 API (中文、詳細，只印在畫面上，不送給 LLM)：
    做什麼、吃什麼、回傳什麼、裡面怎麼做、什麼時候出錯、要注意、裡面用到哪些函式
    """
    zh, source = d.get("zh") or {}, d.get("source") or {}
    where = f"   ({source['file']} 第 {source['lines'][0]}–{source['lines'][1]} 行)" if source.get("lines") else ""
    lines = [f"  {CIRCLED[n] if n < len(CIRCLED) else str(n + 1) + '.'} {d.get('signature', d['name'])}{where}",
             "     做什麼："] + indent_text(zh.get("description", ""), "       ")
    params = zh.get("params") or {}
    width = max((len(k) for k in params), default=0)
    lines += ["     吃什麼："] + ([f"       {k:<{width}}  {v}" for k, v in params.items()] or ["       不用參數"])
    lines += ["     回傳什麼："] + indent_text(zh.get("returns") or "沒有回傳值", "       ")
    if zh.get("steps"):
        lines += ["     裡面怎麼做："] + [f"       {i}. {x}" for i, x in enumerate(zh["steps"], 1)]
    if zh.get("errors"):
        lines += ["     什麼時候出錯："] + [f"       {e.get('status')}：{e.get('when', '')}" for e in zh["errors"]]
    if zh.get("notes"):
        lines += ["     要注意："] + [f"       {x}" for x in zh["notes"]]
    if source.get("calls"):
        lines += ["     裡面用到："] + [f"       {c['name']} ({'API' if c['kind'] == 'api' else '內部'})：{c.get('description_zh') or '(沒有說明)'}"
                                    for c in source["calls"]]
    if "writes" in d:
        lines.append(f"     會寫檔：{'是' if d['writes'] else '否'}")
    if zh.get("expose_reason"):
        lines.append(f"     給不給 LLM 用：{'可以' if d.get('expose_to_llm') else '不行'}，{zh['expose_reason']}")
    return lines


def format_result(r: dict) -> str:
    """
    印出來的順序：每個 .py 這次要做什麼 → 選到的每個 API 和它的中文詳細說明 (全部都印)
    → 最後是 LLM 總結這些 API 之間的關係
    """
    lines = [f"\n問題：{r['question']}"]
    if r.get("question_en") and r["question_en"] != r["question"]:
        lines.append(f"LLM 理解成：{r['question_en']}")
    for item in r["plan"]:
        lines.append(f"\n【{item['module']}】這次要做 (LLM)：{item['task']}")
        if not item.get("details"):
            lines.append("  (沒有找到負責這件事的 API)")
        for n, d in enumerate(item.get("details") or []):
            lines += format_api(n, d) + [""]
    title = "這些 API 之間的關係 (LLM 總結)" if r["total_apis"] else "回覆"
    if r.get("mode") == "by_file":
        title += "：API 太多，先每個 .py 分開統整，再一起總結"
    lines.append(f"\n━━ {title} ━━\n{r['answer']}")
    for note in r["notes"]:
        lines.append(f"  備註：{note}")
    if r["doc_chars"]:
        lines.append(f"  問了 LLM {r['llm_calls']} 次，共送出 {r['chars_sent']} 字，單次最多 {r['max_single_call']} 字；"
                     f"全部說明 (api.json 加 api_docs/) 有 {r['doc_chars']} 字以上；花了 {r['seconds']} 秒")
    return "\n".join(lines)


async def main():
    for stream in (sys.stdin, sys.stdout):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")
    llm = make_llm()
    params = StdioServerParameters(command=sys.executable, args=[str(SERVER)])
    async with stdio_client(params) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()
            qa = ApiQA(session, llm)
            if len(sys.argv) > 1:                            # 只問一題
                print(format_result(await qa.ask(" ".join(sys.argv[1:]))))
                return
            print("問專案的 API (例如：怎麼加人到小組？這個 app 是怎麼做到的？)，輸入 exit 離開")
            while True:
                try:
                    question = input("\n問題：").strip()
                except (EOFError, KeyboardInterrupt):
                    break
                if question.lower() in ("exit", "quit"):
                    break
                if not question:
                    continue
                try:
                    print(format_result(await qa.ask(question)))
                except Exception as e:                       # LLM 連不上等等，印出來繼續問
                    print(f"\n[Error] {e}")


if __name__ == "__main__":
    asyncio.run(main())
