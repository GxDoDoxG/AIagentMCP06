"""Run the classroom demos against one pure JSON-RPC 2.0 MCP server (Student Lab)."""

import argparse
import asyncio
import json
import os
from pathlib import Path
import sys
from typing import Any

from dotenv import load_dotenv
from langchain_core.documents import Document
from langchain_core.prompts import ChatPromptTemplate
from langchain_core.tools import StructuredTool, ToolException
from langchain_openai import ChatOpenAI
from sklearn.feature_extraction.text import TfidfVectorizer

SERVER_PATH = Path(__file__).with_name("chapter12_server_student.py")
ROOM_RULES_URI = "library://rules/rooms"


# ---------------------------------------------------------------------------
# 1. Pure JSON-RPC 2.0 Async STDIO Client (Matches Chapter 8-9 Style)
# ---------------------------------------------------------------------------
class AsyncMCPClient:
    def __init__(self, server_script: Path):
        self.server_script = server_script
        self.process: asyncio.subprocess.Process | None = None
        self._req_id = 0
        self._pending: dict[int, asyncio.Future] = {}
        self._reader_task: asyncio.Task | None = None
        self.protocol_version = "unknown"

    async def __aenter__(self) -> "AsyncMCPClient":
        env = os.environ.copy()
        env["PYTHONIOENCODING"] = "utf-8"
        self.process = await asyncio.create_subprocess_exec(
            sys.executable,
            str(self.server_script),
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=None,
            env=env,
        )
        self._reader_task = asyncio.create_task(self._read_stdout_loop())
        init_res = await self.send_request("initialize", {"protocolVersion": "2026-07-28"})
        self.protocol_version = init_res.get("protocolVersion", "unknown")
        return self

    async def __aexit__(self, exc_type, exc, tb) -> None:
        if self.process and self.process.stdin:
            try:
                self.process.stdin.close()
            except Exception:
                pass
        if self._reader_task:
            self._reader_task.cancel()
            try:
                await self._reader_task
            except asyncio.CancelledError:
                pass
        if self.process:
            if self.process.returncode is None:
                self.process.terminate()
                try:
                    await asyncio.wait_for(self.process.wait(), timeout=1.0)
                except asyncio.TimeoutError:
                    self.process.kill()
                    await self.process.wait()
            transport = getattr(self.process, "_transport", None)
            if transport is not None:
                transport.close()
            await asyncio.sleep(0.05)

    async def _read_stdout_loop(self) -> None:
        assert self.process and self.process.stdout
        while True:
            line = await self.process.stdout.readline()
            if not line:
                break
            msg = json.loads(line.decode("utf-8").strip())
            req_id = msg.get("id")
            if req_id in self._pending:
                future = self._pending.pop(req_id)
                if not future.done():
                    future.set_result(msg)

    async def send_request(self, method: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        assert self.process and self.process.stdin
        self._req_id += 1
        req_id = self._req_id
        payload = {"jsonrpc": "2.0", "id": req_id, "method": method, "params": params or {}}

        loop = asyncio.get_running_loop()
        future = loop.create_future()
        self._pending[req_id] = future

        self.process.stdin.write((json.dumps(payload, ensure_ascii=False) + "\n").encode("utf-8"))
        await self.process.stdin.drain()

        response = await future
        if "error" in response:
            raise ToolException(response["error"].get("message", "Unknown MCP error"))
        return response.get("result", {})


# ---------------------------------------------------------------------------
# 2. Lesson 1: MCP as a Document Store (resources/list + resources/read + TF-IDF)
# ---------------------------------------------------------------------------
async def read_text(client: AsyncMCPClient, uri: str) -> str:
    result = await client.send_request("resources/read", {"uri": uri})
    return "\n".join(item.get("text", "") for item in result.get("contents", []))


async def demo_resources(client: AsyncMCPClient, question: str) -> None:
    listed = await client.send_request("resources/list")
    documents = []
    # -----------------------------------------------------------------------
    # TODO 2 (Lesson 1): Loop over the resource list returned in `listed`.
    # Clue: Check `chapter12_server_student.py` under `method == "resources/list"`
    #       to see the dictionary key name (`listed.get("...", [])`).
    # -----------------------------------------------------------------------
    for resource in listed.get("resources", []):
        uri = resource["uri"]
        print(f"[resources/list] {uri}")
        text = await read_text(client, uri)
        documents.append(Document(page_content=text, metadata={"uri": uri}))

    vectorizer = TfidfVectorizer(stop_words="english")
    matrix = vectorizer.fit_transform([doc.page_content for doc in documents])
    query = vectorizer.transform([question])
    hits = (matrix @ query.T).toarray().ravel()
    best = int(hits.argmax())

    print(f"Question: {question}")
    if hits[best] <= 0:
        print("No matching document.")
        return
    doc = documents[best]
    print(f"[Evidence candidate] {doc.page_content}")
    print(f"[Source] {doc.metadata['uri']}")


# ---------------------------------------------------------------------------
# 3. Lesson 2: MCP Tools as LangChain StructuredTools (tools/list + tools/call)
# ---------------------------------------------------------------------------
async def discover_tools(client: AsyncMCPClient) -> dict[str, StructuredTool]:
    listed = await client.send_request("tools/list")
    wrappers = {}
    for definition in listed.get("tools", []):
        name = definition["name"]
        schema = definition["inputSchema"]
        print(f"[tools/list] {name}: {schema}")

        def make_call(tool_name: str):
            async def call(**arguments):
                # -----------------------------------------------------------
                # TODO 4 (Lesson 2): Send a JSON-RPC "tools/call" request to
                #       the MCP server with `name` and `arguments`.
                # Clue 1: Imitate `read_text()` using `await client.send_request(...)`.
                # Clue 2: Check `method == "tools/call"` in `chapter12_server_student.py`
                #         for the expected `params` keys (`"name"` and `"arguments"`).
                # -----------------------------------------------------------
                result = await client.send_request(
                    "tools/call", {"name": tool_name, "arguments": arguments}
                )
                text = "\n".join(item.get("text", "") for item in result.get("content", []))
                if result.get("isError"):
                    raise ToolException(text or f"{tool_name} failed.")
                return text

            return call

        wrappers[name] = StructuredTool.from_function(
            name=name,
            description=definition.get("description", name),
            args_schema=schema,
            coroutine=make_call(name),
        )
    return wrappers


async def demo_tools(client: AsyncMCPClient) -> None:
    tools = await discover_tools(client)
    print("[tools/call] check_room: room=B, hour=14")
    print(await tools["check_room"].ainvoke({"room": "B", "hour": 14}))

    print('[tools/call] check_room: room=B, hour="two"')
    try:
        await tools["check_room"].ainvoke({"room": "B", "hour": "two"})
    except ToolException as error:
        print(f"[Invalid input] {error}")
    else:
        raise RuntimeError("Expected the server to reject the string hour.")


# ---------------------------------------------------------------------------
# 4. Lesson 3: Thread Memory + Parallel Execution + Optional Cloudflare LLM
# ---------------------------------------------------------------------------
async def orchestrator(client: AsyncMCPClient, room: str, use_model: bool) -> None:
    tools = await discover_tools(client)
    thread = "demo-thread"
    memory = {thread: {"room": room}}
    print(f'Turn 1: "I want Room {room}."')
    print('Turn 2: "Can I use it for two hours starting at 2 p.m.?"')

    # -----------------------------------------------------------------------
    # TODO 5 (Lesson 3): Load the saved room name from `memory` for `thread`.
    # Clue: Look at the nested dictionary defined 3 lines above.
    # -----------------------------------------------------------------------
    remembered_room = memory[thread]["room"]
    print(f"[Memory] {thread}: room={remembered_room}")

    # -----------------------------------------------------------------------
    # TODO 6 (Lesson 3): Fetch `rules` and `status` in parallel.
    # Clue: Use `await asyncio.gather(...)` to call:
    #       1) `read_text(client, ROOM_RULES_URI)`
    #       2) `tools["check_room"].ainvoke({"room": remembered_room, "hour": 14})`
    # -----------------------------------------------------------------------
    rules, status = await asyncio.gather(
        read_text(client, ROOM_RULES_URI),
        tools["check_room"].ainvoke({"room": remembered_room, "hour": 14}),
    )

    print(f"[Source] {ROOM_RULES_URI}: {rules}")
    print(f"[Tool result] {status}")
    print("Answer: the rules allow two hours.")
    print("The tool checks only the start time. A free start does not confirm both hours.")

    if use_model:
        await model_summary(rules, status)


async def model_summary(rules: str, status: str) -> None:
    load_dotenv(Path(__file__).with_name(".env"))
    account = os.getenv("CLOUDFLARE_ACCOUNT_ID")
    token = os.getenv("CLOUDFLARE_API_TOKEN")
    if not account or not token:
        raise ValueError("Set CLOUDFLARE_ACCOUNT_ID and CLOUDFLARE_API_TOKEN in .env.")

    model = ChatOpenAI(
        base_url=f"https://api.cloudflare.com/client/v4/accounts/{account}/ai/v1",
        api_key=token,
        model=os.getenv("CLOUDFLARE_MODEL", "@cf/meta/llama-3.3-70b-instruct-fp8-fast"),
        timeout=30,
        max_retries=0,
    )
    prompt = ChatPromptTemplate.from_messages([
        ("system", "Use only the evidence. Write two short sentences in easy English. "
         "Give the rule and explain what the tool confirms at the start time. "
         "Never confirm a full two-hour slot from a single time check."),
        ("human", "Rule ({uri}): {rules}\nTool result: {status}"),
    ])
    answer = await (prompt | model).ainvoke(
        {"uri": ROOM_RULES_URI, "rules": rules, "status": status}
    )
    print(f"[Model summary] {answer.content}")


async def main(args: argparse.Namespace) -> None:
    async with AsyncMCPClient(SERVER_PATH) as client:
        print(f"[MCP protocol] {client.protocol_version}")
        if args.lesson == "resources":
            await demo_resources(client, args.question)
        elif args.lesson == "tools":
            await demo_tools(client)
        else:
            await orchestrator(client, args.room, args.llm)


if __name__ == "__main__":
    if sys.platform == "win32":
        sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("lesson", choices=("resources", "tools", "workflow"))
    parser.add_argument("--question", default="Can I borrow a book for 30 days?")
    parser.add_argument("--room", choices=("A", "B"), default="B")
    parser.add_argument("--llm", action="store_true", help="Add a Cloudflare model summary.")
    args = parser.parse_args()
    if args.llm and args.lesson != "workflow":
        parser.error("--llm is available with workflow.")
    asyncio.run(main(args))