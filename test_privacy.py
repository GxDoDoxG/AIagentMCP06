"""
test_privacy.py  紀錄與隱私的自我測試

執行：python test_privacy.py
用暫存資料夾測試，不會動到真正的 agent_runs.jsonl、project_state.json、.env。
"""
import json
import os
import tempfile
from pathlib import Path

import common
from common import make_envelope
from privacy import sanitize_run

passed = failed = 0


def check(name, condition):
    global passed, failed
    if condition:
        passed += 1
    else:
        failed += 1
        print(f"[失敗] {name}")


FAKE_TOKEN = "cfAbC123def456GHI789jkl012MNO345pqr"  # 假的 Cloudflare token
FAKE_ACCOUNT = "9f8e7d6c5b4a3f2e1d0c9b8a7f6e5d4c"

tmp = Path(tempfile.mkdtemp())
state_file = tmp / "project_state.json"
env_file = tmp / ".env"
state_file.write_text(json.dumps({
    "members": [{"name": "小明"}, {"name": "小明華"}, "Lin"],
    "tasks": [{"id": "t1", "owner": "阿傑"}],
}, ensure_ascii=False), encoding="utf-8")
env_file.write_text(f"CLOUDFLARE_ACCOUNT_ID={FAKE_ACCOUNT}\nCLOUDFLARE_API_TOKEN={FAKE_TOKEN}\n",
                    encoding="utf-8")

user_input = "小明和小華在吵分工，小明說小華都不回訊息，Linux 環境也一直出錯"
conflict = make_envelope(
    "conflict", "mediate_conflict",
    data={"parties": ["小明", "小華", "小美"],  # 小美：模型編造的人
          "issue_summary": "小明認為小華不回訊息",
          "root_causes": ["小明華的需求沒說清楚"],
          "suggestions": [{"action": "小明和小華約時間談", "rationale": "釐清分工"}],
          "escalate_to_teacher": False,
          "evidence": ["小明說小華都不回訊息"]},
    display="衝突成員：小明、小華、小美\n我們建議先約時間談",
    input_summary="衝突調解：小明、小華、小美",
    warnings=[f"token={FAKE_TOKEN}"],
    arguments={"parties": ["小明", "小華", "小美"], "note": f"Bearer {FAKE_TOKEN}"},
)
original = json.dumps(conflict, ensure_ascii=False)
row = sanitize_run(conflict, user_input=user_input, model="@cf/meta/llama-3.3-70b-instruct-fp8-fast",
                   state_file=state_file, env_file=env_file)
text = json.dumps(row, ensure_ascii=False)
env = row["envelope"]

# --- 1. 不保存原始輸入 ---
check("沒有 user_input 欄位", "user_input" not in row)
check("原話不出現在紀錄中", "都不回訊息，Linux" not in text)
check("只留字數", row["input"]["chars"] == len(user_input))

# --- 2. 姓名 ---
for name in ("小明", "小華", "小美", "小明華", "阿傑"):
    check(f"姓名 {name} 已遮蔽", name not in text)
labels = env["data"]["parties"]
check("parties 換成代號", all(p.startswith("成員") for p in labels))
check("同一人在不同欄位用同一代號",
      env["meta"]["arguments"]["parties"] == labels and labels[0] in env["display"])
check("長名字不被切一半 (小明華)", "成員" in env["data"]["root_causes"][0]
      and "華的需求" not in env["data"]["root_causes"][0])
check("代號互不相同", len(set(labels)) == 3)
presence = row["input"]["names_in_input"]
check("小明、小華有出現在原話", presence[labels[0]] and presence[labels[1]])
check("模型編造的小美標記為沒出現在原話", presence[labels[2]] is False)
check("names_in_input 只列這次信封裡的人 (不含名單上的阿傑)", len(presence) == 3)
check("「我們」不被當成名字", "我們建議" in env["display"])
check("英文名字不會遮到 Linux", "Linux" not in text)  # 原話本來就不存
lin_env = make_envelope("meeting", "save_meeting", display="Members | Lin, Chen\nOS: Linux",
                        data={"meeting": {"members": ["Lin", "Chen"]}})
lin_row = sanitize_run(lin_env, state_file=state_file, env_file=env_file)
check("英文名字整個字比對 (Lin 遮掉、Linux 保留)",
      "Linux" in lin_row["envelope"]["display"] and "Lin," not in lin_row["envelope"]["display"])
check("Chen 也被遮蔽", "Chen" not in json.dumps(lin_row, ensure_ascii=False))

# --- 3. 金鑰 ---
check("token 已遮蔽", FAKE_TOKEN not in text)
check("account id 已遮蔽", FAKE_ACCOUNT not in text)
check("換成 [REDACTED]", "[REDACTED]" in env["warnings"][0])
check("模型名稱保留", row["model"].startswith("@cf/meta/llama"))
pattern_only = sanitize_run(make_envelope("progress", "add_task", display="key: ghp_abcdefghijklmnop1234"),
                            state_file=state_file, env_file=tmp / "missing.env")
check("沒在 .env 的 token 也會依格式遮蔽", "ghp_abcdefghijklmnop1234" not in json.dumps(pattern_only))

# --- 4. 不改到原始信封、日期與一般欄位不受影響 ---
check("原始信封沒有被修改", json.dumps(conflict, ensure_ascii=False) == original)
task_env = make_envelope("progress", "add_task",
                         data={"task": {"id": "t1", "title": "完成登入 API", "owner": "阿傑",
                                        "due": "2026-12-11", "status": "todo"}})
task_row = sanitize_run(task_env, state_file=state_file, env_file=env_file)
t = task_row["envelope"]["data"]["task"]
check("任務標題與日期保留", t["title"] == "完成登入 API" and t["due"] == "2026-12-11")
check("run_id 不被當成 token", task_row["envelope"]["run_id"] == task_env["run_id"])
check("新欄位也會遮蔽 (之後其他人加的欄位)",
      "阿傑" not in json.dumps(sanitize_run(dict(task_env, extra={"blocked_reason": "阿傑要求刪除"}),
                                           state_file=state_file, env_file=env_file), ensure_ascii=False))

# --- 5. log_run 實際寫檔 ---
log_file = tmp / "agent_runs.jsonl"
common.LOG_FILE = log_file
os.environ.pop("AGENT_RUNS_LOG", None)
common.log_run(conflict, user_input=user_input, model="m")
check("AGENT_RUNS_LOG 沒開時不寫檔", not log_file.exists())

os.environ["AGENT_RUNS_LOG"] = "1"
os.environ["CLOUDFLARE_API_TOKEN"] = FAKE_TOKEN  # 模擬 load_dotenv 後的環境變數
common.log_run(conflict, user_input=user_input, model="m")
written = log_file.read_text(encoding="utf-8")
check("有寫入一行", len(written.strip().splitlines()) == 1)
check("寫入的檔案沒有姓名", not any(n in written for n in ("小明", "小華", "小美")))
check("寫入的檔案沒有 token", FAKE_TOKEN not in written)
check("寫入的檔案沒有原話", "user_input" not in written and user_input not in written)


# --- 6. 原句 (evidence) 也不保存 ---
report = "登入 API 我已經寫完了，明天可以串接"
upd = make_envelope("progress", "update_task_status",
                    data={"task": {"id": "t1", "owner": "小明", "status": "done", "evidence": report}},
                    display=f"任務 t1 已更新\n回報原句: {report}",
                    arguments={"task": "t1", "status": "done", "evidence": report})
upd_text = json.dumps(sanitize_run(upd, user_input=report, state_file=state_file, env_file=env_file),
                      ensure_ascii=False)
check("evidence 字串只留字數", f"[原句已移除] {len(report)} 字" in upd_text)
check("display 裡的回報原句已移除", "回報原句: [原句已移除]" in upd_text)
check("update_task_status 紀錄沒有原話", report not in upd_text and "明天可以串接" not in upd_text)

said = ["小明覺得小華一直拖延 API 串接", "小華則說小明需求一直改"]
conf2 = make_envelope("conflict", "mediate_conflict",
                      data={"parties": ["小明", "小華"], "issue_summary": "雙方對分工有爭議", "evidence": said},
                      display="依據原句：\n" + "\n".join(f"  「{e}」" for e in said),
                      arguments={"parties": ["小明", "小華"], "evidence": said})
conf2_row = sanitize_run(conf2, user_input="；".join(said), state_file=state_file, env_file=env_file)
conf2_text = json.dumps(conf2_row, ensure_ascii=False)
check("衝突 evidence 清單維持 list", isinstance(conf2_row["envelope"]["data"]["evidence"], list)
      and len(conf2_row["envelope"]["data"]["evidence"]) == 2)
check("衝突紀錄沒有原句", not any(e in conf2_text for e in said) and "拖延 API 串接" not in conf2_text)
check("模型寫的摘要保留", "雙方對分工有爭議" in conf2_text)
check("names_in_input 仍可判斷", conf2_row["input"]["names_in_input"] == {"成員1": True, "成員2": True})

loose = make_envelope("progress", "add_task", data={"task": {"title": "簡報", "evidence": "要交簡報"}},
                      display="任務已新增\n標題: 簡報")
loose_text = json.dumps(sanitize_run(loose, user_input="小美下週五前要交簡報喔",
                                     state_file=state_file, env_file=env_file), ensure_ascii=False)
check("模型改寫過的 evidence 也移除", "要交簡報" not in loose_text)
check("短字串不誤刪 (標題保留)", "標題: 簡報" in loose_text)

print(f"通過 {passed}，失敗 {failed}")
raise SystemExit(1 if failed else 0)
