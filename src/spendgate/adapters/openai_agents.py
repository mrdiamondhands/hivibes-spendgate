"""OpenAI Agents SDK tool wrapping.

Works with plain functions and with objects that expose ``name`` and
``on_invoke_tool`` / ``__call__``. The ``openai-agents`` package is optional.
"""

from __future__ import annotations

from typing import Any, Callable, Iterable

from spendgate.harness import SafetyHarness, ToolCall, ToolNotAllowed


class HarnessFunctionTool:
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
        harness.register(self.name, _callable_for(inner))

    def __call__(self, **kwargs: Any) -> Any:
        return self.invoke(kwargs)

    def invoke(self, arguments: dict[str, Any] | None = None) -> Any:
        payload = dict(arguments or {})
        result = self.harness.invoke(
            ToolCall(
                agent_id=self.agent_id,
                tool=self.name,
                arguments=payload,
                identity_token=self.identity_token,
                session_id=self.session_id,
                amount_minor=payload.get("amount_minor") if isinstance(payload.get("amount_minor"), int) else None,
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

    async def on_invoke_tool(self, context: Any, arguments: str | dict[str, Any]) -> Any:
        del context
        if isinstance(arguments, str):
            import json

            payload = json.loads(arguments) if arguments else {}
        else:
            payload = dict(arguments or {})
        return self.invoke(payload)


def wrap_function_tools(
    tools: Iterable[Any],
    harness: SafetyHarness,
    *,
    agent_id: str,
    identity_token: str | None = None,
    session_id: str = "default",
) -> list[HarnessFunctionTool]:
    return [
        HarnessFunctionTool(
            tool,
            harness,
            agent_id=agent_id,
            identity_token=identity_token,
            session_id=session_id,
        )
        for tool in tools
    ]


def _callable_for(inner: Any) -> Callable[..., Any]:
    if hasattr(inner, "on_invoke_tool"):
        def _sync(**kwargs: Any) -> Any:
            result = inner.on_invoke_tool(None, kwargs)
            if hasattr(result, "__await__"):
                import asyncio

                return asyncio.get_event_loop().run_until_complete(result)
            return result

        return _sync
    if callable(inner):
        return inner
    raise TypeError("OpenAI tool must be callable or expose on_invoke_tool")
