"""Cover generator: frame filtering, variant planning, orchestration and export naming."""

from __future__ import annotations

import os
import time
from pathlib import Path
from typing import Any

import pytest
from PIL import Image, ImageDraw

from cutfinder.domain.models import (
    CoverItem,
    CoverRequest,
    CoverScene,
    CoverTitle,
    FrameScore,
    Segment,
    SubjectMask,
    TextBox,
    Transcript,
)
from cutfinder.pipeline import cover_generator
from cutfinder.pipeline.cover_generator import (
    CoverGenerator,
    export_covers,
    has_burned_text,
    plan_variants,
    prefilter,
    safe_name,
    select_people,
    spread,
)


@pytest.mark.parametrize(
    ("text", "y", "burned"),
    [
        ("Hello大家，我们现在在轮渡站", 0.02, True),   # subtitle
        ("Jun 21", 0.45, True),                        # date watermark mid-frame
        ("2026Jun 27", 0.4, True),
        ("2026.06.21", 0.8, True),
        ("7月13日", 0.5, True),
        ("CIRCULAR QUAY", 0.6, False),                 # a sign in the scene
        ("A", 0.05, False),                            # OCR noise
        ("Open 24 hours", 0.7, False),
    ],
)
def test_has_burned_text(text: str, y: float, burned: bool) -> None:
    assert has_burned_text([TextBox(text=text, y=y, height=0.05)]) is burned


def test_prefilter_drops_dark_blown_and_blurry_frames() -> None:
    stats = [(100.0, 120.0), (100.0, 5.0), (100.0, 250.0), (2.0, 120.0), (90.0, 100.0)]
    assert prefilter(stats) == [0, 4]
    assert prefilter([(100.0, 0.0)]) == []


def test_spread_takes_sharpest_of_each_bucket() -> None:
    stats = [(1.0, 0), (9.0, 0), (5.0, 0), (2.0, 0), (3.0, 0), (8.0, 0)]
    assert spread(list(range(6)), stats, 3) == [1, 2, 5]
    assert spread([0, 1], stats, 3) == [0, 1]


def _mask(name: str, area: float = 0.3, x: float = 0.5, top: bool = False, face: bool = True) -> SubjectMask:
    return SubjectMask(mask_path=name, area=area, x=x, top=top, bottom=True, face=face)


@pytest.mark.parametrize(
    ("area", "top", "ok"), [(0.3, False, True), (0.3, True, False), (0.02, False, False), (0.9, False, False)],
)
def test_select_people_needs_a_sensible_size_and_the_head_inside(area: float, top: bool, ok: bool) -> None:
    assert bool(select_people([_mask("m", area, top=top)])) is ok


def test_select_people_keeps_the_three_largest_left_to_right() -> None:
    masks = [
        _mask("d", 0.1, x=0.9), _mask("a", 0.2, x=0.1), _mask("c", 0.15, x=0.7),
        _mask("b", 0.25, x=0.4), _mask("passerby", 0.05, x=0.0, top=True),
    ]
    assert [m.mask_path for m in select_people(masks)] == ["a", "b", "c"]
    assert select_people([]) == []
    assert select_people([_mask("a"), _mask("b", top=True)]) == []  # never a clipped head
    assert select_people([_mask("a"), _mask("b", face=False)]) == []  # nobody seen from behind


def test_plan_variants_differ_and_never_repeat_a_frame_within_a_cover() -> None:
    scores = [FrameScore(frame=i * 30, scenic=i % 5, highlight=i % 7, subject=5) for i in range(30)]
    plans = plan_variants(scores, [0, 300], 3)

    assert len(plans) == 3
    assert [cut for _, cut, _ in plans] == [0, 300, 0]
    for background, cut, insets in plans:
        used = [background.frame, cut, *[s.frame for s in insets]]
        assert len(insets) == 3 and len(set(used)) == len(used)
    assert len({p[0].frame for p in plans}) == 3
    insets = [s.frame for _, _, picks in plans for s in picks]
    assert len(set(insets)) == len(insets)  # no inset repeats across covers


def test_plan_variants_prefers_cutouts_from_different_moments() -> None:
    scores = [FrameScore(frame=i * 30) for i in range(20)]
    plans = plan_variants(scores, [100, 101, 300], 2)
    assert [cut for _, cut, _ in plans] == [100, 300]


def test_plan_variants_with_tiny_pool_still_returns_every_variant() -> None:
    plans = plan_variants([FrameScore(frame=0), FrameScore(frame=1)], [], 4)
    assert len(plans) == 4
    assert all(cut is None and len(insets) <= 1 for _, cut, insets in plans)


def test_plan_variants_keeps_large_people_out_of_the_background() -> None:
    scores = [FrameScore(frame=0, scenic=9), FrameScore(frame=100, scenic=4)]
    assert plan_variants(scores, [], 1, frozenset({0}))[0][0].frame == 100


def test_safe_name() -> None:
    assert safe_name(' 吃/喝: "玩" ') == "吃 喝 玩"
    assert safe_name("///") == "cover"


def test_export_names_and_never_overwrites(tmp_path: Path) -> None:
    src = tmp_path / "src.bin"
    src.write_bytes(b"new")
    out = tmp_path / "out"
    out.mkdir()
    (out / "封面-周末-1280x720.png").write_bytes(b"old")
    files = {k: str(src) for k in ("1280x720.png", "1280x720.jpg", "2560x1440.jpg")}
    item = CoverItem(index=0, title="周末", preview_path=str(src), files=files)

    written = export_covers([item, item], out)

    assert (out / "封面-周末-1280x720.png").read_bytes() == b"old"
    assert [p.name for p in written[:3]] == [
        "封面-周末-1280x720 (1).png", "封面-周末-1280x720 (1).jpg", "封面-周末-2560x1440 (1).jpg",
    ]
    assert written[3].name == "封面-周末-1280x720 (2).png"


# ── orchestration ────────────────────────────────────────────────


@pytest.fixture(autouse=True)
def _video(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    (tmp_path / "v.mp4").write_bytes(b"video")
    monkeypatch.chdir(tmp_path)


class _Sampler:
    def sample(self, path: Path, out_dir: Path, interval_s: float, *, progress: Any = None) -> list[Path]:
        frames = []
        for i in range(120):
            im = Image.new("RGB", (192, 108), (120, 120, 120))
            draw = ImageDraw.Draw(im)
            for x in range(0, 192, 6):
                draw.line([(x, 0), (x, 107)], fill=(20 + i, 200, 40))
            p = out_dir / f"f_{i + 1:05d}.jpg"
            im.save(p)
            frames.append(p)
        progress(1.0)
        return frames


class _Analyzer:
    def __init__(self, burned: bool = False, people: Any = None) -> None:
        self._burned = burned
        # Frame number -> masks; by default everyone is alone.
        self._people = people or (lambda frame: [_mask("mask.png")])

    def text_boxes(self, paths: list[Path], *, progress: Any = None) -> list[list[TextBox]]:
        return [
            [TextBox(text="字幕字幕", y=0.02, height=0.05)] if self._burned or i % 2 else []
            for i in range(len(paths))
        ]

    def subject_masks(self, paths: list[Path], out_dir: Path) -> list[list[SubjectMask]]:
        return [self._people(int(p.stem.split("_")[1]) - 1) for p in paths]


class _Model:
    def __init__(self) -> None:
        self.title_calls: list[tuple[list[CoverScene], str, str]] = []
        self.match_calls: list[tuple[str, str, list[tuple[int, str]]]] = []
        self.matched: list[int] = []

    def score_frames(self, frames: list[tuple[int, Path]], *, progress: Any = None) -> list[FrameScore]:
        return [FrameScore(frame=i, scenic=5, subject=8, highlight=6, desc=f"画面{i}") for i, _ in frames]

    def write_titles(
        self, scenes: list[CoverScene], title: str, subtitle: str, *, tokens_per_cover: int = 2000,
    ) -> list[CoverTitle]:
        self.title_calls.append((scenes, title, subtitle))
        return [CoverTitle(title=title or f"标题{n}", subtitle=subtitle or "A&B&C") for n in range(len(scenes))]

    def split_titles(self, titles: list[str]) -> list[list[str]]:
        return [[t[:1], t[1:]] for t in titles]

    def match_frames(self, title: str, subtitle: str, candidates: list[tuple[int, str]]) -> list[int]:
        self.match_calls.append((title, subtitle, candidates))
        return self.matched


class _Renderer:
    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []

    def render(self, **kwargs: Any) -> dict[str, Path]:
        self.calls.append(kwargs)
        return {"1280x720.jpg": kwargs["out_dir"] / f"c{kwargs['variant']}.jpg"}


class _Transcriber:
    def __init__(self, text: str = "今天去看海") -> None:
        self.text = text
        self.calls = 0

    def transcribe(self, path: Path, *, language: str | None = None, progress: Any = None) -> Transcript:
        self.calls += 1
        progress(0.5, "segment")
        return Transcript(full_text=self.text, segments=[Segment(start_s=0, end_s=500, text=self.text)] if self.text else [])

    def is_model_ready(self) -> bool:
        return True


def _generator(tmp_path: Path, analyzer: Any = None, transcriber: Any = None) -> tuple[CoverGenerator, _Model, _Renderer]:
    model, renderer = _Model(), _Renderer()
    gen = CoverGenerator(
        _Sampler(), analyzer or _Analyzer(), model, renderer, transcriber or _Transcriber(), tmp_path / "cache",
    )
    return gen, model, renderer


def test_generate_writes_titles_from_transcript(tmp_path: Path) -> None:
    gen, model, renderer = _generator(tmp_path)
    progress: list[tuple[float, str]] = []

    result = gen.generate(CoverRequest(video_path="v.mp4", count=2), lambda f, s: progress.append((f, s)))

    assert [c.title for c in result.covers] == ["标题0", "标题1"]
    assert result.source_height == 108
    assert [(t, s) for _, t, s in model.title_calls] == [("", "")] and len(model.title_calls[0][0]) == 2
    fractions = [f for f, _ in progress]
    assert fractions == sorted(fractions) and fractions[-1] == pytest.approx(1.0)
    assert list(dict.fromkeys(s for _, s in progress)) == [
        "sample", "ocr", "cutout", "vision", "transcribe", "titles", "compose",
    ]
    job_dir = renderer.calls[0]["out_dir"]
    assert not (job_dir / "frames").exists()  # temp frames are removed


def test_generate_keeps_typed_titles_and_skips_transcription(tmp_path: Path) -> None:
    transcriber = _Transcriber()
    gen, model, _ = _generator(tmp_path, transcriber=transcriber)

    result = gen.generate(CoverRequest(video_path="v.mp4", count=3, title="主", subtitle="副"))

    assert {(c.title, c.subtitle) for c in result.covers} == {("主", "副")}
    assert transcriber.calls == 0 and model.title_calls == []


def test_generate_passes_the_typed_half_to_the_model(tmp_path: Path) -> None:
    gen, model, _ = _generator(tmp_path, transcriber=_Transcriber(""))

    gen.generate(CoverRequest(video_path="v.mp4", count=1, title="主"))

    scenes, title, subtitle = model.title_calls[0]
    assert (title, subtitle, len(scenes)) == ("主", "", 1)
    assert scenes[0].background.desc.startswith("画面") and scenes[0].background.speech == ""  # silent video


def test_titles_are_written_from_the_frames_each_cover_uses(tmp_path: Path) -> None:
    gen, model, renderer = _generator(tmp_path)

    result = gen.generate(CoverRequest(video_path="v.mp4", count=3))

    [(scenes, _, _)] = model.title_calls
    assert len(scenes) == len(result.covers) == 3
    for v, scene in enumerate(scenes):
        call = renderer.calls[v]
        # Frames are one second apart, so a frame's number is its time; the scene describes the rendered files.
        frame_no = lambda p: int(p.stem.split("_")[1]) - 1  # noqa: E731
        assert scene.background.time_s == frame_no(call["background"])
        assert scene.background.desc == f"画面{frame_no(call['background'])}"
        assert [n.time_s for n in scene.insets] == [frame_no(p) for p, _ in call["insets"]]
        assert scene.cutout is not None and scene.cutout.time_s == frame_no(call["cutout"][0])
        assert scene.background.speech == "今天去看海"  # transcript text around the frame


def test_titles_follow_the_variant_not_a_shared_pool(tmp_path: Path) -> None:
    gen, _, _ = _generator(tmp_path)

    result = gen.generate(CoverRequest(video_path="v.mp4", count=3))

    assert [c.title for c in result.covers] == ["标题0", "标题1", "标题2"]


def test_typed_titles_steer_the_imagery_but_are_never_rewritten(tmp_path: Path) -> None:
    gen, model, renderer = _generator(tmp_path)
    model.matched = [77]

    result = gen.generate(CoverRequest(video_path="v.mp4", count=1, title="主", subtitle="副"))

    assert model.match_calls[0][:2] == ("主", "副") and model.title_calls == []
    assert (result.covers[0].title, result.covers[0].subtitle) == ("主", "副")
    assert int(renderer.calls[0]["background"].stem.split("_")[1]) - 1 == 77


def test_typed_titles_without_a_match_leave_the_imagery_alone(tmp_path: Path) -> None:
    plain, _, plain_renderer = _generator(tmp_path / "a")
    plain.generate(CoverRequest(video_path="v.mp4", count=2, title="主", subtitle="副"))
    gen, model, renderer = _generator(tmp_path / "b")
    model.matched = []  # nothing fits

    gen.generate(CoverRequest(video_path="v.mp4", count=2, title="主", subtitle="副"))

    assert [c["background"].name for c in renderer.calls] == [c["background"].name for c in plain_renderer.calls]


def test_a_failing_matcher_does_not_break_typed_covers(tmp_path: Path) -> None:
    gen, model, _ = _generator(tmp_path)

    def boom(*_: Any) -> list[int]:
        raise RuntimeError("server down")

    model.match_frames = boom  # type: ignore[method-assign]

    result = gen.generate(CoverRequest(video_path="v.mp4", count=1, title="主", subtitle="副"))

    assert result.covers[0].title == "主"


def test_plan_variants_puts_preferred_frames_first() -> None:
    scores = [FrameScore(frame=f, scenic=9 - f / 100, highlight=9 - f / 100) for f in (0, 100, 200, 300, 400)]

    [(background, _, insets)] = plan_variants(scores, [], 1, preferred=frozenset({300, 400}))

    assert background.frame in (300, 400) and {s.frame for s in insets} >= {300, 400} - {background.frame}


def test_generate_fails_cleanly_when_every_frame_has_text(tmp_path: Path) -> None:
    gen, _, _ = _generator(tmp_path, analyzer=_Analyzer(burned=True))

    with pytest.raises(RuntimeError, match="没有找到可用的画面"):
        gen.generate(CoverRequest(video_path="v.mp4"))

    assert list((tmp_path / "cache").iterdir()) == []


def test_generate_cuts_out_everyone_and_prefers_frames_with_more_people(tmp_path: Path) -> None:
    group = [_mask("right", x=0.8), _mask("left", x=0.2)]
    gen, _, renderer = _generator(tmp_path, analyzer=_Analyzer(people=lambda f: group if f >= 100 else group[:1]))

    result = gen.generate(CoverRequest(video_path="v.mp4", count=1, title="主", subtitle="副"))

    frame, masks = renderer.calls[0]["cutout"]
    assert int(frame.stem.split("_")[1]) - 1 >= 100
    assert masks == [Path("left"), Path("right")]
    assert result.covers[0].has_cutout


def test_generate_always_rates_some_of_the_group_frames(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(cover_generator, "MAX_SCORED", 4)
    pair = [_mask("a", x=0.2), _mask("b", x=0.8)]
    # Only one frame has two people, and a plain spread of four would miss it.
    gen, _, renderer = _generator(tmp_path, analyzer=_Analyzer(people=lambda f: pair if f == 35 else pair[:1]))

    gen.generate(CoverRequest(video_path="v.mp4", count=1, title="主", subtitle="副"))

    assert len(renderer.calls[0]["cutout"][1]) == 2


def test_generate_falls_back_to_a_scenic_cover_without_people(tmp_path: Path) -> None:
    gen, _, renderer = _generator(tmp_path, analyzer=_Analyzer(people=lambda f: []))

    result = gen.generate(CoverRequest(video_path="v.mp4", count=2, title="主", subtitle="副"))

    assert [c.has_cutout for c in result.covers] == [False, False]
    assert all(call["cutout"] is None and call["insets"] for call in renderer.calls)


@pytest.mark.parametrize("count", [0, 11])
def test_count_is_bounded(count: int) -> None:
    with pytest.raises(ValueError):
        CoverRequest(video_path="v.mp4", count=count)


def test_regenerating_reuses_the_analysis_and_shows_other_frames(tmp_path: Path) -> None:
    transcriber = _Transcriber()
    gen, model, renderer = _generator(tmp_path, transcriber=transcriber)
    first = gen.generate(CoverRequest(video_path="v.mp4", count=1))
    model.score_frames = None  # type: ignore[assignment]  # must not be needed again
    stages: list[str] = []

    second = gen.generate(CoverRequest(video_path="v.mp4", count=1), lambda f, s: stages.append(s))

    assert (first.reused, second.reused) == (False, True)
    assert list(dict.fromkeys(stages)) == ["titles", "compose"] and transcriber.calls == 1
    a, b = renderer.calls
    assert a["background"] != b["background"]
    assert not {p for p, _ in a["insets"]} & {p for p, _ in b["insets"]}
    assert b["background"].is_file()


def test_fresh_redoes_the_analysis_on_frames_not_rated_before(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(cover_generator, "MAX_SCORED", 8)
    transcriber = _Transcriber()
    gen, model, _ = _generator(tmp_path, transcriber=transcriber)
    rated: list[set[int]] = []
    score = model.score_frames
    model.score_frames = lambda f, **kw: rated.append({i for i, _ in f}) or score(f, **kw)  # type: ignore[method-assign]
    gen.generate(CoverRequest(video_path="v.mp4", count=1))

    result = gen.generate(CoverRequest(video_path="v.mp4", count=1, fresh=True))

    assert not result.reused and transcriber.calls == 2
    assert len(rated) == 2 and not rated[0] & rated[1]
    assert len(list((tmp_path / "cache").glob("video-*/run-*"))) == 1


def test_a_changed_video_or_a_cleared_cache_is_analysed_again(tmp_path: Path) -> None:
    gen, _, _ = _generator(tmp_path)
    gen.generate(CoverRequest(video_path="v.mp4", count=1))
    for frame in (tmp_path / "cache").glob("video-*/run-*/frames/*.jpg"):
        frame.unlink()
    assert not gen.generate(CoverRequest(video_path="v.mp4", count=1)).reused

    (tmp_path / "v.mp4").write_bytes(b"re-exported")

    assert not gen.generate(CoverRequest(video_path="v.mp4", count=1)).reused


def test_a_title_failure_keeps_the_analysis(tmp_path: Path) -> None:
    gen, model, _ = _generator(tmp_path)
    write = model.write_titles
    model.write_titles = None  # type: ignore[assignment]
    with pytest.raises(TypeError):
        gen.generate(CoverRequest(video_path="v.mp4", count=1))
    model.write_titles = write  # type: ignore[method-assign]

    assert gen.generate(CoverRequest(video_path="v.mp4", count=1)).reused


def test_export_only_writes_the_chosen_platforms(tmp_path: Path) -> None:
    src = tmp_path / "src.bin"
    src.write_bytes(b"x")
    files = {f"{s}.jpg": str(src) for s in ("1280x720", "2560x1440", "1440x1080", "1242x1660")}
    item = CoverItem(index=0, title="周末", preview_path=str(src), files=files)
    out = tmp_path / "out"
    out.mkdir()

    names = [p.name for p in export_covers([item], out, ["xiaohongshu"])]
    assert names == ["封面-周末-小红书-1242x1660.jpg"]
    names = [p.name for p in export_covers([item], out, ["bilibili"])]
    assert names == ["封面-周末-1280x720.jpg", "封面-周末-2560x1440.jpg", "封面-周末-B站-1440x1080.jpg"]


def test_portrait_wording_names_only_the_two_insets_it_shows(tmp_path: Path) -> None:
    gen, _, renderer = _generator(tmp_path / "a")
    gen.generate(CoverRequest(video_path="v.mp4", count=1))
    typed, _, typed_renderer = _generator(tmp_path / "b")
    typed.generate(CoverRequest(video_path="v.mp4", count=1, subtitle="X&Y&Z"))
    alone, _, alone_renderer = _generator(tmp_path / "c", analyzer=_Analyzer(people=lambda f: []))
    alone.generate(CoverRequest(video_path="v.mp4", count=1))

    [call] = renderer.calls
    assert (call["title"].subtitle, call["portrait_title"].subtitle) == ("A&B&C", "A&B")
    assert call["portrait_title"].lines == ["标", "题0"]
    assert typed_renderer.calls[0]["portrait_title"].subtitle == "X&Y&Z"  # typed: never cut
    assert alone_renderer.calls[0]["portrait_title"].subtitle == "A&B&C"  # three insets shown


def test_insets_beside_a_cutout_avoid_frames_with_people() -> None:
    scores = [FrameScore(frame=f * 100, highlight=9 - f) for f in range(6)]
    busy = frozenset({0, 100})

    [(_, _, insets)] = plan_variants(scores, [500], 1, busy)

    assert not {s.frame for s in insets[:2]} & busy


def test_cache_unused_for_a_day_is_dropped(tmp_path: Path) -> None:
    gen, _, _ = _generator(tmp_path)
    gen.generate(CoverRequest(video_path="v.mp4", count=1))
    cache = tmp_path / "cache"

    def age(hours: int) -> None:
        then = time.time() - hours * 3600
        for d in cache.iterdir():
            os.utime(d, (then, then))

    age(23)
    _generator(tmp_path)  # an app start
    assert len(list(cache.iterdir())) == 2

    age(25)
    assert not gen.generate(CoverRequest(video_path="v.mp4", count=1)).reused

    age(25)
    _generator(tmp_path)
    assert list(cache.iterdir()) == []
