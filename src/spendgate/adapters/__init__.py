"""Optional framework adapters. Heavy dependencies stay optional."""

from spendgate.adapters.langchain import wrap_tools as wrap_langchain_tools
from spendgate.adapters.mcp_proxy import McpProxy
from spendgate.adapters.openai_agents import wrap_function_tools as wrap_openai_tools

__all__ = [
    "McpProxy",
    "wrap_langchain_tools",
    "wrap_openai_tools",
]
