# AIagentMCP06
## 執行紀錄與隱私

執行紀錄預設不開。要寫 Verification Log 時，在 `.env` 設定 `AGENT_RUNS_LOG=1`，結果會寫進 `agent_runs.jsonl`。

寫入前，`common.log_run()` 會先交給 `privacy.py` 處理：

- **不保存原始輸入**：使用者原話只留字數 (`input.chars`)。
- **遮蔽組員姓名**：換成「成員1、成員2…」，同一筆紀錄內同一人用同一個代號。名單來自 `project_state.json`，以及信封裡 `parties`、`members`、`owner`、`name` 這類欄位。
- **保留查幻覺需要的資訊**：`input.names_in_input` 記錄這次出現的每個人「有沒有在使用者原話裡」。`false` 代表原話沒提到這個人：如果是衝突調解或記錄會議，通常是模型編造；如果是進度報告，則是從任務資料帶出來的，屬於正常情況。
- **遮蔽金鑰**：`.env` 與環境變數裡名稱含 `KEY`、`TOKEN`、`SECRET`、`PASSWORD` 的值，以及看起來像 token 的字串，都換成 `[REDACTED]`。

整份信封會遞迴處理，之後新增的欄位也會自動遮蔽。

限制：只認得上面列出的名單。如果模型在摘要裡寫了一個不在名單、也不在姓名欄位裡的人，這個名字不會被遮蔽。

`.env`、執行紀錄、`project_state.json`、`meetings.json` 都已加入 `.gitignore`，不會被上傳。第一次使用時把 `.env.example` 複製成 `.env` 再填入金鑰。

測試：`python test_privacy.py`
