"""EffectsService: picking, reuse, survival across turns, clean-up and export."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from cutfinder.adapters.sqlite_cutplan import MemoryCutSessionStore
from cutfinder.domain.models import ClipDetail, CutPlan, EffectDef, Segment, Shot
from cutfinder.effects.library import EffectLibrary
from cutfinder.pipeline.effects_service import EffectsService
from cutfinder.ports.effects import EffectUnavailable, Line, Moment, NewEffect, Rendered, RenderJob


class FakePicker:
    """Puts *effects* on the lines in turn; records what it was asked."""

    def __init__(self, effects: list[str], new: list[NewEffect] | None = None) -> None:
        self.effects, self.new = effects, new or []
        self.asked: list[list[str]] = []
        self.verdicts: dict[str, str | None] = {}

    def pick(self, lines: list[Line], effects: list[EffectDef]) -> tuple[list[Moment], list[NewEffect]]:
        self.asked.append([line.text for line in lines])
        return [Moment(n, self.effects[n % len(self.effects)], line.text[:2], "花字", 5) for n, line in enumerate(lines)], self.new

    def review(self, items: list[tuple[Path, str, str]], effects: list[EffectDef]) -> list[str | None]:
        return [self.verdicts.get(line, effect) for _, line, effect in items]


class FakeRenderer:
    def __init__(self) -> None:
        self.jobs: list[RenderJob] = []
        self.unavailable: set[str] = set()

    def frame(self, clip_path: Path, at_s: float, out: Path) -> Path:
        return out

    def render(self, job: RenderJob) -> Rendered:
        if job.template in self.unavailable:
            raise EffectUnavailable("no face")
        self.jobs.append(job)
        files = [job.out_dir / "overlays" / f"{job.key}.mov", job.out_dir / "previews" / f"{job.key}.mp4",
                 job.out_dir / "previews" / f"{job.key}.jpg"]
        for f in files:
            f.parent.mkdir(parents=True, exist_ok=True)
            f.write_bytes(b"x")
        return Rendered(files[0], files[1], files[2], [(0.0, 1.0, 0.0, 0.0), (0.1, 1.5, 3.0, 4.0)])


class Setup:
    def __init__(self, tmp_path: Path, picker: FakePicker, **options: Any) -> None:
        self.library_dir = tmp_path / "footage"
        self.root = tmp_path / "effects"
        self.sounds = tmp_path / "sounds"
        self.store, self.picker, self.renderer = MemoryCutSessionStore(), picker, FakeRenderer()
        self.segments = {1: [Segment(start_s=5, end_s=8, text="太硬了吧"), Segment(start_s=40, end_s=43, text="好好笑啊")],
                         2: [Segment(start_s=2, end_s=5, text="我就要吃")]}
        self.service = EffectsService(self.store, self, EffectLibrary(self.root), picker, self.renderer,  # type: ignore[arg-type]
                                      self.library_dir, sounds_dir=self.sounds, **options)
        self.steps: list[str] = []
        self.sid = self.store.create_session().id or 0

    def get_clip_detail(self, clip_id: int) -> ClipDetail:
        return ClipDetail(clip_id=clip_id, roll="a", segments=self.segments[clip_id])

    def shot(self, clip: int, in_s: float, out_s: float) -> Shot:
        path = self.library_dir / "2026-09-13" / "A-roll" / f"A-{clip}.MP4"
        path.parent.mkdir(parents=True, exist_ok=True)
        if not path.exists():
            path.write_bytes(b"original")
        return Shot(clip_id=clip, roll="a", in_s=in_s, out_s=out_s, clip_path=str(path), clip_date="2026-09-13")

    def update(self, *shots: Shot, sid: int | None = None) -> CutPlan:
        plan = CutPlan(shots=list(shots))
        self.service.update(sid or self.sid, plan, lambda text, lasting: self.steps.append(text))
        return plan

    def folder(self, clip: int) -> Path:
        return self.library_dir / "2026-09-13" / "effects" / f"A-{clip}"


def test_effects_land_next_to_the_footage(tmp_path: Path) -> None:
    s = Setup(tmp_path, FakePicker(["punch-in", "screen-shake"]))
    plan = s.update(s.shot(1, 0, 60))

    clips, notes = s.service.for_export(s.sid, plan)
    assert [(c.shot, c.at_s) for c in clips] == [(0, 5), (0, 40)]
    assert Path(clips[0].overlay).parent == s.folder(1) / "overlays"
    record = json.loads((s.folder(1) / "applied.json").read_text())
    assert [i["effect"] for i in record["items"]] == ["punch-in", "screen-shake"]
    assert (s.root / "library/builtin/punch-in/preview.mp4").is_file()
    assert "2" in s.steps[-1] and "00:05 突然推镜+花字 · 花字" in s.steps[-1]
    assert (s.library_dir / "2026-09-13/A-roll/A-1.MP4").read_bytes() == b"original"
    assert clips[0].sounds == [] and "Impact Knock" in notes[0]       # no Final Cut Pro sounds here


def test_a_rebuilt_shot_list_keeps_effects_and_only_new_lines_are_asked(tmp_path: Path) -> None:
    s = Setup(tmp_path, FakePicker(["punch-in", "screen-shake"]))
    s.update(s.shot(1, 0, 60))
    plan = s.update(s.shot(2, 0, 10), s.shot(1, 30, 60))      # reordered, trimmed, one clip added
    assert s.picker.asked == [["太硬了吧", "好好笑啊"], ["我就要吃"]]
    assert [(c.shot, c.at_s) for c in s.service.for_export(s.sid, plan)[0]] == [(0, 2), (1, 40)]

    plan = s.update(s.shot(1, 0, 60), s.shot(2, 0, 10))       # the first moment comes back
    assert len(s.picker.asked) == 2 and len(s.renderer.jobs) == 3
    # Punch-in at 5 and at 62: far enough apart for both.
    assert [c.at_s for c in s.service.for_export(s.sid, plan)[0]] == [5, 40, 2]


def test_renders_are_reused_between_sessions(tmp_path: Path) -> None:
    s = Setup(tmp_path, FakePicker(["punch-in"]))
    s.update(s.shot(2, 0, 10))
    other = s.store.create_session().id or 0
    plan = s.update(s.shot(2, 0, 10), sid=other)
    assert len(s.renderer.jobs) == 1
    assert s.service.for_export(other, plan)[0][0].keys[1] == (0.1, 1.5, 3.0, 4.0)


def test_unused_renders_are_deleted_unless_exported(tmp_path: Path) -> None:
    s = Setup(tmp_path, FakePicker(["punch-in", "screen-shake"]))
    plan = s.update(s.shot(1, 0, 60))
    exported = s.service.for_export(s.sid, plan)[0][:1]
    s.service.mark_exported(exported)
    foreign = s.folder(1).parent / "other"
    foreign.mkdir()
    (foreign / "applied.json").write_text(json.dumps({"items": [{"cache_key": "sample"}]}))

    s.store.delete_session(s.sid)
    s.service.clean_up()

    assert [str(p) for p in (s.folder(1) / "overlays").iterdir()] == [exported[0].overlay]
    assert len(json.loads((s.folder(1) / "applied.json").read_text())["items"]) == 1
    assert (foreign / "applied.json").is_file()


def test_empty_folders_go_with_the_last_render(tmp_path: Path) -> None:
    s = Setup(tmp_path, FakePicker(["punch-in"]))
    s.update(s.shot(2, 0, 10))
    s.store.delete_session(s.sid)
    s.service.clean_up()
    assert [p.name for p in (s.library_dir / "2026-09-13").iterdir()] == ["A-roll"]


def test_a_missing_effect_is_created_first_then_used(tmp_path: Path) -> None:
    new = NewEffect("angry", "exclaim-head", "怒字大头", ["生气"], {"mark": "怒"})
    s = Setup(tmp_path, FakePicker(["angry"], [new]))
    s.update(s.shot(2, 0, 10))
    assert s.renderer.jobs[0].params["mark"] == "怒"
    folder = next((s.root / "library/custom").iterdir())
    assert folder.name.startswith("exclaim-head-") and (folder / "preview.mp4").is_file()
    assert "怒字大头" in s.steps[-1]


def test_vision_can_swap_or_drop_a_pick(tmp_path: Path) -> None:
    picker = FakePicker(["punch-in", "screen-shake"])
    picker.verdicts = {"太硬了吧": "exclaim-head", "好好笑啊": None}
    s = Setup(tmp_path, picker)
    s.update(s.shot(1, 0, 60))
    assert [j.template for j in s.renderer.jobs] == ["exclaim-head"]


def test_an_effect_the_picture_cannot_carry_falls_back(tmp_path: Path) -> None:
    s = Setup(tmp_path, FakePicker(["bighead-track"]))
    s.renderer.unavailable = {"bighead-track"}
    s.update(s.shot(2, 0, 10))
    assert [c.effect for c in s.store.get_effects(s.sid).cues] == ["punch-in"]


def test_a_deleted_overlay_is_reported_then_made_again(tmp_path: Path) -> None:
    s = Setup(tmp_path, FakePicker(["punch-in"]), ui_language="en")
    plan = s.update(s.shot(2, 0, 10))
    Path(s.service.for_export(s.sid, plan)[0][0].overlay).unlink()
    clips, notes = s.service.for_export(s.sid, plan)
    assert clips == [] and notes[0].startswith("1 effects were left out")
    s.update(s.shot(2, 0, 10))
    assert len(s.service.for_export(s.sid, plan)[0]) == 1


def test_sounds_are_referenced_in_place(tmp_path: Path) -> None:
    s = Setup(tmp_path, FakePicker(["screen-shake"]))
    sound = s.sounds / "Impacts & Crashes/Impact Hit Reverb 01.caf"
    sound.parent.mkdir(parents=True)
    sound.write_bytes(b"x")
    plan = s.update(s.shot(2, 0, 10))
    clips, notes = s.service.for_export(s.sid, plan)
    assert clips[0].sounds == [(str(sound), 0, -6)] and notes == []


def test_switched_off_does_nothing(tmp_path: Path) -> None:
    s = Setup(tmp_path, FakePicker(["punch-in"]))
    plan = s.update(s.shot(2, 0, 10))
    off = EffectsService(s.store, s, EffectLibrary(s.root), s.picker, s.renderer, s.library_dir, enabled=False)  # type: ignore[arg-type]
    off.update(s.sid, CutPlan(shots=[s.shot(1, 0, 60)]), lambda *_: pytest.fail("no steps expected"))
    assert off.for_export(s.sid, plan) == ([], [])


def test_a_failing_model_never_breaks_the_turn(tmp_path: Path) -> None:
    s = Setup(tmp_path, FakePicker(["punch-in"]))
    s.picker.pick = lambda *_: (_ for _ in ()).throw(RuntimeError("server down"))  # type: ignore[method-assign]
    s.update(s.shot(2, 0, 10))
    assert "server down" in s.steps[-1]
    assert s.store.get_effects(s.sid).seen == []       # asked again next time
