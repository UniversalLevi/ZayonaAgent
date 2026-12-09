"""A minimal MCP server used only by the test suite: one 'echo' tool and one 'fail' tool
(which always raises) so tests can exercise both success and error paths end-to-end over stdio."""

from mcp.server.fastmcp import FastMCP

mcp = FastMCP("zayona-test-echo")


@mcp.tool()
def echo(text: str) -> str:
    """Echo back the given text, prefixed."""
    return f"echo: {text}"


@mcp.tool()
def fail(reason: str) -> str:
    """Always raises an error with the given reason (for testing error handling)."""
    raise RuntimeError(f"deliberate failure: {reason}")


if __name__ == "__main__":
    mcp.run()
