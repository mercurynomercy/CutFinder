"""Cover model adapter: title-completion prompt handling and score parsing."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from PIL import Image

from cutfinder.adapters.openai_cover import OpenAICoverModel
from cutfinder.config import AppConfig, EnvSettings, Prefs


def _model(monkeypatch: pytest.MonkeyPatch, replies: list[Any]) -> tuple[OpenAICoverModel, list[dict[str, Any]]]:
    calls: list[dict[str, Any]] = []

    def create(**kwargs: Any) -> Any:
        calls.append(kwargs)
        message = SimpleNamespace(content=json.dumps(replies.pop(0), ensure_ascii=False))
        return SimpleNamespace(choices=[SimpleNamespace(message=message)])

    client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)))
    monkeypatch.setattr("openai.OpenAI", lambda **_: client)
    config = AppConfig(env=EnvSettings(OPENAI_BASE_URL="http://x/v1", OPENAI_API_KEY="k"), prefs=Prefs())
    return OpenAICoverModel(config), calls


def test_both_titles_are_generated(monkeypatch: pytest.MonkeyPatch) -> None:
    model, calls = _model(monkeypatch, [{"titles": [{"title": "看海", "subtitle": "A&B&C"}] * 3}])

    titles = model.write_titles("口播内容", "", "", 2)

    assert [(t.title, t.subtitle) for t in titles] == [("看海", "A&B&C")] * 2
    prompt = calls[0]["messages"][0]["content"]
    assert "口播内容" in prompt and "亮点A&亮点B&亮点C" in prompt
    assert "已由作者定为" not in prompt


@pytest.mark.parametrize(("title", "subtitle"), [("我的主题", ""), ("", "我的副题")])
def test_typed_half_is_fixed_in_prompt_and_output(
    monkeypatch: pytest.MonkeyPatch, title: str, subtitle: str,
) -> None:
    model, calls = _model(monkeypatch, [{"titles": [{"title": "改写了", "subtitle": "改写了"}]}])

    [result] = model.write_titles("内容", title, subtitle, 1)

    assert result.title == (title or "改写了")
    assert result.subtitle == (subtitle or "改写了")
    assert f"「{title or subtitle}」" in calls[0]["messages"][0]["content"]


def test_titles_retry_then_fail(monkeypatch: pytest.MonkeyPatch) -> None:
    model, calls = _model(monkeypatch, [{"nope": 1}] * 3)
    with pytest.raises(RuntimeError):
        model.write_titles("内容", "", "", 1)
    assert len(calls) == 3


def test_score_frames_maps_batch_positions_to_frame_indexes(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
) -> None:
    path = tmp_path / "f.jpg"
    Image.new("RGB", (64, 36)).save(path)
    rows = [{"i": 2, "scenic": "7", "x": 3}, {"i": 9, "scenic": 1}, "junk"]
    model, calls = _model(monkeypatch, [{"frames": rows}])

    [score] = model.score_frames([(10, path), (20, path)])

    assert (score.frame, score.scenic, score.focus_x) == (20, 7.0, 1.0)
    assert calls[0]["model"] == "Qwen4-35B-A3B"
