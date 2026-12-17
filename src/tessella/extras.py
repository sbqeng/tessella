"""Optional extras: the one place that loads a package an extra installs.

Tessella runs without its extras (`pip install 'tessella[vision]'` and so on, see
pyproject.toml). Feature code asks this module for such a package when it needs it, instead
of importing it inside a function. If the package is not installed, it gets a MissingExtra
error that names the pip command to run. MissingExtra is an ImportError, so code that works
on without the extra catches ImportError.
"""

from __future__ import annotations

import importlib
from types import ModuleType


class MissingExtra(ImportError):
    """An optional package is not installed; the message says which extra brings it."""


def load(module: str, extra: str) -> ModuleType:
    """The module, imported on first use, or MissingExtra naming the `extra` to install."""
    try:
        return importlib.import_module(module)
    except ImportError as error:
        raise MissingExtra(f"{module} is not installed: pip install 'tessella[{extra}]'") from error


def pillow(part: str = "Image") -> ModuleType:
    """One module of Pillow (`Image`, `ImageDraw`, `ImageChops`): the vision extra."""
    return load(f"PIL.{part}", "vision")


def tesseract() -> ModuleType:
    """pytesseract, which reads the words on a screenshot: the ocr extra."""
    return load("pytesseract", "ocr")


def litellm() -> ModuleType:
    """LiteLLM, which calls cloud models: the llm extra, for roles configured as cloud only."""
    return load("litellm", "llm")


def mcp_server_class() -> type:
    """The MCP server class of whichever mcp version is installed (2.x, else 1.x)."""
    try:
        return load("mcp.server.mcpserver", "mcp").MCPServer
    except MissingExtra:
        return load("mcp.server.fastmcp", "mcp").FastMCP


def dashboard() -> ModuleType:
    """The dashboard's web app (`tessella.queue.app`), which needs FastAPI: the queue extra."""
    return load("tessella.queue.app", "queue")
