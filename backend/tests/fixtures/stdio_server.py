import os
import time

from mcp.server import MCPServer
from mcp.server.mcpserver.exceptions import ToolError

LONG_TOOL_NAME = "long_" + "x" * 60

mcp = MCPServer("fixture")


@mcp.tool()
def echo(text: str) -> str:
    return text


@mcp.tool()
def add(a: int, b: int) -> int:
    return a + b


@mcp.tool()
def big() -> str:
    return "x" * 50000


@mcp.tool()
def fail() -> str:
    raise ToolError("boom")


@mcp.tool()
def env_value(name: str) -> str:
    return os.environ.get(name, "")


@mcp.tool()
def slow(seconds: float) -> str:
    time.sleep(seconds)
    return "done"


@mcp.tool()
def pid() -> int:
    return os.getpid()


@mcp.tool()
def exit_now() -> str:
    os._exit(1)


@mcp.tool(name=LONG_TOOL_NAME)
def long_name() -> str:
    return "long"


if __name__ == "__main__":
    mcp.run()
