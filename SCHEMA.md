# 共通輸出格式 v1.0

適用於四個 Agent：meeting / assign / progress / conflict。
配套檔案：`common.py`（放在 mcp_server.py 同一個資料夾）。

## 1. 運作方式

每個 MCP tool 回傳的 `content[0].text` 放一份「信封」JSON 字串。
Client 用 `parse_envelope()` 解析，印出 `display`（給人看的表格或文字），再用 `log_run()` 存檔。

```
使用者輸入 -> Client LLM 決定呼叫 tool -> Server 執行並回傳信封 -> Client 印出 display、存 log
```

## 2. 信封欄位

| 欄位 | 說明 |
|---|---|
| agent | `meeting` / `assign` / `progress` / `conflict` |
| tool | 被呼叫的 tool 名稱，例如 `save_meeting` |
| schema_version | 固定 `"1.0"` |
| run_id | 自動產生，每次執行唯一 |
| status | `ok` / `error` / `needs_clarification` |
| input_summary | 這次輸入的一句話描述 |
| display | 給人看的文字（原本的表格放這裡） |
| data | 各 Agent 自己的結構化結果（見第 5 節） |
| warnings | 提醒事項，list of str |
| meta.arguments | LLM 傳進 tool 的原始參數（查幻覺時對照使用者原話） |

## 3. 共用規則

- 沒提到的欄位一律 `null`（members 沒人則為 `[]`）。meetings.json 內原本的 `"nothing"` 維持不變，轉換交給 `normalize_meeting()`。
- 日期 `YYYY-MM-DD`，時間 `YYYY-MM-DD HH:MM`。
- 人員一律用姓名字串，`owner`、`members` 都對應 member 的 `name`。
- 重要結論附 `evidence`：輸入中支持該結論的原句。

## 4. 共用物件

**member**
```json
{ "name": "小明", "skills": ["後端", "簡報"], "available_hours_per_week": 10 }
```

**task**
```json
{
  "id": "t1",
  "title": "完成登入 API",
  "owner": "小明",
  "due": "2026-11-10",
  "status": "todo",
  "priority": "high",
  "meeting_id": 1,
  "evidence": "原句",
  "updated_at": "2026-11-01"
}
```
- `updated_at`：最後一次新增或更新的日期，進度追蹤用它計算「幾天未更新」。
- `status`：`todo` / `in_progress` / `done` / `blocked`
- `priority`：`high` / `medium` / `low`，可為 `null`
- `owner`、`due`、`meeting_id` 沒有就填 `null`

**共用檔案 `project_state.json`**（會議資料維持在原本的 `meetings.json`）
```json
{ "members": [], "tasks": [] }
```

## 5. 各 Agent 的 data

**meeting（對應目前 save_meeting 的欄位，已定案）**
```json
{
  "meeting": {
    "id": 1,
    "outline": "midterm project",
    "start_time": "2026-10-31 15:00",
    "end_time": "2026-10-31 17:00",
    "location": "library",
    "members": ["Chen", "Lin", "I"]
  }
}
```

**assign（草案）**
```json
{
  "assignments": [
    { "task_id": "t1", "owner": "小明", "reason": "具備後端技能且本週負載較低", "workload_after_hours": 8 }
  ],
  "unassigned": [ { "task_id": "t5", "reason": "無人具備所需技能" } ]
}
```

**progress（已實作，get_progress_report 的 data；add_task、update_task_status 的 data 為 `{"task": {...}}`）**
```json
{
  "today": "2026-11-02",
  "scope": "全組",
  "overall_progress_pct": 17,
  "counts": { "todo": 4, "in_progress": 1, "done": 1, "blocked": 0 },
  "task_updates": [
    {
      "task_id": "t1", "title": "完成登入 API", "owner": "小明", "due": "2026-11-05",
      "status": "in_progress", "days_to_due": 3, "days_since_update": 1,
      "evidence": "組員回報原句"
    }
  ],
  "summary": "由 Client 的 LLM 依上面資料寫成的進度摘要（Client 寫入 log 前補上）"
}
```
- `overall_progress_pct` = 已完成任務數 / 總任務數。
- System 1 不產生結構化的 `risks`，風險由 LLM 在摘要中自行判斷；System 2 改成規則加驗證 Agent 後再補上。

**conflict（草案）**
```json
{
  "parties": ["小明", "小華"],
  "issue_summary": "爭議重點",
  "root_causes": ["原因 1"],
  "suggestions": [ { "action": "建議做法", "rationale": "理由" } ],
  "escalate_to_teacher": false
}
```

## 6. 會議記錄只需要改的地方

**mcp_server.py**
```python
from common import make_envelope, to_mcp_result, normalize_meeting

def save_meeting(args: dict) -> dict:          # 改成回傳 meeting dict
    meetings = load_meetings()
    meeting = {"id": len(meetings) + 1}
    for field in FIELDS:
        meeting[field] = clean(args.get(field))
    meetings.append(meeting)
    save_meetings(meetings)
    return meeting

# handle_request 內
elif method == "tools/call" and params.get("name") == "save_meeting":
    args = params.get("arguments") or {}
    meeting = save_meeting(args)
    env = make_envelope("meeting", "save_meeting",
                        data={"meeting": normalize_meeting(meeting)},
                        display=format_table(meeting),
                        input_summary=f"會議 #{meeting['id']}",
                        arguments=args)
    result = to_mcp_result(env)
```

**mcp_client.py**（`handle_input` 內，取代 `print("\n" + result["content"][0]["text"])`）
```python
from common import parse_envelope, log_run

env = parse_envelope(result)
print("\n" + env["display"])
log_run(env, user_input=user_input, model=MODEL_NAME)
```

## 7. System 1 的原則

不為了讓輸出漂亮而加驗證或重試，讓 AI 的缺陷自然出現。
`common.py` 內的 `check_envelope()`、`check_task()` 只回報格式問題，不修正；發現的問題直接記進 Verification Log。
