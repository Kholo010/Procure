"""Disable ambient LangChain callbacks before tool inputs are processed."""

from typing import Any

from langchain_core.tools import StructuredTool

from tenderpilot.telemetry import span


class SafeTool(StructuredTool):
    def run(self, *args: Any, **kwargs: Any) -> Any:  # noqa: ANN401
        with span(self.name, "tool"):
            return super().run(*args, **kwargs)

    async def arun(self, *args: Any, **kwargs: Any) -> Any:  # noqa: ANN401
        with span(self.name, "tool"):
            return await super().arun(*args, **kwargs)
