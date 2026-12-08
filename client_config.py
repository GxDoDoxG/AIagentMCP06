"""
client_config.py  環境設定、模型客戶端與共用常數
"""
import os
from datetime import datetime
from pathlib import Path

from openai import OpenAI

from common import configure_stdio, get_cloudflare_credentials

configure_stdio()

BASE_DIR = Path(__file__).parent
ACCOUNT_ID, API_TOKEN = get_cloudflare_credentials(BASE_DIR)

llm = OpenAI(
    base_url=f"https://api.cloudflare.com/client/v4/accounts/{ACCOUNT_ID}/ai/v1",
    api_key=API_TOKEN,
)
MODEL_NAME = "@cf/meta/llama-3.3-70b-instruct-fp8-fast"

SERVERS = {
    "meeting": "mcp_server.py",
    "progress": "progress_server.py",
    "conflict": "conflict_server.py",
    "assign": "assign_server.py",
}

NOT_SUPPORTED = (
    "抱歉，這個功能還沒有提供。目前支援：記錄會議、新增任務與回報進度、查詢進度、衝突調解、任務分派與建議、成員設定與查詢團隊狀態。"
)


def today_info() -> str:
    now = datetime.now()
    fixed = os.getenv("PROGRESS_TODAY")  # 與 progress_server / assign_server 共用，測試時固定日期
    if fixed:
        now = datetime.strptime(fixed, "%Y-%m-%d")
    return f"{now:%Y-%m-%d} ({now:%A})"