"""LangChain / LangGraph tool wrapping.

Works with plain callables and with objects that expose ``name`` plus
``invoke`` or ``func``. ``langchain-core`` is optional.
"""

from __future__ import annotations

from typing import Any, Iterable

from spendgate.harness import SafetyHarness, ToolCall, ToolNotAllowed


class HarnessTool:
    """Drop-in tool that asks the harness before the original tool runs."""

    def __init__(
        self,
        inner: Any,
        harness: SafetyHarness,
        *,
        agent_id: str,
        identity_token: str | None = None,
        session_id: str = "default",
        name: str | None = None,
    ) -> None:
        self.inner = inner
        self.harness = harness
        self.agent_id = agent_id
        self.identity_token = identity_token
        self.session_id = session_id
        self.name = name or getattr(inner, "name", None) or getattr(inner, "__name__", "tool")
        self.description = getattr(inner, "description", "") or ""
        original = _callable_for(inner)
        harness.register(self.name, original)

    def invoke(self, arguments: dict[str, Any] | None = None, **kwargs: Any) -> Any:
        payload = dict(arguments or {})
        payload.update(kwargs)
        result = self.harness.invoke(
            ToolCall(
                agent_id=self.agent_id,
                tool=self.name,
                arguments=payload,
                identity_token=self.identity_token,
                session_id=self.session_id,
                amount_minor=_maybe_int(payload.get("amount_minor")),
                currency=payload.get("currency"),
                payee=payload.get("payee"),
                location_id=payload.get("location_id"),
                client_id=payload.get("client_id"),
                urgent=False,  # caller urgency is ignored; operator policy grants the urgent lane
                approval_id=payload.get("approval_id"),
            )
        )
        if not result.allowed:
            raise ToolNotAllowed(result.decision)
        return result.output

    def __call__(self, *args: Any, **kwargs: Any) -> Any:
        if args and isinstance(args[0], dict) and not kwargs:
            return self.invoke(args[0])
        return self.invoke(kwargs)

    # LangChain tools are often invoked through .run as well.
    def run(self, *args: Any, **kwargs: Any) -> Any:
        return self.__call__(*args, **kwargs)


def wrap_tools(
    tools: Iterable[Any],
    harness: SafetyHarness,
    *,
    agent_id: str,
    identity_token: str | None = None,
    session_id: str = "default",
) -> list[HarnessTool]:
    """Wrap LangChain or LangGraph tools in a few lines."""
    return [
        HarnessTool(
            tool,
            harness,
            agent_id=agent_id,
            identity_token=identity_token,
            session_id=session_id,
        )
        for tool in tools
    ]


def wrap_langgraph_tools(
    tools: Iterable[Any],
    harness: SafetyHarness,
    *,
    agent_id: str,
    identity_token: str | None = None,
    session_id: str = "default",
) -> list[HarnessTool]:
    """LangGraph uses the same tool objects as LangChain."""
    return wrap_tools(
        tools,
        harness,
        agent_id=agent_id,
        identity_token=identity_token,
        session_id=session_id,
    )


def _callable_for(inner: Any):
    if callable(inner) and not hasattr(inner, "invoke") and not hasattr(inner, "func"):
        return inner
    if hasattr(inner, "func") and callable(inner.func):
        return inner.func
    if hasattr(inner, "invoke") and callable(inner.invoke):
        def _invoke(**kwargs: Any) -> Any:
            try:
                return inner.invoke(kwargs)
            except TypeError:
                return inner.invoke(kwargs)
        return _invoke
    if callable(inner):
        return inner
    raise TypeError("tool must be callable or expose invoke/func")


def _maybe_int(value: Any) -> int | None:
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, int):
        return value
    return None
