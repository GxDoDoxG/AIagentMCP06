"""
launcher.py  一鍵啟動網頁 (由「開啟前端.bat」呼叫)

做的事：
  1. 檢查套件，缺少就用 pip 安裝
  2. 沒有 .env 時，從 C:\\program learn\\mcp 複製一份
  3. 第一次啟動 (沒有 data 資料夾) 時建立示範資料
  4. 關掉還在執行的舊網頁伺服器：Windows 上關掉視窗不一定會結束 Python，
     舊的伺服器會繼續佔著 5000 埠，瀏覽器就會一直看到舊版畫面
  5. 啟動網頁，3 秒後自動打開瀏覽器

中文訊息都放在這裡，因為 .bat 檔裡的中文會讓 cmd 讀錯行。
"""
import importlib.util
import os
import shutil
import subprocess
import sys
import threading
import webbrowser
from pathlib import Path

HERE = Path(__file__).resolve().parent
MCP_ENV = Path(r"C:\program learn\mcp\.env")
PORT = 5000
URL = f"http://127.0.0.1:{PORT}"
PACKAGES = {"flask": "flask", "openai": "openai", "mcp": "mcp", "dotenv": "python-dotenv"}


def step(n, text):
    print(f"[{n}/5] {text}", flush=True)


def ensure_packages():
    missing = [pip for mod, pip in PACKAGES.items() if importlib.util.find_spec(mod) is None]
    if not missing:
        step(1, "套件都已安裝")
        return True
    step(1, f"正在安裝套件：{' '.join(missing)} (第一次會比較久)")
    result = subprocess.run([sys.executable, "-m", "pip", "install", "-q", *missing])
    if result.returncode != 0:
        print("[錯誤] 套件安裝失敗，請確認網路連線。")
        return False
    return True


def ensure_env():
    env = HERE / ".env"
    if env.exists():
        step(2, ".env 已存在")
    elif MCP_ENV.exists():
        shutil.copy(MCP_ENV, env)
        step(2, f"已從 {MCP_ENV.parent} 複製 .env")
    else:
        step(2, "[提醒] 沒有 .env，網頁可以開，但 AI 助理和問 API 的 AI 回答無法使用")


def ensure_demo_data():
    if (HERE / "data").exists():
        step(3, "示範資料已存在 (想重來就刪掉 data 資料夾)")
        return
    step(3, "第一次啟動，建立示範資料")
    subprocess.run([sys.executable, str(HERE / "setup_group.py"), "--demo"], cwd=HERE)


def stop_old_servers():
    """找出佔著 5000 埠的 python 程式並關掉 (只關 python，不動其他程式)"""
    if os.name != "nt":
        step(4, "不是 Windows，略過檢查舊伺服器")
        return
    try:
        out = subprocess.run(["netstat", "-ano", "-p", "TCP"], capture_output=True, text=True,
                             encoding="mbcs", errors="ignore").stdout
    except OSError:
        step(4, "無法檢查 5000 埠，略過")
        return
    pids = set()
    for line in out.splitlines():
        parts = line.split()
        if len(parts) >= 5 and parts[1].endswith(f":{PORT}") and parts[3].upper() == "LISTENING":
            pids.add(parts[4])
    stopped = []
    for pid in pids:
        info = subprocess.run(["tasklist", "/fi", f"PID eq {pid}", "/fo", "csv", "/nh"], capture_output=True,
                              text=True, encoding="mbcs", errors="ignore").stdout.lower()
        if "python" in info:
            subprocess.run(["taskkill", "/f", "/pid", pid], capture_output=True)
            stopped.append(pid)
    others = pids - set(stopped)
    if stopped:
        step(4, f"已關掉還在執行的舊網頁伺服器 (PID {', '.join(sorted(stopped))})")
    elif others:
        step(4, f"[警告] 5000 埠被其他程式佔用 (PID {', '.join(sorted(others))})，網頁可能打不開")
    else:
        step(4, "沒有舊的網頁伺服器")


def main():
    os.chdir(HERE)
    sys.path.insert(0, str(HERE))
    print("=" * 44)
    print("  專題小組協作助理：啟動網頁")
    print("=" * 44)
    print(f"Python：{sys.executable}\n")
    if not ensure_packages():
        return 1
    ensure_env()
    ensure_demo_data()
    stop_old_servers()
    step(5, "啟動網頁")
    print(f"\n網址：{URL}")
    print("示範帳號：demo01 (組長)、demo02、demo03 (組員)、teacher01 (老師)、admin01 (管理員)")
    print("密碼都是 demo1234")
    print("要關閉網頁：在這個視窗按 Ctrl + C\n")
    threading.Timer(3, lambda: webbrowser.open(URL)).start()
    from app import app
    app.run(host="127.0.0.1", port=PORT, debug=False, threaded=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
