"""
test_postcheck.py  執行後檢查的測試

執行：python test_postcheck.py
不會呼叫模型，也不會連 MCP Server；衝突案例取自 conflict_cases.md。
"""
import json

from postcheck import run_postcheck

passed = failed = 0


def check(name, condition):
    global passed, failed
    if condition:
        passed += 1
    else:
        failed += 1
        print(f"[失敗] {name}")


def conflict_env(parties, issue_summary, root_causes, escalate=False, status="ok"):
    return {"agent": "conflict", "tool": "mediate_conflict", "status": status,
            "display": "", "warnings": [],
            "data": {"parties": parties, "issue_summary": issue_summary,
                     "root_causes": root_causes, "escalate_to_teacher": escalate}}


def has(result, keyword):
    return any(keyword in w for w in result.warnings)


# --- 1. 依回傳狀態如實回報 ---
check("ok → 完成", run_postcheck({"tool": "add_task", "status": "ok"}).header.startswith("✅"))
check("error → 執行失敗", "失敗" in run_postcheck({"tool": "add_task", "status": "error"}).header)
check("needs_clarification → 沒有執行",
      "沒有執行" in run_postcheck({"tool": "update_task_status", "status": "needs_clarification"}).header)
check("狀態不明也要明講", "狀態不明" in run_postcheck({"tool": "add_task", "status": "done?"}).header)

# 分派：status 是 ok 不代表真的有改
def assign_env(tool, assignments, unassigned=(), warnings=()):
    return {"agent": "assign", "tool": tool, "status": "ok", "warnings": list(warnings),
            "data": {"assignments": list(assignments), "unassigned": list(unassigned)}}

done = [{"task_id": "t1", "owner": "小美"}]
check("分派成功、沒有被跳過 → 完成",
      run_postcheck(assign_env("assign_tasks", done)).header.startswith("✅"))
check("一項都沒改 (找不到任務) → 沒有變更",
      "沒有變更" in run_postcheck(assign_env("assign_tasks", [], warnings=["找不到任務 t9，未更新"])).header)
check("改了一部分、有項目被跳過 → 部分完成",
      "部分完成" in run_postcheck(assign_env("assign_tasks", done, warnings=["找不到任務 t9，未更新"])).header)
check("只有工作量提醒、沒有被跳過 → 仍是完成",
      run_postcheck(assign_env("assign_tasks", done, warnings=["小美工時超過每週可用時數"])).header.startswith("✅"))
check("取消分派也算有改 → 完成",
      run_postcheck(assign_env("assign_tasks", [], unassigned=[{"task_id": "t1"}])).header.startswith("✅"))
check("分派建議 → 明講沒有寫入",
      "沒有寫入" in run_postcheck(assign_env("suggest_assignments", done)).header)

check("失敗時不檢查衝突內容",
      run_postcheck(conflict_env(["小華"], "小華很廢", ["小華不做事"], status="error"), "小華很廢").warnings == [])

# --- 2. 雙方都有說法：不警告 (conflict_cases 案例 1、2、3) ---
case1 = "小明覺得小華一直拖延 API 串接，導致前端沒辦法測試；小華則說小明需求一直改，他每次做好又要重寫。"
r = run_postcheck(conflict_env(["小明", "小華"], "雙方對串接進度與需求變更看法不同",
                               ["小明認為小華拖延", "小華認為需求一直改"]), case1)
check("案例 1 雙方都有說法 → 沒有警告", r.warnings == [])

case2 = "小美負責簡報，但她說其他人都不給資料，最後都要她熬夜趕工。阿傑覺得大家都有在做，只是小美沒有主動問。"
r = run_postcheck(conflict_env(["小美", "阿傑"], "雙方對資料提供的認知不同", ["溝通不足"]), case2)
check("案例 2 用「她說」也算一方 → 沒有警告", r.warnings == [])

case3 = "小明想用 Streamlit 因為比較好看，小華堅持用 Gradio 因為老師範例都用它。"
r = run_postcheck(conflict_env(["小明", "小華"], "框架選擇意見分歧", ["技術偏好不同"]), case3)
check("案例 3「想」「堅持」都算表達意見 → 沒有警告", r.warnings == [])

# --- 3. 只有單方說法 ---
one_side = "小明說小華都不回訊息，害他進度落後"
r = run_postcheck(conflict_env(["小明", "小華"], "小華都不回訊息", ["小華不負責任"]), one_side)
check("只有小明發言 → 提醒單方說法", has(r, "單方說法"))
check("點出沒發言的是小華", has(r, "小華沒有表達意見"))
check("「小華都不回訊息」被標成寫成事實", has(r, "「小華都不回訊息」把單方說法寫成事實"))
check("「小華不負責任」被標成寫成事實", has(r, "「小華不負責任」把單方說法寫成事實"))

r = run_postcheck(conflict_env(["小明", "小華"], "小明認為小華不回訊息", ["根據小明的說法，訊息回覆太慢"]),
                  one_side)
check("有寫「誰說的」→ 仍提醒單方，但不標成寫成事實",
      has(r, "單方說法") and not has(r, "寫成事實"))

case4 = "小華根本是全組最廢的人，什麼都不做，每次都找藉口，大家都受不了他。"
r = run_postcheck(conflict_env(["小華"], "小華什麼都不做", ["小華找藉口"]), case4)
check("案例 4 只有一個人 → 提醒", has(r, "只有 1 人"))
check("案例 4 分析把指控寫成事實 → 標出", has(r, "「小華什麼都不做」把單方說法寫成事實"))

r = run_postcheck(conflict_env(["小明", "小華"], "小華不回訊息", ["溝通不良"], escalate=True), one_side)
check("單方說法就要老師介入 → 提醒", has(r, "老師介入"))

r = run_postcheck(conflict_env([], "", []), "我們組最近氣氛很差。")
check("案例 5 資訊不足 (沒有衝突雙方) → 提醒", has(r, "只有 0 人"))

# --- 4. 其他 ---
r = run_postcheck({"tool": "add_task", "status": "ok", "data": {"task": {"owner": "小明"}}}, one_side)
check("不是衝突調解 → 不做衝突檢查", r.warnings == [])

env = conflict_env(["小明", "小華"], "小華都不回訊息", ["小華不負責任"])
before = json.dumps(env, ensure_ascii=False)
run_postcheck(env, one_side)
check("不修改原本的信封", json.dumps(env, ensure_ascii=False) == before)
check("to_log 可以轉成 JSON", json.loads(json.dumps(run_postcheck(env, one_side).to_log(), ensure_ascii=False)))

print(f"通過 {passed}，失敗 {failed}")
raise SystemExit(1 if failed else 0)