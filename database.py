"""
database.py  所有 JSON 資料的讀寫 API (資料層)

整個專案只有這個檔案會開 JSON 檔；網頁、帳號、MCP server 都呼叫這裡的函式。
以後要換成真的資料庫 (例如 SQLite)，只要改這個檔案。

資料檔 (放在 data/ 資料夾，可以用環境變數 DATA_DIR 改位置)：
  account.json          所有使用者          [{id, account, name, role, password_hash, created_at}]
  group.json            小組基本資料        [{id, name, goal, leader, faculty: [user_id], created_at}]
  group_assignment.json 小組 → 組員         {group_id: [user_id, ...]}   (組長也在裡面)
  assignment.json       所有的事情          [{id, group_id, title, ..., created_by, status}]
  user_assignment.json  使用者 → 事情       {user_id: [assignment_id, ...]}
  judgement.json        衝突、抱怨          [{id, group_id, ...}]
  notification.json     等對方上線再顯示的提醒 [{id, to, type, message, read, created_at}]
  usage_log.jsonl       使用紀錄 (一行一筆，只會往後加)

規則 (資料一定要保持的樣子)：
  - 每組一定有一位組長，而且只有一位；建立小組的人就是組長；組長一定也是組員
  - 組長不能直接離開，要先換組長；最後一個人離開時，整組的資料一起刪掉
  - 刪掉一件事，所有人的 user_assignment 裡的這個 ID 一起刪掉
「誰可以做這件事」(權限) 不在這裡判斷，交給 account.py。

快取 (Ch.10)：
  讀資料時先查快取，命中 (hit) 就直接用，沒命中 (miss) 才讀檔。
  每筆快取記下它用到的檔案的「最後修改時間」，任何程式 (網頁或 MCP server) 改了檔案，
  修改時間就會變，下次讀就會自動 miss 重新載入，不會拿到過期的資料。
  登入時呼叫 preload(user_id)，先把自己和小組的資料載進快取。
  快取最多 CACHE_MAX_ENTRIES 筆 (預設 200)，滿了就丟掉「最久沒被用到」的那筆 (LRU)。
  cache_stats() 可以看命中幾次、沒命中幾次、丟掉幾筆。

多個程式同時寫：
  網頁和 MCP server 是不同的程式，寫檔前都要先拿到同一把「檔案鎖」(data/.lock)，一次只讓一個寫；
  存檔時先寫暫存檔再換掉，寫到一半當掉也不會把原檔弄壞。

自我測試：python test_database.py
"""
import copy
import json
import os
import tempfile
import threading
import time
from collections import OrderedDict
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path

DATA_DIR = Path(os.getenv("DATA_DIR") or Path(__file__).with_name("data"))
CACHE_SECONDS = 600          # 快取最多用 10 分鐘，當作保險
CACHE_MAX_ENTRIES = int(os.getenv("CACHE_MAX_ENTRIES") or 200)   # 快取最多幾筆，超過就丟掉最久沒用的

# 每個檔案還不存在時的預設內容
EMPTY = {
    "account": list, "group": list, "assignment": list, "judgement": list, "notification": list,
    "announcement": list, "group_assignment": dict, "user_assignment": dict, "setting": dict,
}
ID_PREFIX = {"account": "u", "group": "g", "assignment": "a", "judgement": "j", "notification": "n",
             "announcement": "p"}
ROLES = ("student", "teacher", "admin")


class DataError(Exception):
    """違反資料規則 (找不到、重複、組長不能離開…)；status 是建議回給網頁的 HTTP 狀態碼"""

    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.status = status


def set_data_dir(path):
    """換資料夾 (測試用)，同時清空快取"""
    global DATA_DIR
    DATA_DIR = Path(path)
    clear_cache()


def _now() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M")


def _path(name: str) -> Path:
    return DATA_DIR / ("usage_log.jsonl" if name == "usage_log" else f"{name}.json")


# ===== 1. 檔案鎖：多個程式同時寫，一次只讓一個 =====
class _FileLock:
    """用「建立 .lock 檔」當作鎖：建得出來就是拿到鎖，別人建好了就等；Windows、Mac、Linux 都能用"""

    def __init__(self, path: Path, timeout: float = 10, stale: float = 30):
        self.path, self.timeout, self.stale = path, timeout, stale

    def acquire(self):
        deadline = time.time() + self.timeout
        self.path.parent.mkdir(parents=True, exist_ok=True)
        while True:
            try:
                fd = os.open(self.path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)   # 檔案已存在就會失敗
                os.write(fd, str(os.getpid()).encode())
                os.close(fd)
                return
            except FileExistsError:
                try:
                    if time.time() - self.path.stat().st_mtime > self.stale:    # 拿鎖的程式當掉了
                        self.path.unlink()
                        continue
                except FileNotFoundError:
                    continue
                if time.time() > deadline:
                    raise TimeoutError("資料正在被其他程式修改，請稍後再試")
                time.sleep(0.01)

    def release(self):
        try:
            self.path.unlink()
        except FileNotFoundError:
            pass


_thread_lock = threading.RLock()
_local = threading.local()


@contextmanager
def _writing():
    """寫入時包住：同一個程式的其他執行緒、其他程式都要等；同一個函式裡再呼叫寫入函式不會卡住"""
    with _thread_lock:
        depth = getattr(_local, "depth", 0)
        file_lock = None
        if depth == 0:
            file_lock = _FileLock(DATA_DIR / ".lock")
            file_lock.acquire()
        _local.depth = depth + 1
        try:
            yield
        finally:
            _local.depth = depth
            if file_lock:
                file_lock.release()


# ===== 2. 快取 =====
_cache = OrderedDict()            # key → (資料, 檔案修改時間, 存進來的時間, 用到哪些檔案)；越後面 = 越近用過
_cache_lock = threading.RLock()   # 網頁同時有好幾個請求，改快取時一次一個
_stats = {"file": {"hit": 0, "miss": 0}, "view": {"hit": 0, "miss": 0}}   # 讀檔 / 登入時載的資料，分開算
_evicted = {"count": 0}           # 因為滿了被丟掉幾筆


def _stamp(names) -> tuple:
    """這些檔案的修改時間和大小；任何一個變了，用到它們的快取就失效"""
    result = []
    for name in names:
        try:
            st = _path(name).stat()
            result.append((st.st_mtime_ns, st.st_size))
        except FileNotFoundError:
            result.append(None)
    return tuple(result)


def _cached(key, sources, loader):
    """先查快取：檔案沒被改過、也還沒過期 → 命中；不然就用 loader() 重新載入"""
    stats = _stats["file" if key[0] == "file" else "view"]
    stamp = _stamp(sources)
    with _cache_lock:
        entry = _cache.get(key)
        if entry and entry[1] == stamp and time.time() - entry[2] < CACHE_SECONDS:
            stats["hit"] += 1
            _cache.move_to_end(key)             # 剛用過，移到最後面 (最不會被丟掉)
            return copy.deepcopy(entry[0])      # 給複本：外面改了也不會弄髒快取
        stats["miss"] += 1
    value = loader()
    _put(key, (copy.deepcopy(value), stamp, time.time(), tuple(sources)))
    return value


def _put(key, entry):
    """放進快取；超過上限就從最前面 (最久沒用的) 開始丟"""
    with _cache_lock:
        _cache[key] = entry
        _cache.move_to_end(key)
        while len(_cache) > max(CACHE_MAX_ENTRIES, 1):
            _cache.popitem(last=False)          # last=False：丟最前面那筆
            _evicted["count"] += 1


def _invalidate(name: str):
    """自己寫了某個檔案：用到這個檔案的快取全部丟掉 (別的程式寫的，靠修改時間發現)"""
    with _cache_lock:
        for key, entry in list(_cache.items()):
            if name in entry[3]:
                _cache.pop(key, None)


def clear_cache():
    with _cache_lock:
        _cache.clear()
        for stats in _stats.values():
            stats.update(hit=0, miss=0)
        _evicted["count"] = 0


def cache_stats() -> dict:
    """命中幾次、沒命中幾次、命中率；file 是讀檔，view 是登入時載的自己和小組的資料"""
    result = {"entries": len(_cache), "max_entries": CACHE_MAX_ENTRIES, "evicted": _evicted["count"]}
    for kind, stats in _stats.items():
        total = stats["hit"] + stats["miss"]
        result[kind] = {**stats, "hit_rate": round(stats["hit"] / total, 2) if total else 0.0}
    return result


# ===== 3. 讀檔、存檔 =====
def _read_file(name: str):
    path = _path(name)
    if not path.exists():
        return EMPTY[name]()
    return json.loads(path.read_text(encoding="utf-8-sig"))


def _load(name: str):
    return _cached(("file", name), [name], lambda: _read_file(name))


def _save(name: str, data):
    """先寫暫存檔再換掉原檔：寫到一半當掉，原檔也不會壞"""
    path = _path(name)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
        os.replace(tmp, path)
    except BaseException:
        if os.path.exists(tmp):
            os.remove(tmp)
        raise
    _invalidate(name)


def _next_id(name: str, records: list) -> str:
    prefix = ID_PREFIX[name]
    numbers = [int(r["id"][len(prefix):]) for r in records
               if str(r.get("id", "")).startswith(prefix) and str(r["id"][len(prefix):]).isdigit()]
    return f"{prefix}{max(numbers, default=0) + 1:03d}"


def _find(records: list, record_id: str):
    return next((r for r in records if r.get("id") == record_id), None)


def _require(records: list, record_id: str, what: str) -> dict:
    record = _find(records, record_id)
    if record is None:
        raise DataError(f"找不到{what}：{record_id}", 404)
    return record


# ===== 4. 使用者 (account.json) =====
def create_user(account: str, name: str, role: str, password_hash: str) -> dict:
    if role not in ROLES:
        raise DataError(f"身分只能是 {'、'.join(ROLES)}")
    with _writing():
        users = _load("account")
        if any(u.get("account") == account for u in users):
            raise DataError("這個帳號已經有人用了", 409)
        user = {"id": _next_id("account", users), "account": account, "name": name, "role": role,
                "password_hash": password_hash, "created_at": _now()}
        users.append(user)
        _save("account", users)
        return user


def get_user(user_id: str):
    return _find(_load("account"), user_id)


def find_user_by_account(account: str):
    return next((u for u in _load("account") if u.get("account") == account), None)


def find_users_by_name(name: str) -> list:
    """用名字找人 (名字可能重複，所以回傳 list)；前後空白不算"""
    name = str(name or "").strip()
    return [u for u in _load("account") if str(u.get("name") or "").strip() == name] if name else []


def list_users(role: str = None) -> list:
    return [u for u in _load("account") if role is None or u.get("role") == role]


def update_user(user_id: str, **fields) -> dict:
    """改名字、密碼雜湊、身分；不能改 id 和帳號"""
    allowed = {"name", "password_hash", "role"}
    if set(fields) - allowed:
        raise DataError(f"只能修改：{'、'.join(sorted(allowed))}")
    if "role" in fields and fields["role"] not in ROLES:
        raise DataError(f"身分只能是 {'、'.join(ROLES)}")
    with _writing():
        users = _load("account")
        user = _require(users, user_id, "使用者")
        user.update(fields)
        _save("account", users)
        return user


def delete_user(user_id: str):
    """刪除使用者；還是某組的組長就不能刪 (要先換組長)"""
    with _writing():
        users = _load("account")
        _require(users, user_id, "使用者")
        groups = _load("group")
        leading = [g["name"] for g in groups if g.get("leader") == user_id]
        if leading:
            raise DataError(f"還是「{'、'.join(leading)}」的組長，請先換組長", 409)
        members = _load("group_assignment")
        for gid in members:
            members[gid] = [u for u in members[gid] if u != user_id]
        for g in groups:
            g["faculty"] = [u for u in g.get("faculty", []) if u != user_id]
            g.get("member_info", {}).pop(user_id, None)
        links = _load("user_assignment")
        links.pop(user_id, None)
        _save("group_assignment", members)
        _save("group", groups)
        _save("user_assignment", links)
        _save("account", [u for u in users if u["id"] != user_id])


# ===== 5. 小組 (group.json + group_assignment.json) =====
def create_group(name: str, goal: str, leader_id: str) -> dict:
    """建立小組：建立的人就是組長，也自動成為組員"""
    with _writing():
        user = _require(_load("account"), leader_id, "使用者")
        if user.get("role") != "student":
            raise DataError("只有學生可以建立小組並擔任組長")
        groups = _load("group")
        group = {"id": _next_id("group", groups), "name": name, "goal": goal,
                 "leader": leader_id, "faculty": [], "created_at": _now()}
        groups.append(group)
        members = _load("group_assignment")
        members[group["id"]] = [leader_id]
        _save("group", groups)
        _save("group_assignment", members)
        return group


def get_group(group_id: str):
    """小組資料加上組員清單；找不到回傳 None"""
    group = _find(_load("group"), group_id)
    if group is None:
        return None
    return {**group, "members": _load("group_assignment").get(group_id, [])}


def list_groups() -> list:
    """所有小組 (不含組員名單；要組員用 get_group)"""
    return _load("group")


def find_groups(name: str) -> list:
    """組名包含這段文字的小組 (不分大小寫；管理員查組用)"""
    key = (name or "").strip().lower()
    return [g for g in _load("group") if key in str(g.get("name", "")).lower()]


def group_members(group_id: str) -> list:
    return _load("group_assignment").get(group_id, [])


def groups_of_user(user_id: str) -> list:
    """這個人參加 (組員) 或指導 (教授) 的小組"""
    members = _load("group_assignment")
    return [get_group(g["id"]) for g in _load("group")
            if user_id in members.get(g["id"], []) or user_id in g.get("faculty", [])]


def role_in_group(user_id: str, group_id: str):
    """回傳 leader / member / faculty；不屬於這組回傳 None (權限判斷用)"""
    group = get_group(group_id)
    if group is None:
        return None
    if group["leader"] == user_id:
        return "leader"
    if user_id in group["members"]:
        return "member"
    if user_id in group.get("faculty", []):
        return "faculty"
    return None


def add_member(group_id: str, user_id: str) -> dict:
    with _writing():
        _require(_load("group"), group_id, "小組")
        user = _require(_load("account"), user_id, "使用者")
        if user.get("role") != "student":
            raise DataError("只有學生可以當組員")
        members = _load("group_assignment")
        if user_id in members.get(group_id, []):
            raise DataError("這個人已經在這組了", 409)
        members.setdefault(group_id, []).append(user_id)
        _save("group_assignment", members)
        return get_group(group_id)


def change_leader(group_id: str, new_leader_id: str) -> dict:
    """換組長：新組長一定要是這組的組員；原組長變成一般組員"""
    with _writing():
        groups = _load("group")
        group = _require(groups, group_id, "小組")
        if new_leader_id not in _load("group_assignment").get(group_id, []):
            raise DataError("新組長必須是這組的組員")
        group["leader"] = new_leader_id
        _save("group", groups)
        return get_group(group_id)


def remove_member(group_id: str, user_id: str):
    """
    離開或被移出小組。組長不能直接離開 (要先換組長)；
    最後一個人離開時，整組的資料 (小組、事情、衝突) 一起刪掉，回傳 None
    """
    with _writing():
        group = _require(_load("group"), group_id, "小組")
        members = _load("group_assignment")
        current = members.get(group_id, [])
        if user_id not in current:
            raise DataError("這個人不在這組", 404)
        if len(current) == 1:
            delete_group(group_id)
            return None
        if group["leader"] == user_id:
            raise DataError("組長要先把組長換給別人才能離開", 409)
        members[group_id] = [u for u in current if u != user_id]
        _save("group_assignment", members)
        if group.get("member_info", {}).pop(user_id, None) is not None:
            _save("group", _load_and_replace_group(group))
        return get_group(group_id)


def _load_and_replace_group(group: dict) -> list:
    """把改過的這一組放回 group.json 的 list (給 remove_member 用)"""
    return [group if g["id"] == group["id"] else g for g in _load("group")]


def set_member_info(group_id: str, user_id: str, **info) -> dict:
    """
    設定組員在這組的資料：skills (技能 list)、available_hours_per_week (每週可用時數)；
    存在 group.json 那一組的 member_info 裡 ({user_id: {...}})，同一個人在不同組可以不一樣
    """
    unknown = set(info) - MEMBER_INFO_FIELDS
    if unknown:
        raise DataError(f"不認得的欄位：{'、'.join(sorted(unknown))}")
    with _writing():
        groups = _load("group")
        group = _require(groups, group_id, "小組")
        if user_id not in _load("group_assignment").get(group_id, []):
            raise DataError("這個人不在這組", 404)
        entry = group.setdefault("member_info", {}).setdefault(user_id, {})
        entry.update(info)
        _save("group", groups)
        return dict(entry)


def member_info(group_id: str) -> dict:
    """這組每個組員的資料 {user_id: {skills, available_hours_per_week}}；沒設定過的人不會出現"""
    group = _find(_load("group"), group_id)
    return dict((group or {}).get("member_info", {}))


def add_faculty(group_id: str, user_id: str) -> dict:
    with _writing():
        groups = _load("group")
        group = _require(groups, group_id, "小組")
        user = _require(_load("account"), user_id, "使用者")
        if user.get("role") != "teacher":
            raise DataError("只有老師可以當指導教授")
        if user_id in group["faculty"]:
            raise DataError("這位老師已經在這組了", 409)
        group["faculty"].append(user_id)
        _save("group", groups)
        return get_group(group_id)


def remove_faculty(group_id: str, user_id: str) -> dict:
    with _writing():
        groups = _load("group")
        group = _require(groups, group_id, "小組")
        if user_id not in group["faculty"]:
            raise DataError("這位老師不在這組", 404)
        group["faculty"].remove(user_id)
        _save("group", groups)
        return get_group(group_id)


def delete_group(group_id: str):
    """刪除整組：小組資料、組員綁定、這組的事情 (含每個人的綁定)、這組的衝突紀錄、公告"""
    with _writing():
        groups = _load("group")
        _require(groups, group_id, "小組")
        assignments = _load("assignment")
        removed = {a["id"] for a in assignments if a.get("group_id") == group_id}
        links = _load("user_assignment")
        for uid in links:
            links[uid] = [a for a in links[uid] if a not in removed]
        members = _load("group_assignment")
        members.pop(group_id, None)
        _save("assignment", [a for a in assignments if a["id"] not in removed])
        _save("user_assignment", links)
        _save("group_assignment", members)
        _save("judgement", [j for j in _load("judgement") if j.get("group_id") != group_id])
        _save("announcement", [a for a in _load("announcement") if a.get("group_id") != group_id])
        _save("group", [g for g in groups if g["id"] != group_id])


# ===== 6. 事情 (assignment.json + user_assignment.json) =====
ASSIGNMENT_FIELDS = {"title", "description", "location", "start", "end", "due",
                     "level", "status", "kind", "repeat",
                     # 下面這些是 assign_server、progress_server 原本任務就有的欄位 (透過 state_store 存進來)
                     "task_code", "priority", "evidence", "meeting_id", "estimated_hours",
                     "workload_after_hours", "assignment_reason", "unassigned_reason",
                     # 會議要在幾天內回報成果 (reports.py)：要不要回報、期限、報備對應哪個會議、會議的報備是哪筆、成果、有沒有準時
                     "needs_report", "report_due", "report_of", "report_id", "outcome", "on_time",
                     "review_comment", "reviewed_by",                    # 批准或退回的人、原因
                     "link", "submitted_at"}                             # 交成果時附的連結、交的時間
MEMBER_INFO_FIELDS = {"skills", "available_hours_per_week"}   # 組員在這組的技能、每週可用時數


def create_assignment(title: str, created_by: str, people: list, group_id: str = None, **fields) -> dict:
    """
    新增一件事，並綁到 people 裡每個人的 user_assignment。
    group_id 是 None 代表個人的事 (例如「早上家裡有事」)。
    其他欄位 (都可省略)：description、location、start、end、due、level (red/yellow/green)、
                         status (預設 todo)、kind (task/event/busy…)、repeat (重複規則)
    """
    unknown = set(fields) - ASSIGNMENT_FIELDS
    if unknown:
        raise DataError(f"不認得的欄位：{'、'.join(sorted(unknown))}")
    with _writing():
        users = _load("account")
        for uid in [created_by, *people]:
            _require(users, uid, "使用者")
        if group_id is not None:
            _require(_load("group"), group_id, "小組")
        assignments = _load("assignment")
        record = {"id": _next_id("assignment", assignments), "group_id": group_id, "title": title,
                  "created_by": created_by, "status": "todo", **fields,
                  "created_at": _now(), "updated_at": _now()}
        assignments.append(record)
        links = _load("user_assignment")
        for uid in dict.fromkeys(people):                   # 去掉重複的人，保持順序
            links.setdefault(uid, []).append(record["id"])
        _save("assignment", assignments)
        _save("user_assignment", links)
        return record


def get_assignment(assignment_id: str):
    return _find(_load("assignment"), assignment_id)


def people_of(assignment_id: str) -> list:
    """這件事跟哪些人有關 (從 user_assignment 反查)"""
    return [uid for uid, ids in _load("user_assignment").items() if assignment_id in ids]


def people_map() -> dict:
    """
    每件事跟哪些人有關 {assignment_id: [user_id...]}，一次反查全部。
    要查很多件時用這個：每件都叫 people_of 會每次讀一次整張表，事情一多就非常慢
    """
    result = {}
    for uid, ids in _load("user_assignment").items():
        for aid in ids:
            result.setdefault(aid, []).append(uid)
    return result


def update_assignment(assignment_id: str, **fields) -> dict:
    unknown = set(fields) - ASSIGNMENT_FIELDS
    if unknown:
        raise DataError(f"不認得的欄位：{'、'.join(sorted(unknown))}")
    with _writing():
        assignments = _load("assignment")
        record = _require(assignments, assignment_id, "事情")
        record.update(fields, updated_at=_now())
        _save("assignment", assignments)
        return record


def set_people(assignment_id: str, people: list) -> list:
    """重新設定這件事跟哪些人有關"""
    with _writing():
        _require(_load("assignment"), assignment_id, "事情")
        users = _load("account")
        for uid in people:
            _require(users, uid, "使用者")
        links = _load("user_assignment")
        for uid in links:
            links[uid] = [a for a in links[uid] if a != assignment_id]
        for uid in dict.fromkeys(people):
            links.setdefault(uid, []).append(assignment_id)
        _save("user_assignment", links)
        return people_of(assignment_id)


def delete_assignment(assignment_id: str):
    """刪掉一件事，所有人的綁定一起刪"""
    with _writing():
        assignments = _load("assignment")
        _require(assignments, assignment_id, "事情")
        links = _load("user_assignment")
        for uid in links:
            links[uid] = [a for a in links[uid] if a != assignment_id]
        _save("assignment", [a for a in assignments if a["id"] != assignment_id])
        _save("user_assignment", links)


def assignments_of_user(user_id: str) -> list:
    """這個人的所有事情 (照 user_assignment 綁的 ID 找出來)"""
    ids = set(_load("user_assignment").get(user_id, []))
    return [a for a in _load("assignment") if a["id"] in ids]


def assignments_of_group(group_id: str, include_personal: bool = False) -> list:
    """
    這組的事情。include_personal=True 時，也載入每個組員的個人事情
    (例如「早上家裡有事」)，看大家什麼時候有空要用
    """
    result = [a for a in _load("assignment") if a.get("group_id") == group_id]
    if include_personal:
        seen = {a["id"] for a in result}
        for uid in group_members(group_id):
            for a in assignments_of_user(uid):
                if a["id"] not in seen and a.get("group_id") is None:
                    result.append(a)
                    seen.add(a["id"])
    return result


# ===== 7. 衝突、抱怨 (judgement.json) =====
def add_judgement(group_id: str, **fields) -> dict:
    """存一筆衝突或抱怨；內容欄位由 judgement_server 決定 (例如 submitter、targets、topic、severity)"""
    with _writing():
        _require(_load("group"), group_id, "小組")
        records = _load("judgement")
        record = {"id": _next_id("judgement", records), "group_id": group_id, "status": "open",
                  **fields, "created_at": _now()}
        records.append(record)
        _save("judgement", records)
        return record


def list_judgements(group_id: str = None, status: str = None) -> list:
    return [j for j in _load("judgement")
            if (group_id is None or j.get("group_id") == group_id) and (status is None or j.get("status") == status)]


def update_judgement(judgement_id: str, **fields) -> dict:
    fields.pop("id", None)
    with _writing():
        records = _load("judgement")
        record = _require(records, judgement_id, "衝突紀錄")
        record.update(fields, updated_at=_now())
        _save("judgement", records)
        return record


# ===== 8. 提醒 (notification.json) =====
def add_notification(to_user: str, type_: str, message: str, **extra) -> dict:
    """存一則提醒，等對方上線時顯示 (例如被催促、需要調解)"""
    with _writing():
        _require(_load("account"), to_user, "使用者")
        records = _load("notification")
        record = {"id": _next_id("notification", records), "to": to_user, "type": type_,
                  "message": message, **extra, "read": False, "created_at": _now()}
        records.append(record)
        _save("notification", records)
        return record


def notifications_of(user_id: str, limit: int = 50) -> list:
    """這個人的全部提醒 (含已讀)，新的在前面"""
    mine = [n for n in _load("notification") if n.get("to") == user_id]
    return list(reversed(mine))[:max(int(limit), 0)]


def unread_notifications(user_id: str) -> list:
    return [n for n in _load("notification") if n.get("to") == user_id and not n.get("read")]


def mark_read(notification_id: str, user_id: str):
    """只能標記自己的提醒"""
    with _writing():
        records = _load("notification")
        record = _require(records, notification_id, "提醒")
        if record.get("to") != user_id:
            raise DataError("不能標記別人的提醒", 403)
        record["read"] = True
        _save("notification", records)


# ===== 8.5 公告 (announcement.json) =====
def add_announcement(group_id: str, author: str, author_role: str, text: str) -> dict:
    """存一則公告；author_role 是發的時候的身分 (leader / member / faculty / admin)，網頁用來分顏色、篩選"""
    text = (text or "").strip()
    if not text:
        raise DataError("公告內容不能空白")
    with _writing():
        _require(_load("group"), group_id, "小組")
        records = _load("announcement")
        record = {"id": _next_id("announcement", records), "group_id": group_id, "author": author,
                  "author_role": author_role, "text": text, "created_at": _now()}
        records.append(record)
        _save("announcement", records)
        return record


def get_announcement(announcement_id: str):
    return _find(_load("announcement"), announcement_id)


def list_announcements(group_id: str, role: str = None, since: str = None, until: str = None,
                       limit: int = 50) -> list:
    """這組的公告，新的在前面；可以只看某個身分發的 (role)、某段日期 (since、until 是 YYYY-MM-DD，含當天)"""
    result = [a for a in _load("announcement") if a.get("group_id") == group_id
              and (role is None or a.get("author_role") == role)
              and (since is None or a.get("created_at", "")[:10] >= since)
              and (until is None or a.get("created_at", "")[:10] <= until)]
    return list(reversed(result))[:max(int(limit), 0)]


def delete_announcement(announcement_id: str):
    with _writing():
        records = _load("announcement")
        _require(records, announcement_id, "公告")
        _save("announcement", [a for a in records if a["id"] != announcement_id])


# ===== 8.6 系統設定 (setting.json，管理員在網頁改) =====
SETTING_DEFAULTS = {"api_qa_open": True}                      # api_qa_open：問 API 頁所有人都能用 (False 只有管理員)


def get_setting(name: str, default=None):
    """讀一個系統設定；沒設定過就用 SETTING_DEFAULTS 或 default"""
    return _load("setting").get(name, SETTING_DEFAULTS.get(name, default))


def set_setting(name: str, value):
    """改一個系統設定 (權限在網頁的管理員頁檢查)"""
    with _writing():
        settings = _load("setting")
        settings[name] = value
        _save("setting", settings)
        return settings


# ===== 9. 使用紀錄 (usage_log.jsonl，一行一筆) =====
def log_usage(user_id: str, tool: str, status: str, duration_ms: int = None, group_id: str = None, **extra):
    """記一筆「誰在什麼時候用了什麼」；不存使用者的原話"""
    record = {"time": datetime.now().isoformat(timespec="seconds"), "user_id": user_id,
              "group_id": group_id, "tool": tool, "status": status, "duration_ms": duration_ms, **extra}
    with _writing():
        path = _path("usage_log")
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as f:           # "a"：接在檔案最後，不用重寫整個檔案
            f.write(json.dumps(record, ensure_ascii=False) + "\n")
    return record


def query_usage(user_id: str = None, tool: str = None, since: str = None) -> list:
    """查使用紀錄；since 例如 "2026-12-01" """
    path = _path("usage_log")
    if not path.exists():
        return []
    result = []
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        try:
            r = json.loads(line)
        except json.JSONDecodeError:
            continue                                         # 壞掉的一行跳過，不影響其他紀錄
        if (user_id is None or r.get("user_id") == user_id) and (tool is None or r.get("tool") == tool) \
                and (since is None or r.get("time", "") >= since):
            result.append(r)
    return result


# ===== 10. 登入時先載入：自己的、小組的 =====
VIEW_SOURCES = ["account", "group", "group_assignment", "assignment", "user_assignment"]


def my_view(user_id: str) -> dict:
    """自己的資料 + 參加的小組 + 自己的事情 (有快取)"""
    def load():
        user = get_user(user_id)
        if user is None:
            raise DataError("找不到使用者", 404)
        public = {k: v for k, v in user.items() if k != "password_hash"}
        return {"user": public, "groups": groups_of_user(user_id), "assignments": assignments_of_user(user_id)}
    return _cached(("my_view", user_id), VIEW_SOURCES, load)


def group_view(group_id: str, include_personal: bool = True) -> dict:
    """小組資料 + 組員 + 這組的事情 (含組員個人的事，看空閒時間用；有快取)"""
    def load():
        group = get_group(group_id)
        if group is None:
            raise DataError("找不到小組", 404)
        return {"group": group, "assignments": assignments_of_group(group_id, include_personal)}
    return _cached(("group_view", group_id, include_personal), VIEW_SOURCES, load)


def preload(user_id: str) -> dict:
    """登入時呼叫：先把自己和每個小組的資料載進快取，之後讀就會命中"""
    view = my_view(user_id)
    for g in view["groups"]:
        group_view(g["id"])
    return view