# AIagentMCP06 — 專題小組協作多 Agent 系統 (System 1)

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
| 寫入保護 | `write_guard.py` | `test_write_guard.py` | 提示注入阻擋、寫入意圖比對與寫檔前確認 |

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
- 執行寫入保護與提示注入測試：
  ```bash
  python test_write_guard.py
  ```

## 寫入保護與提示注入防護

所有會修改 `project_state.json` 或 `meetings.json` 的工具（`assign_tasks`、`upsert_member`、`add_task`、`update_task_status`、`save_meeting`）均受 `write_guard.py` 保護：
1. **提示注入攔截**：呼叫 LLM 前與寫檔前雙重檢查中英文提示注入指令（如忽略規則、角色劫持、強制欄位操作與間接注入），偵測到即直接阻擋。
2. **寫入意圖比對與人工確認**：寫檔前會檢查原話是否真的提出修改要求，並印出變更摘要，必須由使用者明確輸入 `y` / `確認` 才會真正寫入檔案（可設 `WRITE_GUARD_MODE=strict` 在有意圖提醒時直接阻擋）。
