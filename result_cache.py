"""
result_cache.py  查詢工具算好的結果存在 dict 裡 (MCP server 用)

同一組、同一個人、同樣的參數再問一次，而且資料沒變 → 直接拿上次算好的信封，不用每次都重算。
資料有沒有變：看那個工具用到的資料檔 (database._stamp：修改時間和大小)，任何一個檔案變了就重算；
跟時間有關的 (「接下來的事」「現在之後的空檔」) 也把現在的時間 (每 10 分鐘一格) 放進鑰匙，過了就重算。
最多存 MAX_ENTRIES 筆，滿了丟最久沒用的 (跟 database 的快取一樣是 LRU)。

用法 (server 的工具函式)：
    @result_cache.cached("team_status", ["assignment", "user_assignment", "group", "group_assignment", "account"])
    def team_status(args): ...
命中時 console 會多一行進度：「[快取] 資料沒變，用上次算好的結果」
"""
import copy
import json
import threading
from collections import OrderedDict
from datetime import datetime
from functools import wraps

import database
import notify
import state_store

MAX_ENTRIES = 200
_cache = OrderedDict()            # 鑰匙 → 信封
_lock = threading.Lock()
stats = {"hit": 0, "miss": 0}


def _key(tool: str, sources: list, args: dict) -> tuple:
    now = datetime.now()
    clock = now.strftime("%Y-%m-%d %H:") + str(now.minute // 10)        # 每 10 分鐘一格
    clean = {k: v for k, v in (args or {}).items() if not k.startswith("_")}
    return (tool, state_store.current_group(), state_store.actor(), json.dumps(clean, sort_keys=True, ensure_ascii=False),
            database._stamp(sources), clock)


def cached(tool: str, sources: list, skip=None):
    """
    包住查詢工具：鑰匙一樣就回傳上次的信封 (複本)；status 不是 ok (例如找不到人) 的不存。
    skip(args) 回傳 True 的這次不用快取 (例如順便把通知標成已讀，會改資料)
    """
    def wrap(handler):
        @wraps(handler)
        def run(args: dict) -> dict:
            if skip and skip(args):
                return handler(args)
            key = _key(tool, sources, args)
            with _lock:
                hit = _cache.get(key)
                if hit is not None:
                    _cache.move_to_end(key)
                    stats["hit"] += 1
            if hit is not None:
                notify.progress("[快取] 資料沒變，用上次算好的結果")
                return copy.deepcopy(hit)
            env = handler(args)
            stats["miss"] += 1
            if env.get("status") == "ok":
                with _lock:
                    _cache[key] = copy.deepcopy(env)
                    _cache.move_to_end(key)
                    while len(_cache) > MAX_ENTRIES:
                        _cache.popitem(last=False)
            return env
        return run
    return wrap
