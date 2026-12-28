"""Unit tests for the vlog / 口播 cutting styles in the director."""

from __future__ import annotations

import xml.etree.ElementTree as ET
from fractions import Fraction
from typing import Any

import pytest

from cutfinder.config import Prefs
from cutfinder.cutplan.director import CutDirector, _sort_a_roll_by_capture
from cutfinder.cutplan.fcpxml import MediaInfo, build_fcpxml
from cutfinder.cutplan.format import to_shotlist_markdown
from cutfinder.domain.models import ClipBrief, ClipDetail, CutPlan, RoughCutRequest, Shot

_BRIEFS = [
    ClipBrief(clip_id=1, roll="a", has_transcript=True, capture_time="2026-04-25T09:00:00"),
    ClipBrief(clip_id=2, roll="b", capture_time="2026-04-25T09:05:00"),
]
_DETAILS = {
    1: ClipDetail(clip_id=1, roll="a", duration_s=60.0, capture_time="2026-04-25T09:00:00"),
    2: ClipDetail(clip_id=2, roll="b", duration_s=8.0, capture_time="2026-04-25T09:05:00"),
}
# The model disobeys and includes B-roll; only the second shot names no topic.
_REPLY = (
    '{"shots": [{"clip_id": 1, "in_s": 0, "out_s": 10, "chapter": "开场"},'
    ' {"clip_id": 2, "in_s": 0, "out_s": 4, "chapter": "开场"},'
    ' {"clip_id": 1, "in_s": 20, "out_s": 30}]}'
)


class Retriever:
    def __init__(self, briefs: list[ClipBrief] | None = None) -> None:
        self.briefs = _BRIEFS if briefs is None else briefs

    def search_footage(self, **kwargs: Any) -> list[ClipBrief]:
        return self.briefs

    def get_clip_detail(self, clip_id: int) -> ClipDetail | None:
        return _DETAILS.get(clip_id)


class LLM:
    def __init__(self) -> None:
        self.calls: list[list[dict[str, Any]]] = []

    def complete(self, messages: list[dict[str, Any]]) -> str:
        self.calls.append(messages)
        if "revisions" in messages[-1]["content"] and "shots" not in messages[-1]["content"]:
            return '{"revisions": [{"date": "2026-04-25", "action": "再紧一点"}]}'
        return _REPLY


def _run(
    video_type: str, request: dict[str, Any] | None = None, **kwargs: Any,
) -> tuple[LLM, CutPlan]:
    llm = LLM()
    director = CutDirector(llm, Retriever(), mode="staged", **kwargs)  # type: ignore[arg-type]
    result = director.generate(
        RoughCutRequest(video_type=video_type, **(request or {})), [], "剪一条",
    )
    assert result.plan is not None
    return llm, result.plan


def test_talking_uses_speech_only_with_topic_chapters() -> None:
    llm, plan = _run("talking")
    assert [s.clip_id for s in plan.shots] == [1, 1]
    assert plan.chapters == ["开场"]  # not the date; an unnamed shot inherits the topic
    assert plan.video_type == "talking"
    system, user = llm.calls[0][0]["content"], llm.calls[0][-1]["content"]
    assert "默认不用 B-roll" in system
    assert "[2]" not in user  # B-roll is not even offered


def test_vlog_keeps_broll_and_date_chapters() -> None:
    llm, plan = _run("vlog")
    assert [s.clip_id for s in plan.shots] == [1, 2, 1]
    assert plan.chapters == ["2026-04-25"]
    assert "A-roll 是叙事主线" in llm.calls[0][0]["content"]


def test_critic_and_its_redo_get_the_type_rules() -> None:
    llm, plan = _run("talking", critic_enabled=True)
    critic = llm.calls[1][0]["content"]
    assert "审口播片" in critic and "不把论点剪碎" in critic
    assert "默认不用 B-roll" in llm.calls[2][0]["content"]
    assert [s.clip_id for s in plan.shots] == [1, 1]


def test_switching_a_vlog_plan_to_talking_drops_its_broll() -> None:
    prior = CutPlan(video_type="vlog", shots=[
        Shot(clip_id=2, roll="b", in_s=0, out_s=4, chapter="2026-04-20", clip_date="2026-04-20"),
        Shot(clip_id=1, roll="a", in_s=0, out_s=4, chapter="2026-04-20", clip_date="2026-04-20"),
    ])
    director = CutDirector(LLM(), Retriever(), mode="staged")  # type: ignore[arg-type]
    result = director.generate(
        RoughCutRequest(video_type="talking"), [], "改成口播", prior_plan=prior,
    )
    assert result.plan is not None
    assert all(s.roll == "a" for s in result.plan.shots)


def test_talking_without_any_speech_says_so() -> None:
    director = CutDirector(LLM(), Retriever(_BRIEFS[1:]))  # type: ignore[arg-type]
    result = director.generate(RoughCutRequest(video_type="talking"), [], "剪口播")
    assert result.plan is None and "口播" in result.assistant_text


def test_specific_days_filter_the_range() -> None:
    director = CutDirector(LLM(), Retriever())  # type: ignore[arg-type]
    result = director.generate(RoughCutRequest(dates=["2026-04-24"]), [], "剪一条")
    assert result.plan is None


def test_talking_markdown_keeps_spoken_order_when_a_topic_returns() -> None:
    shots = [Shot(clip_id=i, roll="a", in_s=0, out_s=1, chapter=c, content=f"句{i}")
             for i, c in enumerate(["开场", "正题", "开场"])]
    md = to_shotlist_markdown(CutPlan(shots=shots, chapters=["开场", "正题"], video_type="talking"))
    assert md.count("## 开场") == 2
    assert md.index("句1") < md.index("句2")


def test_new_defaults() -> None:
    prefs = Prefs(library_path="/tmp/x")
    assert prefs.cut_lean_token_budget == 200_000
    assert prefs.cut_staged_token_budget == 200_000
    assert prefs.cut_vision_budget == prefs.cut_max_tool_rounds == 0
    assert prefs.cut_critic_enabled is True
    saved = Prefs(library_path="/tmp/x", cut_vision_budget=6, cut_critic_enabled=False)
    assert (saved.cut_vision_budget, saved.cut_critic_enabled) == (6, False)


@pytest.mark.parametrize(("video_type", "order", "expected"), [
    ("talking", None, "topic"),
    ("talking", "strict", "strict"),
    ("other", None, "strict"),
    ("other", "topic", "topic"),
    ("vlog", "topic", "strict"),  # a vlog is never reordered
    (None, None, "strict"),
])
def test_effective_order(video_type: str | None, order: str | None, expected: str) -> None:
    llm = LLM()
    director = CutDirector(llm, Retriever(), mode="staged")  # type: ignore[arg-type]
    director.generate(RoughCutRequest(video_type=video_type, order=order), [], "剪一条")
    prompt = llm.calls[0][-1]["content"]
    assert ("严格按拍摄时间" if expected == "strict" else "可打乱拍摄时间") in prompt


def test_other_type_uses_the_description_broll_and_date_chapters() -> None:
    llm, plan = _run("other", request={"type_description": "产品开箱 {x}"}, critic_enabled=True)
    assert "视频类型：产品开箱 {x}。" in llm.calls[0][0]["content"]
    assert "审片" in llm.calls[1][0]["content"] and "产品开箱" in llm.calls[1][0]["content"]
    assert "连续相似镜头" in llm.calls[1][-1]["content"]
    assert [s.clip_id for s in plan.shots] == [1, 2, 1]
    assert plan.chapters == ["2026-04-25"] and plan.video_type == "other"


@pytest.mark.parametrize("video_type", ["vlog", "talking", "other"])
def test_final_cut_export_follows_each_types_shot_list(video_type: str) -> None:
    _, plan = _run(video_type)
    shots = [s.model_copy(update={"clip_path": f"/demo/{s.clip_id}.mov"}) for s in plan.shots]
    media = {
        s.clip_path: MediaInfo(width=1920, height=1080, rate=Fraction(25), frames=1500)
        for s in shots
    }
    xml = build_fcpxml(plan.model_copy(update={"shots": shots}), media, "项目")
    root = ET.fromstring(xml.split("<!DOCTYPE fcpxml>\n")[1])
    assert len(root.findall(".//spine/asset-clip")) == len(plan.shots)
    markers = [m.get("value") for m in root.findall(".//chapter-marker")]
    assert markers == (["开场"] if video_type == "talking" else ["2026-04-25"])


def test_sub_minute_target_is_not_rounded_away() -> None:
    llm = LLM()
    director = CutDirector(llm, Retriever(), mode="staged")  # type: ignore[arg-type]
    director.generate(RoughCutRequest(target_min_s=90, target_max_s=90), [], "剪一条")
    assert "目标时长 1.5 分钟" in llm.calls[0][0]["content"]


def test_strict_order_also_applies_to_a_day_without_narration() -> None:
    briefs = [
        ClipBrief(clip_id=1, roll="b", capture_time="2026-04-25T10:00:00"),
        ClipBrief(clip_id=2, roll="b", capture_time="2026-04-25T09:00:00"),
    ]
    out = _sort_a_roll_by_capture(
        [{"clip_id": 1, "in_s": 0}, {"clip_id": 2, "in_s": 0}], {b.clip_id: b for b in briefs},
    )
    assert [s["clip_id"] for s in out] == [2, 1]
