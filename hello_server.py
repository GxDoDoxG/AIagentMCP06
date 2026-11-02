from typing import Literal
from fastmcp import FastMCP

# 1. Initialize a FastMCP Server
mcp = FastMCP("hello-world-server")


# 2. Register a tool (type hints and docstring become the schema the AI reads)
@mcp.tool()
def greet(name: str, style: Literal["formal", "casual", "enthusiastic"] = "casual") -> str:
    """Generate a personalized greeting.

    Args:
        name: The name of the person to greet.
        style: The style of greeting.
    """
    greetings = {
        "formal": f"Good day, {name}. I hope this message finds you well.",
        "casual": f"Hey {name}! How's it going?",
        "enthusiastic": f"OH MY GOD, HELLO {name}!!! SO GREAT TO SEE YOU!",
    }
    # Fall back to casual if style is unexpected
    return greetings.get(style, greetings["casual"])


# 3. Start the server
if __name__ == "__main__":
    mcp.run(transport="stdio")