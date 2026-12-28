"""EffectsService: picking, reuse, survival across turns, clean-up and export."""

from __future__ import annotations

import json
import threading
from pathlib import Path
from typing import Any

import pytest

from cutfinder.adapters.sqlite_cutplan import MemoryCutSessionStore
from cutfinder.domain.models import ClipBrief, ClipDetail, CutPlan, EffectDef, Segment, SessionEffects, Shot
from cutfinder.effects.catalog import variant
from cutfinder.effects.library import EffectLibrary
from cutfinder.pipeline.effects_service import EffectsService
from cutfinder.ports.effects import EffectUnavailable, Line, Moment, NewEffect, Rendered, RenderJob


class FakePicker:
    """Puts *effects* on the lines in turn; records what it was asked."""

    def __init__(self, effects: list[str], new: list[NewEffect] | None = None) -> None:
        self.effects, self.new = effects, new or []
        self.asked: list[list[str]] = []
        self.offered: list[list[str]] = []
        self.verdicts: dict[str, str | None] = {}

    def pick(self, lines: list[Line], effects: list[EffectDef]) -> tuple[list[Moment], list[NewEffect]]:
        self.asked.append([line.text for line in lines])
        self.offered.append([e.id for e in effects])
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


def test_a_switched_off_effect_is_neither_offered_nor_used(tmp_path: Path) -> None:
    s = Setup(tmp_path, FakePicker(["punch-in", "screen-shake"]))       # answers with it all the same
    s.service.library.set_enabled("punch-in", False)
    s.update(s.shot(1, 0, 60))
    assert "punch-in" not in s.picker.offered[0] and "screen-shake" in s.picker.offered[0]
    assert [j.template for j in s.renderer.jobs] == ["screen-shake"]


def test_a_switched_off_effect_is_no_fallback(tmp_path: Path) -> None:
    s = Setup(tmp_path, FakePicker(["bighead-track"]))
    s.renderer.unavailable = {"bighead-track"}
    s.service.library.set_enabled("punch-in", False)
    s.update(s.shot(2, 0, 10))
    assert s.store.get_effects(s.sid).cues == []


@pytest.mark.parametrize("off", ["template", "variant"])
def test_no_new_effect_gets_around_the_switch(tmp_path: Path, off: str) -> None:
    new = NewEffect("angry", "exclaim-head", "怒字大头", ["生气"], {"mark": "怒"})
    s = Setup(tmp_path, FakePicker(["angry"], [new]))
    made = variant(new.template, new.name, new.use_when, new.params)
    assert made is not None
    if off == "variant":
        s.service.library.add(made)
    s.service.library.set_enabled(made.id if off == "variant" else "exclaim-head", False)
    s.update(s.shot(2, 0, 10))
    assert s.renderer.jobs == []


def test_switching_off_leaves_an_effect_out_of_the_export_until_it_is_back(tmp_path: Path) -> None:
    s = Setup(tmp_path, FakePicker(["punch-in", "screen-shake"]))
    plan = s.update(s.shot(1, 0, 60))
    s.service.library.set_enabled("punch-in", False)
    assert [c.at_s for c in s.service.for_export(s.sid, plan)[0]] == [40]
    s.update(s.shot(1, 0, 60), s.shot(2, 0, 10))            # a turn in between does not forget it
    assert "突然推镜" not in s.steps[-1]
    s.service.library.set_enabled("punch-in", True)
    assert 5 in [c.at_s for c in s.service.for_export(s.sid, plan)[0]]


def test_with_everything_switched_off_the_lines_stay_new(tmp_path: Path) -> None:
    s = Setup(tmp_path, FakePicker(["punch-in"]))
    for effect in s.service.library.load():
        s.service.library.set_enabled(effect.id, False)
    s.update(s.shot(2, 0, 10))
    assert s.picker.asked == [] and s.store.get_effects(s.sid).seen == []
    s.service.library.set_enabled("punch-in", True)
    s.update(s.shot(2, 0, 10))
    assert len(s.renderer.jobs) == 1


# ── what the user decides ────────────────────────────────────────


def _mine(s: Setup, n: int = 0) -> str:
    """Turn the *n*-th stored effect into one the user asked for; returns its key."""
    stored = s.store.get_effects(s.sid)
    cues = [c.model_copy(update={"origin": "user"}) if i == n else c for i, c in enumerate(stored.cues)]
    s.store.save_effects(s.sid, stored.model_copy(update={"cues": cues}))
    return cues[n].key


def test_effects_stored_before_these_fields_still_load() -> None:
    old = {"cues": [{"key": "k", "effect": "punch-in", "template": "punch-in", "clip_id": 1, "at_s": 1, "dur_s": 1}], "seen": []}
    loaded = SessionEffects(**old)  # type: ignore[arg-type]
    assert loaded.cues[0].origin == "auto" and loaded.blocked == []


def test_the_shot_list_shows_what_the_export_carries(tmp_path: Path) -> None:
    s = Setup(tmp_path, FakePicker(["punch-in", "caption-haha"]))
    plan = s.update(s.shot(2, 5.5, 10), s.shot(1, 0, 60))
    items = s.service.applied(s.sid, plan)
    assert [(i["shot"], i["name"], i["timeline_s"], i["text"]) for i in items] == [
        (2, "突然推镜+花字", 9.5, "花字"), (2, "满屏哈哈哈", 44.5, "")]
    assert len(items) == len(s.service.for_export(s.sid, plan)[0]) and Path(items[0]["preview"]).is_file()
    Path(s.store.get_effects(s.sid).cues[0].overlay).unlink()
    assert len(s.service.applied(s.sid, plan)) == len(s.service.for_export(s.sid, plan)[0]) == 1


def test_a_deleted_effect_never_comes_back_by_itself(tmp_path: Path) -> None:
    s = Setup(tmp_path, FakePicker(["punch-in", "screen-shake"]))
    plan = s.update(s.shot(1, 0, 60))
    s.service.remove(s.sid, s.service.applied(s.sid, plan)[0]["key"])
    assert [c.at_s for c in s.service.for_export(s.sid, plan)[0]] == [40]

    s.update(s.shot(2, 0, 10))                       # the clip leaves the cut, and what was seen of it is forgotten
    plan = s.update(s.shot(1, 0, 60), s.shot(2, 0, 10))
    assert s.picker.asked[-1] == ["好好笑啊"]
    assert 5 not in [c.at_s for c in s.service.for_export(s.sid, plan)[0]]
    with pytest.raises(KeyError):
        s.service.remove(s.sid, "nope")


def test_the_users_effect_survives_its_clip_leaving_the_cut(tmp_path: Path) -> None:
    s = Setup(tmp_path, FakePicker(["screen-shake"]))
    s.update(s.shot(1, 0, 20), s.shot(2, 0, 10))
    key = _mine(s)
    plan = s.update(s.shot(2, 0, 10))
    assert key not in [i["key"] for i in s.service.applied(s.sid, plan)]
    plan = s.update(s.shot(1, 0, 20), s.shot(2, 0, 10))
    assert key in [i["key"] for i in s.service.applied(s.sid, plan)]


def test_the_users_effect_is_made_again_as_it_was(tmp_path: Path) -> None:
    s = Setup(tmp_path, FakePicker(["screen-shake"]))
    plan = s.update(s.shot(2, 0, 10))
    key = _mine(s)
    Path(s.store.get_effects(s.sid).cues[0].overlay).unlink()
    s.picker.effects = ["punch-in"]
    s.renderer.unavailable = {"screen-shake"}        # not replaced by the plain one, and not forgotten
    s.update(s.shot(2, 0, 10))
    assert s.service.applied(s.sid, plan) == [] and s.store.get_effects(s.sid).cues[0].effect == "screen-shake"
    s.renderer.unavailable = set()
    s.update(s.shot(2, 0, 10))
    assert [(i["key"], i["effect"]) for i in s.service.applied(s.sid, plan)] == [(key, "screen-shake")]
    assert len(s.picker.asked) == 1


def test_deleting_waits_for_a_turn_that_is_saving(tmp_path: Path) -> None:
    s = Setup(tmp_path, FakePicker(["punch-in", "screen-shake"]))
    s.update(s.shot(1, 0, 60))
    key = s.store.get_effects(s.sid).cues[0].key
    deleting = threading.Thread(target=s.service.remove, args=(s.sid, key))
    pick = s.picker.pick

    def pick_while_deleting(*args: Any) -> Any:
        deleting.start()
        deleting.join(.05)
        return pick(*args)

    s.picker.pick = pick_while_deleting  # type: ignore[method-assign]
    s.update(s.shot(1, 0, 60), s.shot(2, 0, 10))
    deleting.join()
    assert key not in [c.key for c in s.store.get_effects(s.sid).cues]


# ── previews on demand ───────────────────────────────────────────


class Footage:
    """Clips on disk: ``(roll, seconds)`` each."""

    def __init__(self, tmp_path: Path, *clips: tuple[str, float]) -> None:
        self.clips, self.folder = clips, tmp_path

    def search_footage(self) -> list[ClipBrief]:
        return [ClipBrief(clip_id=n, roll=roll, duration_s=s) for n, (roll, s) in enumerate(self.clips)]

    def get_clip_detail(self, clip_id: int) -> ClipDetail:
        path = self.folder / f"{clip_id}.mp4"
        path.write_bytes(b"original")
        return ClipDetail(clip_id=clip_id, roll=self.clips[clip_id][0], source_path=str(path),
                          segments=[Segment(start_s=9, end_s=12, text="这句最长")] if self.clips[clip_id][0] == "a" else [])


def _with_footage(tmp_path: Path, *clips: tuple[str, float]) -> Setup:
    s = Setup(tmp_path, FakePicker([]))
    s.service._retriever = Footage(tmp_path, *clips)  # type: ignore[assignment]
    return s


def test_a_missing_preview_is_made_from_the_library(tmp_path: Path) -> None:
    s = _with_footage(tmp_path, ("photo", 9), ("b", 30), ("a", 1), ("a", 10))
    s.service.make_preview("punch-in")
    job = s.renderer.jobs[0]
    assert job.clip_path.name == "3.mp4" and job.at_s == pytest.approx(10 - 1.6)       # talking, long enough
    folder = s.root / "library/builtin/punch-in"
    assert (folder / "preview.mp4").is_file() and (folder / "poster.jpg").is_file()
    assert not job.out_dir.exists() and job.clip_path.read_bytes() == b"original"
    s.service.make_preview("punch-in")
    assert len(s.renderer.jobs) == 1


def test_the_mind_theater_shows_footage_of_what_is_said(tmp_path: Path) -> None:
    s = Setup(tmp_path, FakePicker(["mind-theater"]))
    s.segments = {1: [Segment(start_s=5, end_s=8, text="看人家做的Ribs就馋")], 2: [Segment(start_s=2, end_s=5, text="没什么")]}
    ribs = tmp_path / "ribs.mp4"
    ribs.write_bytes(b"original")
    s.search_footage = lambda: [ClipBrief(clip_id=7, roll="b", duration_s=9, tags=["海边"]),  # type: ignore[attr-defined]
                                ClipBrief(clip_id=8, roll="b", duration_s=9, tags=["ribs", "餐厅"]),
                                ClipBrief(clip_id=9, roll="a", duration_s=9, tags=["ribs", "人家"])]
    talking = s.get_clip_detail
    s.get_clip_detail = lambda clip_id: (  # type: ignore[method-assign]
        ClipDetail(clip_id=8, roll="b", library_path=str(ribs)) if clip_id == 8 else talking(clip_id))
    s.update(s.shot(1, 0, 20))
    assert s.renderer.jobs[0].scene == (ribs, 3.0)
    s.update(s.shot(2, 0, 10), sid=s.store.create_session().id)
    assert s.renderer.jobs[1].scene is None                    # nothing related in the library


def test_a_mind_theater_preview_borrows_another_clip(tmp_path: Path) -> None:
    s = _with_footage(tmp_path, ("b", 30), ("a", 10))
    s.service.make_preview("mind-theater")
    job = s.renderer.jobs[0]
    assert job.clip_path.name == "1.mp4" and job.scene == (tmp_path / "0.mp4", 13.5)


def test_a_preview_that_cannot_be_made_says_why(tmp_path: Path) -> None:
    s = _with_footage(tmp_path, *[("a", 10.0)] * 30)
    s.renderer.unavailable = {"punch-in"}
    with pytest.raises(EffectUnavailable, match="试了 10 条素材"):
        s.service.make_preview("punch-in")
    with pytest.raises(EffectUnavailable, match="还没有可用的视频"):
        _with_footage(tmp_path, ("photo", 0)).service.make_preview("punch-in")
    with pytest.raises(KeyError):
        s.service.make_preview("nope")
