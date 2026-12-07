"""Expose this app's deterministic tools as an MCP server (stdio) so Claude Desktop or any MCP client can use them.

Claude Desktop config:  {"mcpServers": {"local-workspace": {"command": "python", "args": ["<path>/app/mcp_server.py"]}}}
"""
import tax_engine
from weather import get_weather

try:                                            # mcp >= 2
    from mcp.server.mcpserver import MCPServer as _Server
except ImportError:                             # mcp 1.x
    from mcp.server.fastmcp import FastMCP as _Server

server = _Server("local-ai-workspace")


@server.tool()
def calculate_net_salary(country: str, gross_annual: float) -> dict:
    """Estimate annual net salary from gross using progressive brackets. Countries: Spain, Germany, United Kingdom, Ireland."""
    try:
        return {"ok": True, **tax_engine.calculate(country, gross_annual)}
    except ValueError as exc:
        return {"ok": False, "error": str(exc)}


@server.tool()
def weather(location: str) -> dict:
    """Current weather and today's forecast for any place (Open-Meteo, no API key)."""
    return get_weather(location)


if __name__ == "__main__":
    server.run()
