"""Unit tests for OpenAIAgentClient — the OpenAI SDK client is faked."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

from cutfinder.adapters.openai_agent import OpenAIAgentClient
from cutfinder.config import Prefs
from cutfinder.ports.cutplan import TruncatedReply

# What the SDK hands back when the server answers HTTP 200 with an error body
# (OMLX does this for a long request whose tool call was cut off by max_tokens:
# the keepalive already committed the 200, so the error arrives as JSON).
_ERROR_BODY = SimpleNamespace(
    choices=None,
    error={"message": "Model output contains an unrecoverable tool call.",
           "code": "incomplete_tool_call"},
)


def _client(monkeypatch: pytest.MonkeyPatch, response: Any) -> tuple[OpenAIAgentClient, list[dict[str, Any]]]:
    calls: list[dict[str, Any]] = []

    def create(**kwargs: Any) -> Any:
        calls.append(kwargs)
        return response

    fake_sdk = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)))
    monkeypatch.setattr("openai.OpenAI", lambda **_kw: fake_sdk)
    config = SimpleNamespace(
        env=SimpleNamespace(OPENAI_BASE_URL="http://x/v1", OPENAI_API_KEY="k", TEXT_MODEL="m"),
        prefs=Prefs(),
    )
    return OpenAIAgentClient(config), calls  # type: ignore[arg-type]


def test_run_raises_server_error_when_response_has_no_choices(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client, calls = _client(monkeypatch, _ERROR_BODY)
    with pytest.raises(RuntimeError, match="incomplete_tool_call"):
        client.run([{"role": "user", "content": "hi"}], [])
    assert len(calls) == 1  # a truncated tool call isn't worth re-generating


def test_complete_raises_server_error_when_response_has_no_choices(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client, _calls = _client(monkeypatch, _ERROR_BODY)
    with pytest.raises(RuntimeError, match="incomplete_tool_call"):
        client.complete([{"role": "user", "content": "hi"}])


# How OMLX reports a reply cut off by max_tokens: HTTP 200, no content, no tool
# call — indistinguishable from an empty reply unless finish_reason is read.
_CUT_OFF = SimpleNamespace(choices=[SimpleNamespace(
    finish_reason="length", message=SimpleNamespace(content="", tool_calls=None),
)])


@pytest.mark.parametrize("method", ["run", "complete"])
def test_a_truncated_reply_is_reported_as_truncation(
    monkeypatch: pytest.MonkeyPatch, method: str,
) -> None:
    client, calls = _client(monkeypatch, _CUT_OFF)
    args = ([{"role": "user", "content": "hi"}], [])[: 2 if method == "run" else 1]
    with pytest.raises(TruncatedReply, match="65536"):
        getattr(client, method)(*args)
    assert calls[0]["max_tokens"] == 65536  # a 200-clip day's emit_plan must fit
    assert len(calls) == 1


def test_a_truncated_tool_call_error_body_is_truncation_too(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client, _calls = _client(monkeypatch, _ERROR_BODY)
    with pytest.raises(TruncatedReply, match="incomplete_tool_call"):
        client.run([{"role": "user", "content": "hi"}], [])
