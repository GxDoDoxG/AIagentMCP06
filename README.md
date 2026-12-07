# AIagentMCP06：專題小組協作多 Agent 系統 (System 2)

基於官方 MCP SDK 與 Cloudflare Workers AI 的小組協作助理，整合四個 MCP Agent，並統一採用 `common.py` 共通信封格式與 `project_state.json` 狀態檔。

## 核心檔案說明

| 模組 | Server | Client | 工具 (Tools) |
|---|---|---|---|
| 整合入口 | 同時啟動以下 4 個 Server | `team_client.py` | 全部工具自動掛載 |
| 任務指派 (`assign`) | `assign_server.py` | `assign_client.py` | `assign_tasks`, `suggest_assignments`, `get_team_and_tasks`, `upsert_member` |
| 進度追蹤 (`progress`) | `progress_server.py` | `progress_client.py` | `add_task`, `update_task_status`, `get_progress_report` |
| 衝突調解 (`conflict`) | `conflict_server.py` | `conflict_client.py` | `mediate_conflict` |
| 會議記錄 (`meeting`) | `mcp_server.py` | `mcp_client.py` | `save_meeting` |
| 共用模組 | `common.py` | — | 共通信封、環境載入、格式驗證與執行紀錄 |
| 呼叫前檢查 | `precheck.py` | `test_precheck.py` | 相對日期換算、人名地點日期比對、缺漏時請使用者補充 |
| 寫入保護 | `write_guard.py` | `test_write_guard.py` | 提示注入阻擋、寫入意圖比對與寫檔前確認 |
| 執行後檢查 | `postcheck.py` | `test_postcheck.sample.py` | 依回傳狀態如實回報、檢查衝突分析是否把單方說法當事實 |
| 紀錄與隱私 | `privacy.py` | `test_privacy.py` | 執行紀錄不存原話、遮蔽組員姓名與金鑰 |

## 環境安裝與設定

1. **安裝依賴套件**
   ```bash
   pip install -r requirements.txt
   ```

2. **設定環境變數**
   複製 `.env.example` 為 `.env`（可放在專案根目錄或上層目錄）並填入 Cloudflare 憑證：
   - `CLOUDFLARE_ACCOUNT_ID`
   - `CLOUDFLARE_API_TOKEN`
   - 選填：`AGENT_RUNS_LOG=1`（啟用寫入 `agent_runs.jsonl`）、`PROGRESS_TODAY=YYYY-MM-DD`（測試用固定日期）

3. **初始化專案狀態檔**
   複製範例檔建立 `project_state.json`：
   ```powershell
   Copy-Item project_state.sample.json project_state.json
   ```

## 執行方式

- 啟動四合一整合助理：
  ```bash
  python team_client.py
  ```
- 單獨啟動各 Agent：
  ```bash
  python assign_client.py
  python progress_client.py
  python conflict_client.py
  python mcp_client.py
  ```
- 執行測試 (不會呼叫模型，也不會連 MCP Server)：
  ```bash
  python test_precheck.py
  python test_write_guard.py
  python test_postcheck.sample.py
  python test_privacy.py
  ```

## 每次輸入的處理順序 (team_client.py)

1. `write_guard.check_user_input`：呼叫模型前檢查提示注入
2. `precheck.date_hint`：用 Python 換算原話裡的相對日期，放進 prompt
3. 模型選擇 tool 並填入參數
4. `precheck.run_precheck`：比對人名、地點、日期與原話，不符或缺漏時請使用者補充
5. `write_guard.guard_tool_call`：寫入保護
6. 呼叫 MCP tool
7. `postcheck.run_postcheck`：執行後檢查
8. `common.log_run`：執行紀錄，寫入前經 `privacy.py` 去識別化

## 呼叫前檢查

模型選好 tool、填好參數後，`precheck.py` 會在呼叫 tool 前檢查：

- **相對日期**：「明天」「下週五」「3 天後」「月底」「12/10」等說法由 Python 換算，先放進 prompt 讓模型照抄，呼叫 tool 前再比對一次。一週從週一開始，「下週五」為下一個日曆週的週五。
- **人名與地點**：模型填的值必須出現在原話中。`assign_tasks`、`suggest_assignments` 另外接受 `project_state.json` 成員名單裡的名字。填成「我」「我們」時會追問真實姓名。
- **必填欄位**：會議開始時間、地點、成員，以及任務負責人、期限，原話沒提到就會追問。

資料不符時會顯示換算結果，按 Enter 採用建議值或輸入正確值；輸入「取消」則這次不呼叫 tool。執行紀錄只記錄哪個欄位出了什麼問題，不記錄原話與人名。

## 寫入保護與提示注入防護

所有會修改 `project_state.json` 或 `meetings.json` 的工具（`assign_tasks`、`upsert_member`、`add_task`、`update_task_status`、`save_meeting`）均受 `write_guard.py` 保護：
1. **提示注入攔截**：呼叫 LLM 前與寫檔前雙重檢查中英文提示注入指令（如忽略規則、角色劫持、強制欄位操作與間接注入），偵測到即直接阻擋。
2. **寫入意圖比對與人工確認**：寫檔前會檢查原話是否真的提出修改要求，並印出變更摘要，必須由使用者明確輸入 `y` / `確認` 才會真正寫入檔案（可設 `WRITE_GUARD_MODE=strict` 在有意圖提醒時直接阻擋）。

## 執行紀錄與隱私

執行紀錄預設不開。要寫 Verification Log 時，在 `.env` 設定 `AGENT_RUNS_LOG=1`，結果會寫進 `agent_runs.jsonl`。寫入前，`common.log_run()` 會先交給 `privacy.py` 處理：

- **不保存原始輸入**：使用者原話只留字數 (`input.chars`)。模型抄下的原句 (`evidence` 欄位) 也只留字數，`display` 等其他欄位裡出現原話或原句的地方換成 `[原句已移除]`。4 個字以下的片段不做全文取代，避免誤刪任務標題這類短字串。
- **遮蔽組員姓名**：換成「成員1、成員2…」，同一筆紀錄內同一人用同一個代號。名單來自 `project_state.json`，以及信封裡 `parties`、`members`、`owner`、`name` 這類欄位。
- **保留查幻覺需要的資訊**：`input.names_in_input` 記錄這次出現的每個人有沒有出現在使用者原話裡。
- **遮蔽金鑰**：`.env` 與環境變數裡名稱含 `KEY`、`TOKEN`、`SECRET`、`PASSWORD` 的值，以及看起來像 token 的字串，都換成 `[REDACTED]`。

限制：只認得上面列出的名單。模型在摘要裡寫了不在名單、也不在姓名欄位裡的人，這個名字不會被遮蔽。

`.env`、執行紀錄、`project_state.json`、`meetings.json` 都已加入 `.gitignore`。
