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
from cutfinder.domain.models import CoverScene, FrameNote

_SCENES = [
    CoverScene(
        background=FrameNote(time_s=75, desc="悉尼歌剧院远景", speech="我们到了海边"),
        insets=[FrameNote(time_s=130, desc="咖啡拉花"), FrameNote(time_s=200, desc="书店")],
    ),
    CoverScene(background=FrameNote(time_s=300, desc="沙滩")),
]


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

    titles = model.write_titles(_SCENES, "", "")

    assert [(t.title, t.subtitle) for t in titles] == [("看海", "A&B&C")] * 2
    prompt = calls[0]["messages"][0]["content"]
    assert "亮点A&亮点B&亮点C" in prompt
    # Every frame of every cover reaches the model with its time and the nearby speech.
    assert "背景 [1:15] 悉尼歌剧院远景 | 我们到了海边" in prompt
    assert "小图1 [2:10] 咖啡拉花" in prompt and "小图2 [3:20] 书店" in prompt and "沙滩" in prompt
    assert "已由作者定为" not in prompt


@pytest.mark.parametrize(("title", "subtitle"), [("我的主题", ""), ("", "我的副题")])
def test_typed_half_is_fixed_in_prompt_and_output(
    monkeypatch: pytest.MonkeyPatch, title: str, subtitle: str,
) -> None:
    model, calls = _model(monkeypatch, [{"titles": [{"title": "改写了", "subtitle": "改写了"}]}])

    [result] = model.write_titles(_SCENES[:1], title, subtitle)

    assert result.title == (title or "改写了")
    assert result.subtitle == (subtitle or "改写了")
    assert f"「{title or subtitle}」" in calls[0]["messages"][0]["content"]


def test_titles_retry_then_fail(monkeypatch: pytest.MonkeyPatch) -> None:
    model, calls = _model(monkeypatch, [{"nope": 1}] * 3)
    with pytest.raises(RuntimeError):
        model.write_titles(_SCENES[:1], "", "")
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


def test_short_title_answer_is_cycled_over_every_cover(monkeypatch: pytest.MonkeyPatch) -> None:
    model, _ = _model(monkeypatch, [{"titles": [{"title": "唯一", "subtitle": "A&B&C"}]}])
    assert [t.title for t in model.write_titles(_SCENES, "", "")] == ["唯一", "唯一"]


def test_match_frames_keeps_only_known_candidates(monkeypatch: pytest.MonkeyPatch) -> None:
    model, calls = _model(monkeypatch, [{"frames": [12, 99, "40", "x"]}])

    frames = model.match_frames("逛书店", "纸笔", [(12, "书店"), (40, "文具"), (50, "海")])

    assert frames == [12, 40]
    prompt = calls[0]["messages"][0]["content"]
    assert "「逛书店」" in prompt and "12: 书店" in prompt


@pytest.mark.parametrize("reply", [{"frames": []}, {"nope": 1}])
def test_match_frames_gives_no_preference_on_empty_or_bad_reply(monkeypatch: pytest.MonkeyPatch, reply: Any) -> None:
    model, _ = _model(monkeypatch, [reply])
    assert model.match_frames("主", "副", [(1, "海")]) == []


def test_split_titles_uses_the_model_break_and_halves_a_mangled_one(monkeypatch: pytest.MonkeyPatch) -> None:
    model, calls = _model(monkeypatch, [{"titles": ["爬完光明顶|吃烤串", "改了字|的标题"]}])

    lines = model.split_titles(["爬完光明顶吃烤串", "看海", "开车去纽约吃大餐"])

    assert lines == [["爬完光明顶", "吃烤串"], ["看海"], ["开车去纽", "约吃大餐"]]
    assert "看海" not in calls[0]["messages"][0]["content"]  # short titles stay whole
