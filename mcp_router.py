"""
mcp_router.py  MCP Server 連線管理與工具路由表建立
"""
import sys
from contextlib import AsyncExitStack

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from client_config import BASE_DIR, SERVERS


async def connect_mcp_servers(
    stack: AsyncExitStack,
) -> tuple[dict[str, ClientSession], list[dict], bool]:
    routes: dict[str, ClientSession] = {}
    llm_tools: list[dict] = []

    for agent, filename in SERVERS.items():
        path = BASE_DIR / filename
        if not path.exists():
            print(f"[略過] {agent} Agent：找不到 {filename}")
            continue

        params = StdioServerParameters(command=sys.executable, args=[str(path)])
        read, write = await stack.enter_async_context(stdio_client(params))
        session = await stack.enter_async_context(ClientSession(read, write))
        await session.initialize()

        for tool in (await session.list_tools()).tools:
            t = tool.model_dump(by_alias=True)
            if t["name"] in routes:
                raise RuntimeError(f"tool 名稱重複：{t['name']}（{agent} 與其他 server 衝突）")
            routes[t["name"]] = session
            llm_tools.append(
                {
                    "type": "function",
                    "function": {
                        "name": t["name"],
                        "description": t["description"],
                        "parameters": t["inputSchema"],
                    },
                }
            )

    has_assign = "assign_tasks" in routes
    return routes, llm_tools, has_assign