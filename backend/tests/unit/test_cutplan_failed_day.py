"""A day whose generation fails stays in the shot list, marked with why."""

from __future__ import annotations

import logging
from fractions import Fraction
from typing import Any

from cutfinder.cutplan.director import CutDirector
from cutfinder.cutplan.fcpxml import MediaInfo, build_fcpxml
from cutfinder.cutplan.format import to_shotlist_markdown
from cutfinder.domain.models import (
    ClipBrief,
    ClipDetail,
    CutPlan,
    FailedDay,
    RoughCutRequest,
)
from cutfinder.ports.cutplan import AgentStep, TruncatedReply

_DAYS = ["2026-04-25", "2026-04-26", "2026-04-27"]


class Retriever:
    def search_footage(self, **kwargs: Any) -> list[ClipBrief]:
        return [
            ClipBrief(clip_id=i, roll="a", capture_time=f"{d}T12:00:00")
            for i, d in enumerate(_DAYS, 1)
        ]

    def get_clip_detail(self, clip_id: int) -> ClipDetail:
        return ClipDetail(
            clip_id=clip_id, roll="a", duration_s=60.0,
            capture_time=f"{_DAYS[clip_id - 1]}T12:00:00",
        )


class LLM:
    """Staged replies per day: a string is returned, an exception is raised."""

    def __init__(self, **bad: Any) -> None:
        self.bad = {_DAYS[int(k[1:]) - 1]: v for k, v in bad.items()}

    def complete(self, messages: list[dict[str, Any]]) -> str:
        prompt = next(m["content"] for m in reversed(messages) if m["role"] == "user")
        clip_id, day = next((i, d) for i, d in enumerate(_DAYS, 1) if d in prompt)
        if day in self.bad:
            if isinstance(self.bad[day], Exception):
                raise self.bad[day]
            return self.bad[day]
        return f'{{"shots": [{{"clip_id": {clip_id}, "in_s": 0, "out_s": 5}}]}}'

    def run(self, messages: list[dict[str, Any]], tools: list[dict[str, Any]]) -> AgentStep:
        return AgentStep(content="", tool_calls=[])


def _generate(llm: LLM, mode: str = "staged", **kwargs: Any) -> Any:
    director = CutDirector(llm, Retriever(), mode=mode)  # type: ignore[arg-type]
    return director.generate(RoughCutRequest(), [], "剪一条", **kwargs)


def _failed(plan: CutPlan) -> dict[str, str]:
    return {f.date: f.reason for f in plan.failed_days}


def test_failed_days_stay_marked_and_the_rest_still_exports() -> None:
    llm = LLM(d2="", d3=TruncatedReply("cut off"))
    partials: list[CutPlan] = []
    result = _generate(llm, on_partial=partials.append)

    plan = result.plan
    assert [s.clip_id for s in plan.shots] == [1]
    assert _failed(plan) == {"2026-04-26": "模型返回空回复", "2026-04-27": "回复超出长度上限被截断"}
    assert partials[-1].failed_days == plan.failed_days  # saved as it happens
    assert CutPlan(**plan.model_dump()).failed_days == plan.failed_days
    assert "2026-04-26、2026-04-27" in result.assistant_text

    md = to_shotlist_markdown(plan)
    assert "## 2026-04-26\n\n**生成失败**：模型返回空回复" in md
    assert md.index("## 2026-04-25") < md.index("## 2026-04-26") < md.index("## 2026-04-27")

    shots = [s.model_copy(update={"clip_path": "/x/a.mov"}) for s in plan.shots]
    media = {"/x/a.mov": MediaInfo(width=1920, height=1080, rate=Fraction(30), frames=1800)}
    xml = build_fcpxml(plan.model_copy(update={"shots": shots}), media, "p")
    assert "2026-04-25" in xml and "2026-04-26" not in xml


def test_every_day_failing_still_returns_the_markers() -> None:
    result = _generate(LLM(d1="nope", d2="nope", d3='{"shots": []}'))
    assert result.plan.shots == []
    assert list(_failed(result.plan)) == _DAYS
    assert _failed(result.plan)["2026-04-25"] == "模型回复无法解析"
    assert _failed(result.plan)["2026-04-27"] == "没有可用的镜头"
    assert "生成分镜表失败" in result.assistant_text
    assert to_shotlist_markdown(result.plan).count("生成失败") == 3


def test_asking_again_replaces_the_marker_and_keeps_the_others() -> None:
    prior = _generate(LLM(d2="", d3="")).plan
    director = CutDirector(LLM(d3=""), Retriever(), mode="staged")  # type: ignore[arg-type]
    plan = director.generate(RoughCutRequest(), [], "重做", prior_plan=prior).plan
    assert [s.clip_id for s in plan.shots] == [1, 2]
    assert list(_failed(plan)) == ["2026-04-27"]


def test_a_marker_from_an_earlier_turn_survives_a_turn_about_other_days() -> None:
    prior = CutPlan(failed_days=[FailedDay(date="2026-04-20", reason="x")])
    director = CutDirector(LLM(), Retriever(), mode="staged")  # type: ignore[arg-type]
    plan = director.generate(RoughCutRequest(), [], "剪", prior_plan=prior).plan
    assert _failed(plan) == {"2026-04-20": "x"}


def test_why_the_agent_loop_fell_back_is_logged_and_shown(caplog: Any) -> None:
    progress: list[str] = []
    with caplog.at_level(logging.WARNING):
        _generate(LLM(), mode="agent", on_progress=progress.append)
    assert any("模型返回空回复" in line for line in progress)
    assert "fell back" in caplog.text and "模型返回空回复" in caplog.text

    class Broken(LLM):
        def run(self, messages: Any, tools: Any) -> AgentStep:
            raise TruncatedReply("cut off")

    progress.clear()
    _generate(Broken(), mode="agent", on_progress=progress.append)
    assert any("截断" in line for line in progress)
