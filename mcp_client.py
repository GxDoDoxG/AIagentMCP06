"""
Meeting Notes MCP Client - Step 1 (minimal version)

1. Starts mcp_server.py as a subprocess and does the MCP handshake
2. Gets the tool list from the server and hands it to the LLM (Cloudflare Workers AI)
3. For each line you type, the LLM decides:
     - It's a meeting to record -> it calls save_meeting, and we print the table the server returns
     - Anything else            -> no tool call, and we reply "this feature is not available yet"
"""
import itertools
import json
import os
import subprocess
import sys
from datetime import datetime

from dotenv import load_dotenv
from openai import OpenAI

# ===== 1. Settings =====
load_dotenv()
ACCOUNT_ID = os.getenv("CLOUDFLARE_ACCOUNT_ID")
API_TOKEN = os.getenv("CLOUDFLARE_API_TOKEN")
if not ACCOUNT_ID or not API_TOKEN:
    raise ValueError("CLOUDFLARE_ACCOUNT_ID or CLOUDFLARE_API_TOKEN not found in .env!")

llm = OpenAI(
    base_url=f"https://api.cloudflare.com/client/v4/accounts/{ACCOUNT_ID}/ai/v1",
    api_key=API_TOKEN,
)
MODEL_NAME = "@cf/meta/llama-3.3-70b-instruct-fp8-fast"

NOT_SUPPORTED = "Sorry, this feature is not available yet. For now I can only record meetings."

now = datetime.now()
SYSTEM_PROMPT = (
    f"You are a meeting notes assistant. It is now {now:%Y-%m-%d %H:%M} ({now:%A}).\n"
    "If the user's message describes a meeting that should be recorded, call save_meeting:\n"
    "- Extract the outline, start time, end time, location, and members.\n"
    "- Copy names, places, and topics exactly as the user wrote them, in the same language. "
    "Do not translate or rewrite them.\n"
    '- If something is not mentioned, use "nothing". Do not guess.\n'
    '- Convert relative times like "tomorrow at 3 PM" into YYYY-MM-DD HH:MM based on the current date.\n'
    "If the message is not about recording a meeting, do not call any tool."
)


# ===== 2. Talking to the MCP server =====
class MCPServer:
    """Starts mcp_server.py and exchanges one-line JSON-RPC messages with it"""

    def __init__(self, path: str):
        self.process = subprocess.Popen(
            [sys.executable, path],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            text=True,
            encoding="utf-8",
        )
        self.ids = itertools.count(1)  # Every request needs its own id: 1, 2, 3, ...

    def send(self, message: dict):
        self.process.stdin.write(json.dumps(message) + "\n")  # One message per line
        self.process.stdin.flush()

    def request(self, method: str, params: dict = None) -> dict:
        """Send a request and wait for the server's one-line reply"""
        self.send({"jsonrpc": "2.0", "id": next(self.ids), "method": method, "params": params or {}})
        line = self.process.stdout.readline()
        if not line:
            raise RuntimeError("MCP server did not respond; it may have crashed (see the error above)")
        response = json.loads(line)
        if "error" in response:
            raise RuntimeError(f"MCP error: {response['error']['message']}")
        return response["result"]

    def close(self):
        self.process.terminate()


# ===== 3. Handling one line of input =====
def handle_input(server: MCPServer, tools: list, user_input: str):
    messages = [  # Every line is handled on its own, so details from earlier meetings can't leak in
        {"role": "system", "content": SYSTEM_PROMPT},
        {"role": "user", "content": user_input},
    ]
    response = llm.chat.completions.create(
        model=MODEL_NAME,
        messages=messages,
        tools=tools,
        tool_choice="auto",  # "auto": the LLM decides by itself whether to call a tool
    )
    msg = response.choices[0].message

    if not msg.tool_calls:  # The LLM decided this isn't a meeting to record
        print(f"\nAssistant: {NOT_SUPPORTED}")
        return

    for tc in msg.tool_calls:
        args = tc.function.arguments
        if isinstance(args, str):  # Usually a JSON string, but some providers send a dict
            args = json.loads(args)
        print(f"  [AI called] {tc.function.name} {args}")
        result = server.request("tools/call", {"name": tc.function.name, "arguments": args})
        print("\n" + result["content"][0]["text"])  # The table the server built


# ===== 4. Main program =====
def main():
    server_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "mcp_server.py")
    server = MCPServer(server_path)

    try:
        # MCP handshake: initialize -> initialized notification -> tools/list
        server.request("initialize", {
            "protocolVersion": "2025-06-18",
            "capabilities": {},
            "clientInfo": {"name": "meeting-client", "version": "0.1.0"},
        })
        server.send({"jsonrpc": "2.0", "method": "notifications/initialized"})
        mcp_tools = server.request("tools/list")["tools"]

        # MCP tool schema -> OpenAI function-calling format
        tools = [
            {
                "type": "function",
                "function": {
                    "name": t["name"],
                    "description": t["description"],
                    "parameters": t["inputSchema"],
                },
            }
            for t in mcp_tools
        ]

        print("Meeting notes assistant started. Type exit to quit.")
        print("Example: Tomorrow 3 to 5 PM in the library, Chen, Lin and I will discuss the midterm project")

        while True:
            try:
                user_input = input("\nYou: ").strip()
            except (EOFError, KeyboardInterrupt):
                break
            if user_input.lower() in ("exit", "quit"):
                break
            if not user_input:
                continue
            try:
                handle_input(server, tools, user_input)
            except Exception as e:  # Network errors, wrong API token, etc.
                print(f"\n[Error] {e}")
    finally:
        server.close()
        print("\nGoodbye!")


if __name__ == "__main__":
    main()