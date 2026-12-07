"""
test_precheck.py  呼叫前檢查的測試

執行：python test_precheck.py
今天固定為 2026-12-03 (週四)，不會呼叫模型，也不會連 MCP Server。
"""
from datetime import date

from precheck import check_args, date_hint, find_dates, find_times, run_precheck

TODAY = date(2026, 12, 3)   # 週四
passed = failed = 0


def check(name, got, want):
    global passed, failed
    if got == want:
        passed += 1
    else:
        failed += 1
        print(f"[FAIL] {name}\n       got:  {got!r}\n       want: {want!r}")


def dates(text):
    return [f"{h.value:%Y-%m-%d}" for h in find_dates(text, TODAY)]


def kinds(tool, args, text):
    return [(i.field, i.kind) for i in check_args(tool, args, text, TODAY, known_names=set())]


def scripted(answers):
    """模擬使用者依序輸入的答案"""
    it = iter(answers)
    return lambda prompt: next(it)


quiet = lambda *a, **k: None

# ===== 1. 相對日期換算 =====
check("今天", dates("今天要交"), ["2026-12-03"])
check("明天", dates("明天開會"), ["2026-12-04"])
check("後天", dates("後天開會"), ["2026-12-05"])
check("大後天", dates("大後天開會"), ["2026-12-06"])
check("這週五", dates("這週五前"), ["2026-12-04"])
check("下週五", dates("下週五前小美要做簡報"), ["2026-12-11"])
check("下周一", dates("下周一"), ["2026-12-07"])
check("下禮拜三", dates("下禮拜三"), ["2026-12-09"])
check("下下週二", dates("下下週二"), ["2026-12-15"])
check("下星期天", dates("下星期天"), ["2026-12-13"])
check("單獨週五", dates("週五前交"), ["2026-12-04"])
check("單獨週三 (已過)", dates("週三開會"), ["2026-12-09"])
check("單獨週四 (今天)", dates("週四開會"), ["2026-12-03"])
check("3天後", dates("3天後"), ["2026-12-06"])
check("三天後", dates("三天後"), ["2026-12-06"])
check("兩週後", dates("兩週後"), ["2026-12-17"])
check("12/10", dates("12/10 下課前"), ["2026-12-10"])
check("12月10日", dates("12月10日"), ["2026-12-10"])
check("十二月十號", dates("十二月十號"), ["2026-12-10"])
check("1/5 跨年", dates("1/5 交"), ["2027-01-05"])
check("2026-12-25", dates("2026-12-25"), ["2026-12-25"])
check("月底", dates("月底前"), ["2026-12-31"])
check("下個月5號", dates("下個月5號"), ["2027-01-05"])
check("15號", dates("15號前"), ["2026-12-15"])
check("1號 (已過)", dates("1號前"), ["2027-01-01"])
check("下週沒說星期幾", dates("下週要交"), [])
check("沒有日期", dates("登入 API 我做完了"), [])
check("下週五不重複算週五", dates("下週五"), ["2026-12-11"])

# ===== 2. 時間 =====
check("下午兩點半", [t.hhmm for t in find_times("下午兩點半")], ["14:30"])
check("晚上7點", [t.hhmm for t in find_times("晚上7點")], ["19:00"])
check("早上9點15分", [t.hhmm for t in find_times("早上9點15分")], ["09:15"])
check("14:00-16:00", [t.hhmm for t in find_times("14:00-16:00")], ["14:00", "16:00"])

# ===== 3. 給模型的提示 =====
check("提示含換算結果", "「下週五」 = 2026-12-11 (Friday)" in date_hint("下週五前交", TODAY), True)
check("沒日期不給提示", date_hint("目前進度如何？", TODAY), "")

# ===== 4. add_task 檢查 =====
text = "下週五前小美要做簡報"
check("add_task 正確", kinds("add_task", {"title": "簡報", "owner": "小美", "due": "2026-12-11",
                                          "priority": "nothing", "evidence": text}, text), [])
check("add_task 日期算錯", kinds("add_task", {"owner": "小美", "due": "2026-12-04"}, text),
      [("due", "date_mismatch")])
check("add_task 人名被翻譯", kinds("add_task", {"owner": "Xiaomei", "due": "2026-12-11"}, text),
      [("owner", "name_mismatch")])
check("add_task 缺負責人與期限", kinds("add_task", {"owner": "nothing", "due": "nothing"}, "要做簡報"),
      [("owner", "missing"), ("due", "missing")])
check("add_task 期限是編的", kinds("add_task", {"owner": "小美", "due": "2026-12-10"}, "小美要做簡報"),
      [("due", "date_unsupported")])
check("add_task 下週沒說星期幾", kinds("add_task", {"owner": "小美", "due": "2026-12-11"}, "小美下週要做簡報"),
      [("due", "date_unsupported")])
check("add_task 自稱我", kinds("add_task", {"owner": "我", "due": "2026-12-11"}, "我下週五前要交簡報"),
      [("owner", "self")])
check("add_task 日期格式錯", kinds("add_task", {"owner": "小美", "due": "12/11"}, text),
      [("due", "format")])

# ===== 5. save_meeting 檢查 =====
text = "下週五下午兩點在圖書館 3F 開會，小明、小華參加"
good = {"outline": "開會", "start_time": "2026-12-11 14:00", "end_time": "nothing",
        "location": "圖書館 3F", "members": "小明, 小華"}
check("meeting 正確", kinds("save_meeting", good, text), [])
check("meeting 時間錯", kinds("save_meeting", {**good, "start_time": "2026-12-11 02:00"}, text),
      [("start_time", "date_mismatch")])
check("meeting 地點編造", kinds("save_meeting", {**good, "location": "學生會館"}, text),
      [("location", "place_mismatch")])
check("meeting 多一個人", kinds("save_meeting", {**good, "members": "小明, 小華, 小美"}, text),
      [("members[2]", "name_mismatch")])
check("meeting 缺時間地點成員",
      kinds("save_meeting", {"outline": "吃拉麵", "start_time": "nothing", "end_time": "nothing",
                             "location": "nothing", "members": "nothing"}, "我們要吃拉麵"),
      [("start_time", "missing"), ("location", "missing"), ("members", "missing")])
check("meeting 沒說幾點",
      kinds("save_meeting", {**good, "start_time": "2026-12-11 00:00"}, "下週五在圖書館 3F 開會，小明、小華參加"),
      [("start_time", "time_missing")])
check("meeting 結束時間編造", kinds("save_meeting", {**good, "end_time": "2026-12-11 16:00"}, text),
      [("end_time", "time_missing")])

# ===== 6. 其他 tool =====
check("進度查詢全組", kinds("get_progress_report", {"owner": "nothing"}, "目前進度如何？"), [])
check("進度查詢人名錯", kinds("get_progress_report", {"owner": "小明"}, "小華的進度如何？"),
      [("owner", "name_mismatch")])
check("衝突只填原話的人", kinds("mediate_conflict", {"parties": ["小明", "小華"]}, "小明和小華在吵分工"), [])
check("衝突編出第三人", kinds("mediate_conflict", {"parties": ["小明", "阿傑"]}, "小明和小華在吵分工"),
      [("parties[1]", "name_mismatch")])
check("update_task_status 不檢查", kinds("update_task_status", {"task": "t1", "status": "done"}, "做完了"), [])
check("assign 名單內的人", [(i.field, i.kind) for i in check_args(
    "assign_tasks", {"assignments": [{"task_id": "t1", "owner": "阿豪"}], "unassigned": []},
    "幫我們分工", TODAY, known_names={"阿豪"})], [])
check("assign 名單外的人", kinds("assign_tasks",
      {"assignments": [{"task_id": "t1", "owner": "路人"}], "unassigned": []}, "幫我們分工"),
      [("assignments[0].owner", "name_mismatch")])

check("suggest 名單內的人", [(i.field, i.kind) for i in check_args(
    "suggest_assignments", {"assignments": [{"task_id": "t1", "owner": "小美"}], "unassigned": []},
    "誰適合做 t1？", TODAY, known_names={"小美"})], [])
check("suggest 名單外的人", kinds("suggest_assignments",
      {"assignments": [{"task_id": "t1", "owner": "路人"}], "unassigned": []}, "誰適合做 t1？"),
      [("assignments[0].owner", "name_mismatch")])
check("新增成員正確", kinds("upsert_member", {"name": "阿豪", "skills": ["後端"]}, "新增成員阿豪，會後端"), [])
check("新增成員名字被翻譯", kinds("upsert_member", {"name": "Ahao"}, "新增成員阿豪"),
      [("name", "name_mismatch")])

# ===== 7. 詢問使用者並修正 =====
args, issues = run_precheck("add_task", {"title": "簡報", "owner": "小美", "due": "2026-12-04",
                                         "priority": "nothing", "evidence": "下週五前小美要做簡報"},
                            "下週五前小美要做簡報", ask=scripted([""]), show=quiet, today=TODAY)
check("Enter 採用換算日期", args["due"], "2026-12-11")

args, _ = run_precheck("add_task", {"title": "簡報", "owner": "nothing", "due": "nothing"},
                       "要做簡報", ask=scripted(["小美", "下週五"]), show=quiet, today=TODAY)
check("補負責人", args["owner"], "小美")
check("補期限 (輸入相對日期)", args["due"], "2026-12-11")

args, _ = run_precheck("add_task", {"title": "簡報", "owner": "我", "due": "2026-12-11"},
                       "我下週五前要交簡報", ask=scripted(["我", "謝汶諺"]), show=quiet, today=TODAY)
check("自稱我改成真名 (再回答我會重問)", args["owner"], "謝汶諺")

args, _ = run_precheck("add_task", {"title": "簡報", "owner": "nothing", "due": "nothing"},
                       "要做簡報", ask=scripted(["", "小美", "看不懂的日期", "12/11"]),
                       show=quiet, today=TODAY)
check("必填欄位按 Enter 會重問", args["owner"], "小美")
check("看不懂的日期會重問", args["due"], "2026-12-11")

args, _ = run_precheck("add_task", {"title": "簡報", "owner": "nothing", "due": "nothing"},
                       "要做簡報", ask=scripted(["取消"]), show=quiet, today=TODAY)
check("取消", args, None)

args, _ = run_precheck("save_meeting", {**good, "members": "小明, 小華, 小美"}, text,
                       ask=scripted([""]), show=quiet, today=TODAY)
check("Enter 刪除編造的成員", args["members"], "小明, 小華")

args, _ = run_precheck("save_meeting", {**good, "start_time": "2026-12-11 00:00"},
                       "下週五在圖書館 3F 開會，小明、小華參加",
                       ask=scripted(["下午兩點"]), show=quiet, today=TODAY)
check("只補幾點，沿用日期", args["start_time"], "2026-12-11 14:00")

args, _ = run_precheck("mediate_conflict", {"parties": ["小明", "阿傑"]}, "小明和小華在吵分工",
                       ask=scripted(["小華"]), show=quiet, today=TODAY)
check("清單型欄位維持 list", args["parties"], ["小明", "小華"])

args, issues = run_precheck("get_progress_report", {"owner": "nothing"}, "目前進度如何？",
                            ask=scripted([]), show=quiet, today=TODAY)
check("沒問題時不詢問", (args, issues), ({"owner": "nothing"}, []))

check("紀錄不含人名", issues == [] and True, True)
_, issues = run_precheck("add_task", {"owner": "Xiaomei", "due": "2026-12-11"}, "下週五前小美要做簡報",
                         ask=scripted(["小美"]), show=quiet, today=TODAY)
check("to_log 只有欄位與種類", [i.to_log() for i in issues], [{"field": "owner", "kind": "name_mismatch"}])

print(f"\n通過 {passed}，失敗 {failed}")
raise SystemExit(1 if failed else 0)
