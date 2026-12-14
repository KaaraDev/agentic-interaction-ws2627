"""Tools available to the agent."""
from ..config import Config
from .appointments import appointment_tool
from .base import Tool, ToolRegistry, ToolResult, truncated
from .calendar import calendar_tool
from .notes import notes_tools
from .transit import transit_tool
from .weather import weather_tool


def build_registry(config: Config) -> ToolRegistry:
    """The tools the agent gets. A new tool is added here (and described in TOOLS.md); whether it
    needs approval is decided in one place, approval.IRREVERSIBLE_TOOLS."""
    return ToolRegistry([
        calendar_tool(config.data_base_url),
        weather_tool(config.data_base_url),
        transit_tool(config.data_base_url),
        *notes_tools(config.data_base_url),
        appointment_tool(),
    ])


__all__ = ['Tool', 'ToolRegistry', 'ToolResult', 'build_registry', 'truncated']
