"""Unit tests for the vlog / 口播 cutting styles in the director."""

from __future__ import annotations

from typing import Any

from cutfinder.config import Prefs
from cutfinder.cutplan.director import CutDirector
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


def _run(video_type: str, **kwargs: Any) -> tuple[LLM, CutPlan]:
    llm = LLM()
    director = CutDirector(llm, Retriever(), mode="staged", **kwargs)  # type: ignore[arg-type]
    result = director.generate(RoughCutRequest(video_type=video_type), [], "剪一条")
    assert result.plan is not None
    return llm, result.plan


def test_talking_uses_speech_only_with_topic_chapters() -> None:
    llm, plan = _run("talking")
    assert [s.clip_id for s in plan.shots] == [1, 1]
    assert plan.chapters == ["开场"]  # not the date; an unnamed shot inherits the topic
    assert plan.video_type == "talking"
    system, user = llm.calls[0][0]["content"], llm.calls[0][-1]["content"]
    assert "不要加任何 B-roll" in system
    assert "[2]" not in user  # B-roll is not even offered


def test_vlog_keeps_broll_and_date_chapters() -> None:
    llm, plan = _run("vlog")
    assert [s.clip_id for s in plan.shots] == [1, 2, 1]
    assert plan.chapters == ["2026-04-25"]
    assert "类型：vlog" in llm.calls[0][0]["content"]


def test_type_rules_follow_a_custom_prompt_and_say_they_win(monkeypatch: Any) -> None:
    monkeypatch.setattr("cutfinder.config.load_cut_director_prompt", lambda: "我的自定义导演词")
    llm, _ = _run("talking")
    system = llm.calls[0][0]["content"]
    assert system.index("我的自定义导演词") < system.index("一律以本节为准") < system.index("类型：口播")


def test_critic_and_its_redo_get_the_type_rules() -> None:
    llm, plan = _run("talking", critic_enabled=True)
    critic = llm.calls[1][0]["content"]
    assert "审口播片" in critic and "类型：口播" in critic
    assert "不要加任何 B-roll" in llm.calls[2][0]["content"]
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
    assert prefs.cut_vision_budget == 30
    assert prefs.cut_critic_enabled is True
    saved = Prefs(library_path="/tmp/x", cut_vision_budget=6, cut_critic_enabled=False)
    assert (saved.cut_vision_budget, saved.cut_critic_enabled) == (6, False)
