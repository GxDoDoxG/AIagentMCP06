"""
name_mask.py  名字換代號：送給 LLM 之前把人名換成 USER_u003，拿到回答之後再換回名字

為什麼要換：
  名字是個人資料，送給 LLM 的只有代號
  中文名字 LLM 常常寫錯字 (小莩、谁)；代號是英文，不會寫錯，也能直接換回 user_id 寫進資料庫
  代號裡就是 user_id，LLM 編出不存在、或不是這組的代號，一檢查就抓得到

名單從哪來：database 的小組 (組員 + 教授)，名字用 get_user 拿。全部是程式比對，不用 LLM。
只認得有帳號的人；名字太短 (MIN_NAME_LEN)、或同一組有兩個人同名的，不換，交給呼叫的人處理 (例如問使用者是哪一個)。

用法 (chat_service 會這樣接)：
    table = name_mask.name_table(group_id)              # 這組的名單
    text = name_mask.mask(user_input, table)            # 小明說小華… → USER_u002 說 USER_u003…
    ... LLM 選工具、填參數 ...
    bad = name_mask.check_codes(args, table)            # LLM 用了不存在、或不是這組的代號 → 不要執行
    args = name_mask.decode_args(args, table)           # 參數裡的代號 → user_id (整個是代號的) 或名字 (夾在文字裡的)
    reply = name_mask.unmask(llm_reply, table)          # 回答裡的代號 → 名字，給使用者看

自我測試：python test_name_mask.py
"""
import re

import database

CODE_PREFIX = "USER_"
CODE_PATTERN = re.compile(r"USER_(u\d+)")    # 代號：USER_ 加上 user_id
MIN_NAME_LEN = 2                              # 名字至少幾個字才換 (一個字太容易誤換，例如名字叫「明」，「明天」就會被換掉)


def code_of(user_id: str) -> str:
    """user_id → 代號，例如 u003 → USER_u003"""
    return f"{CODE_PREFIX}{user_id}"


def _key(name: str) -> str:
    """比對用的寫法：英文名字不分大小寫，所以轉小寫；中文不變"""
    return name.lower() if name.isascii() else name


def name_table(group_id: str = None, user_ids=()) -> dict:
    """
    做出名單：這組的組員和教授，加上 user_ids 指定的人 (例如沒有小組時只放自己)
    回傳 {"ids": {user_id: 名字}, "names": {名字: user_id},
          "ambiguous": {名字: [同名的 user_id...]}, "short": [太短、不換的名字]}
    """
    ids = []
    if group_id is not None:
        group = database.get_group(group_id)
        if group is None:
            raise database.DataError("找不到小組", 404)
        ids += list(group["members"]) + list(group.get("faculty", []))
    ids += list(user_ids)
    table = {"ids": {}, "names": {}, "ambiguous": {}, "short": []}
    owners = {}                                          # 名字 → 叫這個名字的人
    for uid in dict.fromkeys(ids):                       # 去掉重複又保持順序
        user = database.get_user(uid)
        if user is None:
            continue
        name = str(user.get("name") or "").strip()
        table["ids"][uid] = name
        if len(name) < MIN_NAME_LEN:
            if name:
                table["short"].append(name)
            continue
        owners.setdefault(_key(name), []).append((uid, name))
    for key, people in owners.items():
        if len(people) == 1:
            table["names"][people[0][1]] = people[0][0]
        else:
            table["ambiguous"][people[0][1]] = [uid for uid, _ in people]
    return table


def _pattern(names) -> re.Pattern:
    """
    把好幾個名字做成一個正規表示式：長的排前面 (「小明華」要比「小明」先比對)；
    英文名字前後不能接英文字母、數字、底線 (Amy 不會換到 Amyson 裡面)，而且不分大小寫
    """
    parts = []
    for name in sorted(names, key=len, reverse=True):
        escaped = re.escape(name)
        parts.append(rf"(?i:(?<![A-Za-z0-9_]){escaped}(?![A-Za-z0-9_]))" if name.isascii() else escaped)
    return re.compile("|".join(parts)) if parts else None


def mask(text: str, table: dict) -> str:
    """把文字裡名單上的名字換成代號 (同名的、太短的不換)"""
    pattern = _pattern(table["names"])
    if not pattern or not text:
        return text
    lookup = {_key(n): uid for n, uid in table["names"].items()}
    return pattern.sub(lambda m: code_of(lookup[_key(m.group(0))]), text)


def unmask(text: str, table: dict) -> str:
    """把文字裡的代號換回名字；名單上沒有的代號保持原樣 (可以用 check_codes 找出來)"""
    if not text:
        return text
    return CODE_PATTERN.sub(lambda m: table["ids"].get(m.group(1)) or m.group(0), text)


def mentioned(text: str, table: dict) -> list:
    """文字裡提到名單上的哪些人 (照出現順序、不重複)，回傳 user_id 的 list"""
    pattern = _pattern(table["names"])
    if not pattern or not text:
        return []
    lookup = {_key(n): uid for n, uid in table["names"].items()}
    return list(dict.fromkeys(lookup[_key(m.group(0))] for m in pattern.finditer(text)))


def ambiguous_in(text: str, table: dict) -> dict:
    """文字裡出現的同名名字：{名字: [user_id...]}；呼叫的人要問使用者是哪一個"""
    pattern = _pattern(table["ambiguous"])
    if not pattern or not text:
        return {}
    lookup = {_key(n): n for n in table["ambiguous"]}
    found = dict.fromkeys(lookup[_key(m.group(0))] for m in pattern.finditer(text))
    return {name: table["ambiguous"][name] for name in found}


def outsiders(text: str, table: dict) -> list:
    """
    文字裡提到、有帳號但「不在名單上」的人 (例如別組的人)：[{"user_id", "name"}]
    呼叫的人可以提醒「這個人不在你們組」
    """
    known = {_key(n) for n in table["ids"].values() if n}
    others = {}
    for user in database.list_users():
        name = str(user.get("name") or "").strip()
        if len(name) >= MIN_NAME_LEN and user["id"] not in table["ids"] and _key(name) not in known:
            others.setdefault(name, user["id"])
    pattern = _pattern(others)
    if not pattern or not text:
        return []
    lookup = {_key(n): n for n in others}
    found = dict.fromkeys(lookup[_key(m.group(0))] for m in pattern.finditer(text))
    return [{"user_id": others[name], "name": name} for name in found]


def _walk(obj, fn):
    """dict、list 裡面每個字串都用 fn 換掉 (key 不換)，回傳新的一份，不改到原本的"""
    if isinstance(obj, str):
        return fn(obj)
    if isinstance(obj, dict):
        return {k: _walk(v, fn) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [_walk(v, fn) for v in obj]
    return obj


def mask_data(obj, table: dict):
    """dict / list 裡所有字串都換成代號 (例如工具的結果要再交給 LLM)"""
    return _walk(obj, lambda s: mask(s, table))


def unmask_data(obj, table: dict):
    """dict / list 裡所有代號都換回名字 (例如要顯示給使用者確認的參數)"""
    return _walk(obj, lambda s: unmask(s, table))


def check_codes(obj, table: dict) -> list:
    """
    驗證代號：找出 obj (文字、dict、list 都可以) 裡不在名單上的代號，回傳 user_id 的 list (不重複)
    空的 list 代表全部都對；不是空的就不要執行，LLM 可能編了不存在、或不是這組的人
    """
    bad = []

    def collect(s):
        bad.extend(uid for uid in CODE_PATTERN.findall(s) if uid not in table["ids"])
        return s

    _walk(obj, collect)
    return list(dict.fromkeys(bad))


def decode_args(obj, table: dict):
    """
    LLM 填的工具參數轉回來給 server 用：
    整個字串就是一個代號的 → user_id (例如 people: ["USER_u003"] → ["u003"])；
    夾在文字裡的代號 → 名字 (例如描述「USER_u003 負責第 2 章」→「王小華 負責第 2 章」)
    """
    def convert(s):
        whole = CODE_PATTERN.fullmatch(s.strip())
        return whole.group(1) if whole else unmask(s, table)

    return _walk(obj, convert)
