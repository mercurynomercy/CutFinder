"""The user's reasoning-effort setting, applied to chat-completions calls."""

from __future__ import annotations

from typing import Any

# Thinking tokens count against max_tokens, so a chosen effort adds this much on
# top of each call's own cap; without it a 512-token tagging call comes back empty.
THINKING_HEADROOM = 16384


class ReasoningEffortRejected(RuntimeError):
    """The server refused the reasoning_effort field."""


def _effort(config: Any) -> str:
    value = getattr(getattr(config, "prefs", None), "reasoning_effort", "")
    return value if value in ("low", "medium", "high") else ""


def chat_limits(config: Any, max_tokens: int, *, no_thinking: bool = True) -> dict[str, Any]:
    """The ``max_tokens`` / thinking kwargs for one ``chat.completions.create``.

    With no effort chosen the request is the plain one: the caller's cap, and
    thinking switched off unless *no_thinking* is False.
    """
    effort = _effort(config)
    if not effort:
        kwargs: dict[str, Any] = {"max_tokens": max_tokens}
        if no_thinking:
            kwargs["extra_body"] = {"chat_template_kwargs": {"enable_thinking": False}}
        return kwargs
    return {
        "max_tokens": max_tokens + THINKING_HEADROOM,
        "reasoning_effort": effort,
        "extra_body": {"chat_template_kwargs": {"enable_thinking": True}},
    }


def raise_if_effort_rejected(exc: Exception, config: Any) -> None:
    """Turn a server's refusal of reasoning_effort into a clear, final error."""
    effort = _effort(config)
    if effort and getattr(exc, "status_code", None) in (400, 422) and "reasoning" in str(exc).lower():
        raise ReasoningEffortRejected(
            f"模型服务不接受推理强度参数（reasoning_effort={effort}），"
            f"请在设置里把「推理强度」改回「默认」。服务返回：{str(exc)[:200]}"
        ) from exc
