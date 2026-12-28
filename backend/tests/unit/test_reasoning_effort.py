"""The reasoning-effort setting on every chat-completions call."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any

import openai
import pytest
from PIL import Image

from cutfinder.adapters._reasoning import THINKING_HEADROOM, ReasoningEffortRejected
from cutfinder.adapters.llm_segmenter import OpenAICueSegmenter
from cutfinder.adapters.openai_agent import OpenAIAgentClient
from cutfinder.adapters.openai_cover import OpenAICoverModel
from cutfinder.adapters.openai_text import OpenAITextSummarizer
from cutfinder.adapters.openai_vision import OpenAIVisionTagger
from cutfinder.config import Prefs
from cutfinder.domain.models import Segment

_REPLY = (
    '{"summary": "s", "description": "d", "tags": ["t"], "cuts": [], "keyframes": [],'
    ' "frames": [{"n": 1, "frame": 1, "score": 5}]}'
)
_OFF = {"chat_template_kwargs": {"enable_thinking": False}}


def _config(effort: str) -> Any:
    return SimpleNamespace(
        env=SimpleNamespace(
            OPENAI_BASE_URL="http://x/v1", OPENAI_API_KEY="k", TEXT_MODEL="m", VISION_MODEL="m",
        ),
        prefs=Prefs(reasoning_effort=effort),
    )


def _fake_server(monkeypatch: pytest.MonkeyPatch, error: Exception | None = None) -> list[dict[str, Any]]:
    calls: list[dict[str, Any]] = []

    def create(**kwargs: Any) -> Any:
        calls.append(kwargs)
        if error is not None:
            raise error
        message = SimpleNamespace(content=_REPLY, tool_calls=None, refusal=None)
        return SimpleNamespace(choices=[SimpleNamespace(finish_reason="stop", message=message)])

    sdk = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)))
    monkeypatch.setattr("openai.OpenAI", lambda **_kw: sdk)
    return calls


def _every_call(config: Any, tmp_path: Path) -> list[Any]:
    """One thunk per chat-completions call site."""
    frame = tmp_path / "f.jpg"
    Image.new("RGB", (8, 8)).save(frame)
    msgs = [{"role": "user", "content": "hi"}]
    text, vision = OpenAITextSummarizer(config), OpenAIVisionTagger(config)
    agent = OpenAIAgentClient(config)
    return [
        lambda: agent.run(msgs, []),
        lambda: agent.complete(msgs),
        lambda: text.summarize("台词"),
        lambda: text.recommend_cuts([Segment(start_s=0, end_s=1, text="a")], 1),
        lambda: vision.describe([frame]),
        lambda: vision.recommend_keyframes([(frame, 0.0)], 1),
        lambda: OpenAICoverModel(config).score_frames([(0, frame)]),
        lambda: OpenAICueSegmenter(config).split("你好世界"),
    ]


def test_default_sends_no_effort_and_keeps_the_caps(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
) -> None:
    calls = _fake_server(monkeypatch)
    for call in _every_call(_config(""), tmp_path):
        call()
    assert not any("reasoning_effort" in c for c in calls)
    *others, segmenter = calls
    assert all(c.get("extra_body", _OFF) == _OFF for c in others)
    assert segmenter["extra_body"] == {
        "chat_template_kwargs": {"enable_thinking": False, "reasoning_effort": "none"},
    }
    assert min(c["max_tokens"] for c in calls) == 512


@pytest.mark.parametrize("effort", ["low", "medium", "high"])
def test_a_chosen_effort_is_sent_with_thinking_and_room_for_it(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, effort: str,
) -> None:
    calls = _fake_server(monkeypatch)
    for call in _every_call(_config(effort), tmp_path):
        call()
    assert len(calls) >= 8
    for c in calls:
        assert c["reasoning_effort"] == effort
        assert c["extra_body"] == {"chat_template_kwargs": {"enable_thinking": True}}
        assert c["max_tokens"] >= 512 + THINKING_HEADROOM


@pytest.mark.parametrize("effort", ["", "high"])
def test_cut_assistance_sends_the_chosen_reply_cap_as_it_is(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, effort: str,
) -> None:
    calls = _fake_server(monkeypatch)
    waits: list[float] = []
    sdk = openai.OpenAI
    monkeypatch.setattr("openai.OpenAI", lambda **kw: waits.append(kw["timeout"]) or sdk(**kw))
    frame = tmp_path / "f.jpg"
    Image.new("RGB", (8, 8)).save(frame)
    config = _config(effort)
    config.prefs = config.prefs.model_copy(update={"cut_max_output_tokens": 90000})
    agent, msgs = OpenAIAgentClient(config), [{"role": "user", "content": "hi"}]
    agent.run(msgs, [])
    agent.complete(msgs)
    OpenAIVisionTagger(config, reply_tokens=90000).describe([frame])
    assert [c["max_tokens"] for c in calls] == [90000] * 3   # thinking included, nothing on top
    assert [c.get("reasoning_effort", "") for c in calls] == [effort] * 3
    assert waits == [3000.0] * 3                             # long enough to write that much


class _Rejected(Exception):
    status_code = 400


def test_a_server_that_rejects_the_field_gets_a_clear_error(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
) -> None:
    calls = _fake_server(monkeypatch, _Rejected("Unsupported parameter: 'reasoning_effort'"))
    thunks = _every_call(_config("high"), tmp_path)
    for call in thunks:
        with pytest.raises(ReasoningEffortRejected, match="推理强度"):
            call()
    assert len(calls) == len(thunks)  # no retries


def test_only_known_efforts_are_accepted() -> None:
    with pytest.raises(ValueError):
        Prefs(reasoning_effort="max")  # type: ignore[arg-type]
