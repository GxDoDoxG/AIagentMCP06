import asyncio
import sys

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client


async def test_hello_server():
    """Test our hello world server using MCP."""
    # 1. Set up the server connection parameters
    server_params = StdioServerParameters(
        command=sys.executable,
        args=["hello_server.py"],
    )

    # 2. Open the stdio connection
    async with stdio_client(server_params) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()

            # 3. List the available tools
            tools_response = await session.list_tools()
            print("Available tools:")
            for tool in tools_response.tools:
                print(f"  - {tool.name}: {tool.description}")

            # 4. Test data
            test_cases = [
                {"name": "Alice", "style": "formal"},
                {"name": "Bob", "style": "casual"},
                {"name": "Charlie", "style": "enthusiastic"},
                {"name": "Diana"},  # style not specified
            ]

            for args in test_cases:
                print(f"\nCalling greet with args: {args}")
                result = await session.call_tool("greet", args)
                for content in result.content:
                    print(f"Response: {content.text}")


if __name__ == "__main__":
    asyncio.run(test_hello_server())