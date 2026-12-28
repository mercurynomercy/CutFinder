"""Finding footage and CutFinder's effects on a Final Cut Pro timeline."""

from __future__ import annotations

import xml.etree.ElementTree as ET
from fractions import Fraction
from pathlib import Path

import pytest

from cutfinder.cutplan.fcp_timeline import (
    COMPOUND,
    HIDDEN,
    NO_VIDEO,
    NOTE,
    RETIMED,
    TAKEN,
    EffectRecord,
    open_project,
)
from tests.unit.fcp_sample import KEY1, KEY2, RECORD, XML, F, record_of, sample, t


def _spans(first: int, last: int) -> tuple[list[tuple[Fraction, Fraction]], set[str]]:
    timeline = sample()
    pieces, problems = timeline.pieces(first * F, last * F, timeline.effects(record_of))
    return [(p.start / F, (p.start + p.dur) / F) for p in pieces], problems


def test_only_visible_moving_picture_is_usable() -> None:
    assert _spans(0, 300) == ([(0, 90), (137, 300)], {TAKEN})        # a title does not hide the picture
    assert _spans(320, 500) == ([(320, 360), (450, 500)], {HIDDEN})
    assert _spans(600, 1000) == ([(860, 1000)], {COMPOUND, RETIMED, NO_VIDEO})
    assert _spans(380, 440) == ([], {HIDDEN})


def test_pieces_know_their_place_in_the_file() -> None:
    timeline = sample()
    (a,), _ = timeline.pieces(200 * F, 210 * F, [])
    assert a.clip.path == Path("/v/素材/a.mp4") and a.source_s == pytest.approx(float(230 * F))  # timecode taken off
    (b,), _ = timeline.pieces(500 * F, 510 * F, [])
    assert b.clip.path == Path("/v/b.mp4") and b.source_s == pytest.approx(10 + float(200 * F))


def test_transitions_are_left_alone() -> None:
    xml = XML.replace('<ref-clip', f'<transition name="叠化" offset="{t(590 * F)}" duration="{t(20 * F)}"/><ref-clip')
    pieces, _ = sample(xml).pieces(500 * F, 600 * F, [])
    assert [(p.start / F, p.dur / F) for p in pieces] == [(500, 90)]


def test_effects_are_recognised_with_their_sounds_and_zoom() -> None:
    timeline = sample()
    (effect,) = timeline.effects(record_of)
    assert (effect.key, effect.start / F, effect.dur / F, effect.record) == (KEY1, 90, 47, RECORD)
    assert [s.get("name") for s in effect.sounds] == ["Impact Knock"]       # the user's own laugh stays theirs
    assert len(timeline.zoom_keys(effect.clip, effect)) == 6
    assert timeline.zoom_keys(timeline.clips[-1], effect) == []


def test_the_note_is_enough_when_the_media_were_moved() -> None:
    xml = XML.replace(f"/lib/2026-01-01/effects/a/overlays/{KEY1}.mov", "/v/moved.mov").replace(
        f'offset="{t(100 + 120 * F)}" duration="{t(47 * F)}"/>',
        f'offset="{t(100 + 120 * F)}" duration="{t(47 * F)}"><note>{NOTE}{KEY2}</note></asset-clip>')
    (effect,) = sample(xml).effects(record_of)
    assert effect.key == KEY2 and effect.record == EffectRecord()


def test_a_noted_sound_belongs_to_its_effect_only() -> None:
    xml = XML.replace('name="Laugh" offset', 'name="Laugh" x="" offset').replace(
        f'offset="{t(100 + 122 * F)}" duration="{t(20 * F)}"/>',
        f'offset="{t(100 + 122 * F)}" duration="{t(20 * F)}"><note>{NOTE}{KEY1}</note></asset-clip>')
    (effect,) = sample(xml).effects(record_of)
    assert [s.get("name") for s in effect.sounds] == ["Impact Knock", "Laugh"]


def test_what_the_user_changed_is_noticed() -> None:
    timeline = sample()
    effects = timeline.effects(record_of)
    first, graded, *_, scaled = timeline.clips
    assert [timeline.is_reframed(c, effects) for c in (first, graded, scaled)] == [False, False, True]
    assert [timeline.is_graded(c) for c in (first, graded, scaled)] == [False, True, False]
    # A zoom made stronger by hand is the user's.
    changed = sample(XML.replace("1.6 1.6", "1.9 1.9"))
    effects = changed.effects(record_of)
    assert changed.zoom_keys(changed.clips[0], effects[0]) == [] and changed.is_reframed(changed.clips[0], effects)


def test_a_timeline_starting_at_one_hour() -> None:
    xml = XML.replace('tcStart="0s"', 'tcStart="3600s"')
    for n in (0, 300, 600, 700, 800, 860):
        xml = xml.replace(f'offset="{t(n * F) if n else "0s"}"', f'offset="{t(3600 + n * F)}"')
    timeline = sample(xml)
    assert timeline.tc_start == 3600 and [c.start / F for c in timeline.clips] == [0, 300, 600, 700, 800, 860]


def test_unknown_project() -> None:
    assert open_project(ET.fromstring(XML), "事件", "没有") is None
