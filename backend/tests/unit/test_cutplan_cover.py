"""Cover placement rules, the director wiring, and the shot-list marks."""

from __future__ import annotations

from cutfinder.cutplan.cover import place_covers
from cutfinder.cutplan.director import CutDirector
from cutfinder.cutplan.format import to_shotlist_markdown
from cutfinder.domain.models import ClipDetail, CutPlan, RoughCutRequest, Shot


def _a(clip_id: int, in_s: float, out_s: float, date: str = "2026-05-01") -> Shot:
    return Shot(clip_id=clip_id, roll="a", in_s=in_s, out_s=out_s, clip_date=date, chapter=date)


def _c(clip_id: int, at: float | None, length: float = 3.0, date: str = "2026-05-01",
       in_s: float = 0.0) -> Shot:
    return Shot(clip_id=clip_id, roll="b", in_s=in_s, out_s=in_s + length, clip_date=date,
                placement="cover", cover_at_s=at)


def _b(clip_id: int, date: str = "2026-05-01") -> Shot:
    return Shot(clip_id=clip_id, roll="b", in_s=0, out_s=4, clip_date=date)


def _place(shots: list[Shot], details: dict[int, ClipDetail] | None = None) -> list[Shot]:
    return place_covers(shots, details or {})


def _rows(shots: list[Shot]) -> list[tuple[int, str, float | None, float, float]]:
    return [(s.clip_id, s.placement, s.cover_at_s, s.in_s, s.out_s) for s in shots]


def test_speaker_is_seen_first_and_covers_never_overlap() -> None:
    placed = _place([_a(1, 10, 30), _c(2, 10.0), _c(3, 13.0)])
    # First cover held back to 2 s after the passage starts; the second after it.
    assert [s.cover_at_s for s in placed[1:]] == [12.0, 15.0]


def test_cover_runs_across_a_jump_cut_and_is_listed_under_the_shot_it_starts_in() -> None:
    placed = _place([_a(1, 0, 5), _a(1, 8, 20), _c(2, 4.0, length=4)])
    assert _rows(placed)[1:] == [(2, "cover", 4.0, 0.0, 4.0), (1, "standalone", None, 8.0, 20.0)]


def test_cover_time_picks_the_split_shot_that_holds_it() -> None:
    placed = _place([_a(1, 0, 5), _a(1, 8, 20), _c(2, 10.0)])
    assert [s.clip_id for s in placed] == [1, 1, 2]
    assert placed[2].cover_at_s == 10.0


def test_cover_is_trimmed_or_moved_back_at_the_end_of_a_passage() -> None:
    assert _rows(_place([_a(1, 0, 10), _c(2, 8.0)]))[1] == (2, "cover", 8.0, 0.0, 2.0)
    assert _rows(_place([_a(1, 0, 10), _c(2, 9.5)]))[1] == (2, "cover", 7.0, 0.0, 3.0)


def test_no_room_falls_back_to_standalone_after_the_passage() -> None:
    placed = _place([_a(1, 0, 2.5), _c(2, 0.0), _b(3), _a(4, 0, 9)])
    assert [(s.clip_id, s.placement) for s in placed] == [
        (1, "standalone"), (2, "standalone"), (3, "standalone"), (4, "standalone")]
    assert (placed[1].in_s, placed[1].out_s, placed[1].cover_at_s) == (0.0, 3.0, None)


def test_covers_stay_within_their_date_and_need_a_narration_shot() -> None:
    d2 = "2026-05-02"
    placed = _place([_c(9, 1.0), _a(1, 0, 4), _c(2, 3.0, length=10), _a(3, 0, 20, d2), _c(4, 3.0)])
    assert [(s.clip_id, s.placement) for s in placed] == [
        (9, "standalone"), (1, "standalone"), (2, "cover"), (3, "standalone"), (4, "standalone")]
    assert placed[2].out_s == 2.0  # cut at the end of day one


def test_standalone_broll_ends_the_passage() -> None:
    placed = _place([_a(1, 0, 6), _b(2), _a(3, 0, 6), _c(4, 5.0, length=4)])
    assert [s.clip_id for s in placed] == [1, 2, 3, 4]
    assert (placed[3].cover_at_s, placed[3].out_s) == (2.0, 4.0)


def _detail(clip_id: int, roll: str, time: str, duration: float, source: str = "embedded") -> ClipDetail:
    return ClipDetail(clip_id=clip_id, roll=roll, capture_time=time, duration_s=duration,
                      date_source=source, source_path=f"/v/{clip_id}.MP4")


def _cameras(b_start: str, source: str = "embedded") -> dict[int, ClipDetail]:
    return {1: _detail(1, "a", "2026-05-01T04:00:00+00:00", 60),
            2: _detail(2, "b", b_start, 30, source)}


def test_second_camera_in_point_follows_capture_time() -> None:
    # B started 5 s after A: the A moment at 12 s is 7 s into B.
    placed = _place([_a(1, 0, 40), _c(2, 12.0, in_s=1.0)], _cameras("2026-05-01T04:00:05+00:00"))
    assert _rows(placed)[1] == (2, "cover", 12.0, 7.0, 10.0)
    # Stable when the saved plan goes through the rules again.
    assert _place(placed, _cameras("2026-05-01T04:00:05+00:00")) == placed


def test_second_camera_that_starts_inside_the_window_moves_the_cover() -> None:
    placed = _place([_a(1, 0, 40), _c(2, 12.0)], _cameras("2026-05-01T04:00:13+00:00"))
    assert _rows(placed)[1] == (2, "cover", 13.0, 0.0, 3.0)


def test_unrelated_or_untrusted_times_keep_the_models_in_point() -> None:
    for details in (_cameras("2026-05-01T05:00:00+00:00"),
                    _cameras("2026-05-01T04:00:05+00:00", source="file")):
        placed = _place([_a(1, 0, 40), _c(2, 12.0, in_s=1.0)], details)
        assert _rows(placed)[1] == (2, "cover", 12.0, 1.0, 4.0)


class _Retriever:
    def __init__(self, details: dict[int, ClipDetail]) -> None:
        self.details = details

    def search_footage(self, **_: object) -> list[object]:
        return []

    def get_clip_detail(self, clip_id: int) -> ClipDetail | None:
        return self.details.get(clip_id)


def test_build_plan_counts_only_the_primary_storyline_and_round_trips() -> None:
    director = CutDirector(None, _Retriever(_cameras("2026-05-01T09:00:00+00:00")))  # type: ignore[arg-type]
    request = RoughCutRequest(target_min_s=15, target_max_s=25)
    plan = director._build_plan({"shots": [
        {"clip_id": 1, "in_s": 0, "out_s": 20, "chapter": "d"},
        {"clip_id": 2, "in_s": 0, "out_s": 6, "chapter": "d", "placement": "cover", "cover_at_s": 8},
    ]}, request, {})
    assert (plan.total_s, plan.within_target) == (20.0, True)
    assert (plan.shots[1].placement, plan.shots[1].cover_at_s) == ("cover", 8.0)
    # A refine turn rebuilds from the stored plan without losing the cover.
    again = director._build_plan({"shots": [director._shot_to_dict(s) for s in plan.shots]}, request, {})
    assert again.shots == plan.shots

    markdown = to_shotlist_markdown(plan)
    assert "B-roll（盖在第 1 行上，自 00:00:08.000）" in markdown


def test_plan_saved_before_covers_loads_as_standalone() -> None:
    old = CutPlan.model_validate({"shots": [{"clip_id": 2, "roll": "b", "in_s": 0, "out_s": 3}]})
    assert (old.shots[0].placement, old.shots[0].cover_at_s) == ("standalone", None)
