"""OpenAIAgentClient — one tool-calling turn against the configured text model.

Implements :class:`LLMAgentClient` by calling the OpenAI-compatible server's
``/chat/completions`` with the director's tool schemas. Reuses the same
endpoint/key/model resolution as :class:`OpenAITextSummarizer`.
"""

from __future__ import annotations

import json
from typing import Any

from ..config import AppConfig
from ._reasoning import chat_limits, raise_if_effort_rejected, reply_timeout
from ..ports.cutplan import AgentStep, ToolCall, TruncatedReply


def _first_choice(response: Any, max_tokens: int) -> Any:
    """``response.choices[0]``, or a clear error when the server sent none.

    A server can answer HTTP 200 with an ``{"error": ...}`` body instead of a
    completion (OMLX does when a long request's tool call is cut off by
    ``max_tokens``: its keepalive has already committed the 200). The SDK then
    parses that into a response whose ``choices`` is ``None``.
    """
    if not response.choices:
        error = getattr(response, "error", None)
        kind = TruncatedReply if "incomplete_tool_call" in str(error) else RuntimeError
        raise kind(f"the OpenAI-compatible server returned no choices: {error}")
    choice = response.choices[0]
    if getattr(choice, "finish_reason", None) == "length":
        raise TruncatedReply(f"reply truncated at max_tokens={max_tokens} (finish_reason=length)")
    return choice


class OpenAIAgentClient:
    """Chat client of Cut Assistance: the director, the effects and the chat edits."""

    def __init__(self, config: AppConfig, model: str | None = None) -> None:
        self._config = config
        self._model = model or config.env.TEXT_MODEL.strip() or config.prefs.text_model
        # The whole reply, thinking included. One that still overflows is a TruncatedReply.
        self._max_tokens = config.prefs.cut_max_output_tokens

    def run(
        self, messages: list[dict[str, Any]], tools: list[dict[str, Any]],
    ) -> AgentStep:
        from openai import APIConnectionError, OpenAI

        client = OpenAI(
            base_url=self._config.env.OPENAI_BASE_URL,
            api_key=self._config.env.OPENAI_API_KEY,
            timeout=reply_timeout(self._max_tokens),
            max_retries=0,  # retried below
        )

        max_retries = 2
        for attempt in range(1 + max_retries):
            try:
                response = client.chat.completions.create(  # type: ignore[call-overload]
                    model=self._model,
                    messages=messages,
                    tools=tools,
                    tool_choice="auto",
                    temperature=0.7,
                    **chat_limits(self._config, self._max_tokens, headroom=0),
                )
            except APIConnectionError as e:
                if attempt == max_retries:
                    raise RuntimeError(
                        f"connection to the OpenAI-compatible server failed after {1 + max_retries} attempt(s): {e}"
                    ) from e
                continue
            except Exception as e:  # noqa: BLE001 — retry unexpected LLM errors
                raise_if_effort_rejected(e, self._config)
                if attempt == max_retries:
                    raise RuntimeError(
                        f"agent request to the OpenAI-compatible server failed after {1 + max_retries} attempt(s): {e}"
                    ) from e
                continue

            msg = _first_choice(response, self._max_tokens).message
            tool_calls: list[ToolCall] = []
            for tc in (msg.tool_calls or []):
                try:
                    args = json.loads(tc.function.arguments or "{}")
                except (json.JSONDecodeError, TypeError):
                    args = {}
                tool_calls.append(ToolCall(
                    id=tc.id,
                    name=tc.function.name,
                    arguments=args if isinstance(args, dict) else {},
                ))
            return AgentStep(content=msg.content or "", tool_calls=tool_calls)

        raise RuntimeError("agent returned no result after retries")

    def count_tokens(self, text: str) -> int | None:
        """Exact token count of *text* via the server's ``/messages/count_tokens``.

        The OpenAI chat-completions contract has no tokenize route; this calls
        the Anthropic-style ``/messages/count_tokens`` endpoint instead, which
        OMLX exposes and tokenizes *with the served model's own tokenizer* (so
        it matches the real prompt). Not every OpenAI-compatible server
        supports this route — best-effort: any failure returns ``None`` and
        the director falls back to a character estimate.
        """
        import httpx

        if not text:
            return 0
        url = f"{self._config.env.OPENAI_BASE_URL.rstrip('/')}/messages/count_tokens"
        try:
            resp = httpx.post(
                url,
                headers={"Authorization": f"Bearer {self._config.env.OPENAI_API_KEY}"},
                json={"model": self._model, "messages": [{"role": "user", "content": text}]},
                timeout=30.0,
            )
            if resp.status_code != 200:
                return None
            n = resp.json().get("input_tokens")
            return int(n) if isinstance(n, (int, float)) else None
        except (httpx.HTTPError, ValueError, KeyError):
            return None

    def complete(self, messages: list[dict[str, Any]]) -> str:
        """Plain chat completion (no tools) → raw assistant text.

        Used by the staged generator, which is far more reliable on local
        models than autonomous multi-round tool calling.
        """
        from openai import APIConnectionError, OpenAI

        client = OpenAI(
            base_url=self._config.env.OPENAI_BASE_URL,
            api_key=self._config.env.OPENAI_API_KEY,
            timeout=reply_timeout(self._max_tokens),
            max_retries=0,  # retried below
        )

        max_retries = 2
        for attempt in range(1 + max_retries):
            try:
                response = client.chat.completions.create(
                    model=self._model,
                    messages=messages,  # type: ignore[arg-type]
                    # Low temperature → more deterministic, less likely to fall
                    # into a repetition loop while emitting structured JSON.
                    temperature=0.3,
                    **chat_limits(self._config, self._max_tokens, headroom=0),
                )
            except APIConnectionError as e:
                if attempt == max_retries:
                    raise RuntimeError(
                        f"connection to the OpenAI-compatible server failed after {1 + max_retries} attempt(s): {e}"
                    ) from e
                continue
            except Exception as e:  # noqa: BLE001
                raise_if_effort_rejected(e, self._config)
                if attempt == max_retries:
                    raise RuntimeError(
                        f"request to the OpenAI-compatible server failed after {1 + max_retries} attempt(s): {e}"
                    ) from e
                continue

            return _first_choice(response, self._max_tokens).message.content or ""

        raise RuntimeError("agent returned no completion after retries")
