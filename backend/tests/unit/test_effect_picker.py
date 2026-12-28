"""LLMEffectPicker: prompts in, checked picks out."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from PIL import Image

from cutfinder.adapters.openai_effects import LLMEffectPicker
from cutfinder.effects.catalog import TEMPLATES, builtin
from cutfinder.ports.effects import Line

EFFECTS = [builtin(t) for t in TEMPLATES.values()]
LINES = [Line(1, 0, 30, "太硬了吧"), Line(2, 0, 30, "锅里在冒泡", spoken=False)]


class FakeLLM:
    def __init__(self, *replies: Any) -> None:
        self.replies = list(replies)
        self.seen: list[Any] = []

    def complete(self, messages: list[dict[str, Any]]) -> str:
        self.seen.append(messages[0]["content"])
        reply = self.replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return reply if isinstance(reply, str) else json.dumps(reply, ensure_ascii=False)


def _picker(text: FakeLLM | None = None, vision: FakeLLM | None = None, language: str = "zh") -> LLMEffectPicker:
    return LLMEffectPicker(text or FakeLLM(), vision or FakeLLM(), language)  # type: ignore[arg-type]


@pytest.mark.parametrize("language", ["zh", "en"])
def test_pick_offers_the_library_and_reads_the_reply(language: str) -> None:
    llm = FakeLLM({
        "moments": [{"line": 1, "quote": "太硬", "effect": "angry", "text": "太硬了😂！", "score": 8},
                    {"line": 7, "effect": "punch-in"}, "junk", {"line": "x"}],
        "new_effects": [{"key": "angry", "template": "exclaim-head", "name": "怒", "use_when": ["生气"], "params": {"mark": "怒"}},
                        {"key": "second"}],
    })
    moments, new = _picker(llm, language=language).pick(LINES, EFFECTS)
    assert [(m.line, m.effect, m.quote, m.text, m.score) for m in moments] == [(0, "angry", "太硬", "太硬了！", 8)]
    assert [(n.key, n.template, n.params) for n in new] == [("angry", "exclaim-head", {"mark": "怒"})]
    prompt = llm.seen[0]
    assert "1. 太硬了吧\n2. [B-roll] 锅里在冒泡" in prompt
    assert "speechless-dots: 无语六个点" in prompt and " 4" in prompt     # one minute of lines


def test_new_effects_build_on_offered_templates_only() -> None:
    llm = FakeLLM({"moments": []})
    _picker(llm).pick(LINES, [e for e in EFFECTS if e.id != "exclaim-head"])
    assert "template（只能是：bighead-track, " in llm.seen[0] and "- exclaim-head:" not in llm.seen[0]
    assert "question-head, exclaim-head" not in llm.seen[0]


def test_pick_without_json_is_an_error() -> None:
    with pytest.raises(RuntimeError, match="not usable JSON"):
        _picker(FakeLLM("好的")).pick(LINES, EFFECTS)


def test_review_swaps_drops_and_survives_a_bad_batch(tmp_path: Path) -> None:
    frame = tmp_path / "f.jpg"
    Image.new("RGB", (64, 36)).save(frame)
    vision = FakeLLM({"items": [{"i": 1, "effect": "none"}, {"i": 2, "effect": "exclaim-head"}, {"i": 3, "effect": "nope"}]},
                     RuntimeError("server down"))
    verdicts = _picker(vision=vision).review([(frame, "台词", "punch-in")] * 5, EFFECTS)
    assert verdicts == [None, "exclaim-head", "punch-in", "punch-in", "punch-in"]
    assert sum(part["type"] == "image_url" for part in vision.seen[0]) == 4
