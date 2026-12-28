"""Rules for where effects may go, and for what a library effect may look like."""

from __future__ import annotations

import pytest

from cutfinder.domain.models import EffectCue, Shot
from cutfinder.effects.catalog import FALLBACK, TEMPLATES, builtin, clean_params, clean_text, variant
from cutfinder.effects.placement import MAX_PER_MINUTE, fit_beat, place_effects, visible_windows


def _a(clip: int, in_s: float, out_s: float) -> Shot:
    return Shot(clip_id=clip, roll="a", in_s=in_s, out_s=out_s, clip_date="2026-09-13")


def _cover(at: float, length: float) -> Shot:
    return Shot(clip_id=9, roll="b", in_s=0, out_s=length, placement="cover", cover_at_s=at, clip_date="2026-09-13")


def _cue(clip: int, at: float, dur: float = 2.0, effect: str = "punch-in", origin: str = "auto") -> EffectCue:
    return EffectCue(key=f"{clip}-{at}", effect=effect, template="punch-in", clip_id=clip, at_s=at, dur_s=dur,
                     origin=origin)  # type: ignore[arg-type]


def test_visible_windows_skip_covers_that_run_over_a_cut() -> None:
    shots = [_a(1, 10, 20), _cover(16, 6), _a(2, 0, 10), Shot(clip_id=3, roll="photo", in_s=0, out_s=3)]
    windows = [(w.shot, w.start_s, w.end_s, w.offset_s) for w in visible_windows(shots)]
    # The cover hides 6..12 on the timeline: the end of clip 1 and the start of clip 2.
    assert windows == [(0, 10, 16, 0), (2, 2, 10, 12)]


def test_effects_follow_their_clip_through_a_new_shot_list() -> None:
    cue = _cue(1, 14)
    before = place_effects([_a(1, 10, 20)], [cue])
    after = place_effects([_a(2, 0, 30), _a(1, 13, 20)], [cue])
    assert (before[0].shot, before[0].timeline_s) == (0, 4)
    assert (after[0].shot, after[0].timeline_s) == (1, 31)     # same moment, new place


def test_effects_that_do_not_fit_are_left_out() -> None:
    shots = [_a(1, 10, 20), _cover(16, 3)]
    assert place_effects(shots, [_cue(1, 19)]) == []       # past the out point
    assert place_effects(shots, [_cue(1, 15)]) == []       # half under the cover
    assert place_effects(shots, [_cue(4, 12)]) == []       # clip no longer used


def test_effects_never_overlap_and_the_first_one_wins() -> None:
    placed = place_effects([_a(1, 0, 60)], [_cue(1, 20), _cue(1, 21, effect="screen-shake"),
                                            _cue(1, 25, effect="screen-shake"), _cue(1, 27, effect="screen-shake")])
    assert [p.cue.at_s for p in placed] == [20, 27]


def test_the_same_effect_does_not_come_back_right_away() -> None:
    placed = place_effects([_a(1, 0, 120)], [_cue(1, 0), _cue(1, 30), _cue(1, 60)])
    assert [p.cue.at_s for p in placed] == [0, 60]


def test_density_is_capped_per_minute() -> None:
    effects = list(TEMPLATES)
    cues = [_cue(1, t, effect=effects[n % len(effects)]) for n, t in enumerate(range(0, 180, 7))]
    starts = [p.timeline_s for p in place_effects([_a(1, 0, 200)], cues)]
    assert len(starts) >= 2 * MAX_PER_MINUTE
    assert all(sum(s <= t < s + 60 for t in starts) <= MAX_PER_MINUTE for s in starts)


def test_the_users_effects_ignore_the_limits_but_never_overlap() -> None:
    shots = [_a(1, 0, 60)]
    mine = [_cue(1, at, origin="user") for at in (0, 2, 5, 8, 11, 14)]          # six a minute, side by side
    assert len(place_effects(shots, mine)) == 6
    # An automatic one stays next to the user's, and gives way only where they overlap.
    placed = place_effects(shots, [_cue(1, 20), _cue(1, 40), _cue(1, 23, origin="user"), _cue(1, 41, origin="user")])
    assert [p.cue.at_s for p in placed] == [20, 23, 41]
    assert len(place_effects(shots, [_cue(1, 5, origin="user"), _cue(1, 6, origin="user")])) == 1
    assert place_effects(shots, [_cue(1, 59, origin="user")]) == []             # still has to fit the shot


def test_fit_beat_moves_a_little_but_not_away_from_the_moment() -> None:
    window = visible_windows([_a(1, 10, 20)])[0]
    assert fit_beat(window, 12, 2) == 12
    assert fit_beat(window, 19, 2) == 18
    assert fit_beat(window, 19.9, 2) is None
    assert fit_beat(window, 12, 11) is None


def test_every_template_is_usable() -> None:
    assert len(TEMPLATES) == 26
    for template in TEMPLATES.values():
        assert template.name and template.use_when and template.sfx
        assert clean_params(template.id, {}) == dict(template.params)
        assert TEMPLATES[FALLBACK].dur_s <= template.dur_s
        assert max(s.offset_s for s in template.sfx) < template.dur_s


def test_params_are_checked() -> None:
    params = clean_params("question-head", {"mark": "怒怒怒", "color": "red", "zoom": 9, "path": "/etc/passwd"})
    assert params == {"mark": "怒怒", "color": "#46BEFF", "zoom": 2.0}


@pytest.mark.parametrize(("raw", "clean"), [("太硬了！😂\n", "太硬了！"), (None, ""), ("一二三四五六七八九十一二三四", "一二三四五六七八九十一二")])
def test_captions_only_keep_what_the_font_can_draw(raw: str | None, clean: str) -> None:
    assert clean_text(raw) == clean


def test_a_new_effect_is_a_new_look_of_a_template() -> None:
    angry = variant("exclaim-head", "怒字大头", ["生气"], {"mark": "怒"})
    assert angry is not None
    assert (angry.template, angry.params["mark"]) == ("exclaim-head", "怒")
    assert angry.id == variant("exclaim-head", "换个名字", [], {"mark": "怒"}).id  # type: ignore[union-attr]
    assert variant("exclaim-head", "一样", [], {}) is None
    assert variant("explode", "没有这种", [], {"mark": "怒"}) is None
    assert builtin(TEMPLATES["punch-in"]).id == "punch-in"
