"""Tool registry: tools describe themselves to the model and are executed by name.

A new tool is one `Tool(...)` added in tools/__init__.py; the agent loop does not change.
"""
import json
from dataclasses import dataclass
from typing import Callable

from ..errors import ToolError

MAX_RESULT_CHARS = 4000  # keeps a single tool result from eating the token budget


@dataclass(frozen=True)
class Tool:
    name: str
    description: str
    parameters: dict           # JSON schema of the arguments
    func: Callable[..., str]   # called with the arguments as keyword arguments, returns text
    # optional: the call in words for the user (plan, approval question); raises ToolError if invalid
    describe: Callable[..., str] | None = None

    def schema(self) -> dict:
        return {"type": "function",
                "function": {"name": self.name, "description": self.description, "parameters": self.parameters}}


@dataclass(frozen=True)
class ToolResult:
    tool: str
    args: dict
    content: str  # what the model gets to see
    ok: bool


class ToolRegistry:
    def __init__(self, tools: list[Tool]):
        self._tools = {tool.name: tool for tool in tools}

    def names(self) -> list[str]:
        return list(self._tools)

    def schemas(self) -> list[dict]:
        return [tool.schema() for tool in self._tools.values()]

    def describe(self, name: str, raw_args: str | None) -> tuple[str, ToolResult | None]:
        """The call in words for the user, and the error result if the call cannot run as given
        (then nobody needs to be asked about it). Never raises."""
        args, error = self._parse(name, raw_args)
        if error:
            return f"{name}(...)", error
        shown = f"{name}({', '.join(f'{k}={v!r}' for k, v in args.items())})"
        tool = self._tools[name]
        if tool.describe is None:
            return shown, None
        try:
            return tool.describe(**args), None
        except ToolError as e:
            return shown, self._error(name, args, str(e))
        except TypeError as e:
            return shown, self._error(name, args, f"Bad arguments for {name}: {e}")

    def execute(self, name: str, raw_args: str | None) -> ToolResult:
        """Run one tool call. Never raises: every problem becomes an error result for the model."""
        args, error = self._parse(name, raw_args)
        if error:
            return error
        tool = self._tools[name]
        try:
            content = tool.func(**args)
        except ToolError as e:
            return self._error(name, args, str(e))
        except TypeError as e:  # missing or unexpected argument names
            return self._error(name, args, f"Bad arguments for {name}: {e}")
        except Exception as e:
            return self._error(name, args, f"{type(e).__name__}: {e}")

        if len(content) > MAX_RESULT_CHARS:
            content = content[:MAX_RESULT_CHARS] + '... [truncated]'
        return ToolResult(name, args, content, ok=True)

    def _parse(self, name: str, raw_args: str | None) -> tuple[dict, ToolResult | None]:
        try:
            args = json.loads(raw_args or '{}')
        except json.JSONDecodeError as e:
            return {}, self._error(name, {}, f"Arguments are not valid JSON: {e}")
        if not isinstance(args, dict):
            return {}, self._error(name, {}, "Tool arguments must be a JSON object.")
        if name not in self._tools:
            return args, self._error(name, args, f"Unknown tool {name}")
        return args, None

    @staticmethod
    def _error(name: str, args: dict, message: str) -> ToolResult:
        return ToolResult(name, args, json.dumps({"error": message}), ok=False)
