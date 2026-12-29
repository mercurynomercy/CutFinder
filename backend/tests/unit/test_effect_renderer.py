"""The effect renderer: geometry, and every template on a synthetic clip."""

from __future__ import annotations

import json
import math
import shutil
import subprocess
from dataclasses import replace
from pathlib import Path
from typing import Any

import numpy as np
import pytest
from PIL import Image, ImageDraw

from cutfinder.adapters.effect_clouds import cloud_image
from cutfinder.adapters.effect_renderer import (
    FfmpegEffectRenderer,
    cloud_room,
    dot_row,
    halo_room,
    interpolate,
    pop,
    smooth_faces,
    split_word,
)
from cutfinder.domain.models import EffectTweak, SubjectMask
from cutfinder.effects.catalog import DOTS, TEMPLATES
from cutfinder.ports.effects import EffectUnavailable, RenderJob


def test_the_small_heads_stand_three_on_each_side_in_an_even_row() -> None:
    spots, row, size = dot_row((960, 500, 200, 200), [], 1920, 1080)
    assert len(spots) == DOTS == 6 and spots == sorted(spots)
    assert [s > 960 for s in spots] == [False] * 3 + [True] * 3
    assert min(abs(s - 960) for s in spots) - size / 2 > 100                    # none on the person's own head
    assert np.diff(spots[:3]) == pytest.approx(np.diff(spots[3:])) and 400 < row < 600


def test_the_small_heads_avoid_other_faces_and_need_room() -> None:
    friend = (1300, 520, 120, 120)
    spots, row, size = dot_row((960, 500, 200, 200), [friend], 1920, 1080)
    assert all(abs(s - 1300) > 60 or abs(row - 520) > 60 + size / 2 for s in spots)
    with pytest.raises(EffectUnavailable):
        dot_row((150, 500, 200, 200), [], 1920, 1080)


def test_faces_are_tracked_through_gaps_and_other_people() -> None:
    me, other = (.4, .6, .1, .2), (.8, .6, .08, .16)
    rows = [[me, other], [other], [(.41, .6, .1, .2)], [other, me], [me]]
    track = smooth_faces(rows, .5)
    assert abs(track[:, 0] - .4).max() < .02
    assert smooth_faces([[me], [], [], [], []], .5) is None
    assert smooth_faces([[]], .5) is None


def test_pop_and_interpolate() -> None:
    assert (pop(0, 5, 10), pop(15, 5, 10)) == (0, 1)
    assert max(pop(i, 0, 20) for i in range(20)) > 1
    assert interpolate([(0, 1, 0, 0), (10, 2, 20, -10)], 5) == (1.5, 10, -5)


class FakeAnalyzer:
    """One person, a little left of the middle, in a 640x360 picture."""

    def face_boxes(self, paths: list[Path]) -> list[Any]:
        return [[(.4, .6, .1, .2)] for _ in paths]

    def face_marks(self, paths: list[Path]) -> list[Any]:
        return [[(.4, .6, .1, .2, .38, .63, .42, .63, .4, .57, .38, .62, .42, .62)] for _ in paths]

    def subject_masks(self, paths: list[Path], out_dir: Path) -> list[list[SubjectMask]]:
        out_dir.mkdir(parents=True, exist_ok=True)
        mask = Image.new("L", (640, 360))
        ImageDraw.Draw(mask).rectangle((190, 90, 320, 359), fill=255)
        mask.save(out_dir / "m.png")
        return [[SubjectMask(mask_path=str(out_dir / "m.png"), area=.15, x=.4)] for _ in paths]


class NobodyAnalyzer(FakeAnalyzer):
    def face_boxes(self, paths: list[Path]) -> list[Any]:
        return [[] for _ in paths]

    def face_marks(self, paths: list[Path]) -> list[Any]:
        return [[] for _ in paths]

    def subject_masks(self, paths: list[Path], out_dir: Path) -> list[list[SubjectMask]]:
        return [[] for _ in paths]


needs_ffmpeg = pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="needs ffmpeg")


@pytest.fixture(scope="module")
def clip(tmp_path_factory: pytest.TempPathFactory) -> Path:
    path = tmp_path_factory.mktemp("clip") / "c.mp4"
    subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc2=size=640x360:rate=10:duration=4",
                    "-pix_fmt", "yuv420p", str(path)], check=True)
    return path


def _render(analyzer: Any, clip: Path, template: str, out: Path, tweak: EffectTweak = EffectTweak()) -> Any:
    return FfmpegEffectRenderer(analyzer).render(
        RenderJob("k", clip, 1.0, template, dict(TEMPLATES[template].params), "好笑", out,
                  (clip, 0.5) if "scene" in TEMPLATES[template].needs else None, tweak))


@needs_ffmpeg
@pytest.mark.parametrize("template", list(TEMPLATES))
def test_every_template_renders(template: str, clip: Path, tmp_path: Path) -> None:
    before = clip.read_bytes()
    result = _render(FakeAnalyzer(), clip, template, tmp_path)
    info = json.loads(subprocess.check_output(
        ["ffprobe", "-v", "error", "-count_frames", "-show_streams", "-of", "json", str(result.overlay)]))["streams"][0]
    assert (info["codec_name"], info["width"], info["height"]) == ("prores", 640, 360)
    assert info["pix_fmt"].startswith("yuva444")
    assert int(info["nb_read_frames"]) == round(TEMPLATES[template].dur_s * 10)
    assert result.preview.is_file() and result.poster.is_file()
    assert not result.keys or TEMPLATES[template].alone  # nothing else fits on a picture that moves
    if result.keys:      # the picture starts and ends where it was
        assert result.keys[0] == (0.0, 1.0, 0.0, 0.0) and result.keys[-1][1:] == (1.0, 0.0, 0.0)
    assert clip.read_bytes() == before
    assert not list(tmp_path.rglob(".*"))


@needs_ffmpeg
@pytest.mark.parametrize("template", ["bighead-track", "person-popout", "question-head", "exclaim-head", "freeze-frame",
                                      "speechless-dots", "sweat-drop", "fire-eyes", "kettle-steam", "gloom-cloud", "snot-bubble",
                                      "swirl-sky", "thinking-cloud", "sound-burst", "brain-loading", "laugh-heads",
                                      "tear-falls", "sparkle-eyes", "electric-aura", "thunder-hair", "mind-theater"])
def test_nobody_in_the_picture(template: str, clip: Path, tmp_path: Path) -> None:
    with pytest.raises(EffectUnavailable):
        _render(NobodyAnalyzer(), clip, template, tmp_path)


def test_the_gloom_cloud_keeps_inside_the_frame() -> None:
    roomy = cloud_room((960, 600, 200, 200), [], 16)
    assert roomy == pytest.approx((460, 164, 0))                                             # full size, above the hair
    width, foot, _ = cloud_room((960, 260, 200, 200), [], 16)
    assert width < 460 and 260 - foot - .46 * width == pytest.approx(16)      # smaller, and its top still shows
    with pytest.raises(EffectUnavailable):
        cloud_room((960, 150, 200, 200), [], 16)


@pytest.mark.parametrize("side", [-1, 1])
def test_the_gloom_cloud_leans_away_from_a_neighbour(side: int) -> None:
    width, _, shift = cloud_room((960, 600, 200, 200), [(960 + side * 330, 600, 200, 200)], 16)
    assert width < 460 and shift * side < 0
    far = cloud_room((960, 600, 200, 200), [(960 + side * 800, 600, 200, 200)], 16)
    assert (far[0], far[2]) == pytest.approx((460, 0))


def test_a_cloud_is_lit_from_above_and_ends_softly() -> None:
    cloud = np.asarray(cloud_image([(0, 0, 0, 90)], (240, 240), [(0, (0, 0, 0)), (1, (255, 255, 255))])).astype(int)
    assert cloud[70, 120, 0] > cloud[170, 120, 0] + 60
    assert cloud[120, 120, 3] == 255 and cloud[0, :, 3].max() == 0
    assert ((cloud[120, :, 3] > 20) & (cloud[120, :, 3] < 235)).sum() > 8


def _alpha(overlay: Path, at: float) -> Any:
    raw = subprocess.check_output(["ffmpeg", "-v", "error", "-ss", str(at), "-i", str(overlay), "-frames:v", "1",
                                   "-f", "rawvideo", "-pix_fmt", "rgba", "-"])
    return np.frombuffer(raw, dtype="uint8").reshape(360, 640, 4)[..., 3]


@pytest.mark.parametrize("top", [.7, .76, .9, 1.2, 3])
def test_the_words_of_the_thinking_cloud_stay_between_the_brows_and_the_edge(top: float) -> None:
    _, rise, depth, size = halo_room(top)
    assert rise - depth - size / 2 > .37                       # in front: above the brows
    assert rise + depth + .8 * size <= max(top, .68) + .01     # behind: inside the picture
    assert size > .1


class CloseUp(FakeAnalyzer):
    """The same person with the hair touching the top of the picture."""

    def face_marks(self, paths: list[Path]) -> list[Any]:
        return [[(.4, .8, .1, .2, .38, .83, .42, .83, .4, .77, .38, .82, .42, .82)] for _ in paths]


class Leaning(FakeAnalyzer):
    """The same person, the head tilted to the right."""

    def face_marks(self, paths: list[Path]) -> list[Any]:
        return [[(.4, .6, .1, .2, .38, .65, .42, .61, .4, .57, .38, .64, .42, .6)] for _ in paths]


class TooClose(FakeAnalyzer):
    """The hair is cut off by the top of the picture."""

    def face_boxes(self, paths: list[Path]) -> list[Any]:
        return [[(.4, .87, .1, .2)] for _ in paths]


@needs_ffmpeg
def test_the_thinking_cloud_sits_on_the_head_only(clip: Path, tmp_path: Path) -> None:
    overlay = _render(FakeAnalyzer(), clip, "thinking-cloud", tmp_path).overlay
    seen = [_alpha(overlay, at) for at in (.7, 1.2, 1.8, 2.4)]          # while it turns
    for alpha in seen:
        assert alpha[124:, 190:321].max() < 8                       # the person from the brows down
        assert alpha[62:86, 232:280].min() > 200                    # the cloud above it
        spread = np.argwhere(alpha > 40)
        assert spread[:, 1].min() > 256 - 2 * 64 and spread[:, 1].max() < 256 + 2 * 64
        assert spread[:, 0].max() < 144 + 72                        # not on the shoulders
    assert max(alpha[88:122, 224:288].max() for alpha in seen) > 200        # words pass in front of the hair
    assert max(_alpha(overlay, at).max() for at in (0, 2.9)) < 40         # it fades in and out


@needs_ffmpeg
def test_the_thinking_cloud_leans_with_the_head(clip: Path, tmp_path: Path) -> None:
    def middle(analyzer: Any, out: str) -> float:
        alpha = _alpha(_render(analyzer, clip, "thinking-cloud", tmp_path / out).overlay, 1.5)
        return float(np.argwhere(alpha > 100)[:, 1].mean())

    assert middle(Leaning(), "a") > middle(FakeAnalyzer(), "b") + 4


@needs_ffmpeg
def test_the_thinking_cloud_needs_the_hair_in_the_picture(clip: Path, tmp_path: Path) -> None:
    with pytest.raises(EffectUnavailable):
        _render(TooClose(), clip, "thinking-cloud", tmp_path)


@needs_ffmpeg
def test_the_fire_burns_above_the_head_and_never_on_the_face(clip: Path, tmp_path: Path) -> None:
    alpha = _alpha(_render(FakeAnalyzer(), clip, "fire-eyes", tmp_path).overlay, 1.2)
    assert alpha[40:75, 220:292].max() > 200
    assert alpha[118:180, 224:288].max() < 8          # from the brows down


@needs_ffmpeg
def test_the_fire_comes_out_of_the_ears_without_room_above(clip: Path, tmp_path: Path) -> None:
    alpha = _alpha(_render(CloseUp(), clip, "fire-eyes", tmp_path).overlay, 1.2)
    assert alpha[40:100, 160:215].max() > 200 and alpha[40:100, 297:352].max() > 200
    assert alpha[36:108, 224:288].max() < 8


@needs_ffmpeg
def test_the_sweat_drop_hangs_at_the_temple_and_slides_down(clip: Path, tmp_path: Path) -> None:
    overlay = _render(FakeAnalyzer(), clip, "sweat-drop", tmp_path).overlay
    early, late = (np.argwhere(_alpha(overlay, at) > 120) for at in (.7, 2.3))
    assert late[:, 0].mean() > early[:, 0].mean() + 8
    assert min(early[:, 1].min(), late[:, 1].min()) > 270                       # beside the eye, not on it


@needs_ffmpeg
@pytest.mark.parametrize("size", [.6, 1, 1.8])
@pytest.mark.parametrize("tilt", [-25, 0, 25])
def test_the_tears_start_right_below_the_eyes(tilt: float, size: float, clip: Path, tmp_path: Path) -> None:
    turn = math.radians(tilt)

    def spot(across: float, down: float) -> tuple[float, float]:
        """Pixels of a point on the tilted face, given in face-sized pixels from its middle."""
        return (256 + size * (across * math.cos(turn) - down * math.sin(turn)),
                144 + size * (across * math.sin(turn) + down * math.cos(turn)))

    class Tilted(FakeAnalyzer):
        def face_marks(self, paths: list[Path]) -> list[Any]:
            points = [spot(-14, -10), spot(14, -10), spot(0, 10), spot(-14, -6), spot(14, -6)]
            row = (.4, .6, .1 * size, .2 * size, *(v for x, y in points for v in (x / 640, 1 - y / 360)))
            return [[row] for _ in paths]

    overlay = _render(Tilted(), clip, "tear-falls", tmp_path).overlay
    for at in (0, .1, 1.2):                       # the first splash, the falling front, the full stream
        alpha = _alpha(overlay, at)
        for eye in (-14, 14):
            lid = [spot(eye + across, down) for across in (-6, 0, 6) for down in (-14, -10, -7)]
            assert max(alpha[round(y), round(x)] for x, y in lid) < 40
            x, y = spot(eye, 1)
            assert alpha[round(y), round(x)] > 200


@needs_ffmpeg
def test_laughing_heads_fly_to_the_emptier_side_and_off_the_mouth(clip: Path, tmp_path: Path) -> None:
    alpha = _alpha(_render(FakeAnalyzer(), clip, "laugh-heads", tmp_path).overlay, .9)
    assert alpha[60:200, 330:].max() > 200 and alpha[60:200, :180].max() == 0
    assert alpha[155:170, 246:266].max() < 40


def _layer(result: Any, layer: str) -> Path:
    path: Path = result.overlay
    return path.with_name(f"{path.stem.partition('-')[0]}-{layer}.mov")


@needs_ffmpeg
def test_every_layer_shows_only_its_own_part(clip: Path, tmp_path: Path) -> None:
    result = _render(FakeAnalyzer(), clip, "sparkle-eyes", tmp_path)
    assert result.layers == ["eyes", "stars", "words"] and result.overlay == _layer(result, "eyes")
    eyes, stars, words = (_alpha(_layer(result, x), 1.2) > 128 for x in result.layers)
    face = np.s_[125:145, 235:275]                       # between and around the marks of the eyes
    assert eyes[face].any() and not stars[face].any() and stars[:90].any() and not eyes[:90].any()
    assert words[240:].any() and not words[:240].any() and not eyes[240:].any()
    behind = _render(FakeAnalyzer(), clip, "sparkle-eyes", tmp_path / "behind", EffectTweak(behind=True))
    hidden = _alpha(_layer(behind, "stars"), 1.2) > 128
    person = np.s_[92:, 194:317]
    assert stars[person].any() and not hidden[person].any()
    free = np.ones_like(stars)
    free[88:, 188:323] = False
    assert (hidden & free).sum() == pytest.approx((stars & free).sum(), rel=.02)


@needs_ffmpeg
@pytest.mark.parametrize("template", [t.id for t in TEMPLATES.values() if t.parts])
def test_the_layers_together_look_like_the_effect_in_one_piece(
        template: str, clip: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def frame(paths: list[Path], at: float) -> Any:
        picture = Image.new("RGBA", (640, 360), (90, 120, 60, 255))
        for path in paths:
            raw = subprocess.check_output(["ffmpeg", "-v", "error", "-ss", str(at), "-i", str(path), "-frames:v", "1",
                                           "-f", "rawvideo", "-pix_fmt", "rgba", "-"])
            picture.alpha_composite(Image.frombytes("RGBA", (640, 360), raw))
        return np.asarray(picture)[..., :3].astype(int)

    apart = _render(FakeAnalyzer(), clip, template, tmp_path / "apart")
    assert apart.layers == [*TEMPLATES[template].parts, "words"]
    monkeypatch.setitem(TEMPLATES, template, replace(TEMPLATES[template], parts={}))
    whole = _render(FakeAnalyzer(), clip, template, tmp_path / "whole")
    for at in (.5, .9, 1.3):
        off = np.abs(frame([_layer(apart, x) for x in apart.layers], at) - frame([whole.overlay], at))
        assert off.mean() < 1.5, (template, at)          # what the codec makes of soft edges


@needs_ffmpeg
@pytest.mark.parametrize("template", [t.id for t in TEMPLATES.values() if t.of])
def test_a_single_is_exactly_that_layer_of_the_effect(template: str, clip: Path, tmp_path: Path) -> None:
    single = TEMPLATES[template]
    whole = _render(FakeAnalyzer(), clip, single.of, tmp_path / "whole")
    alone = _render(FakeAnalyzer(), clip, template, tmp_path / "alone")
    assert alone.layers == [] and alone.overlay.name == "k.mov"
    for at in (.5, 1.0):
        assert (_alpha(alone.overlay, at) == _alpha(_layer(whole, single.part), at)).all()


@needs_ffmpeg
def test_nothing_goes_behind_people_who_are_not_there(clip: Path, tmp_path: Path) -> None:
    class NoMask(FakeAnalyzer):
        subject_masks = NobodyAnalyzer.subject_masks

    with pytest.raises(EffectUnavailable):
        _render(NoMask(), clip, "sparkle-eyes", tmp_path, EffectTweak(without=["eyes"], behind=True))


@needs_ffmpeg
def test_the_electric_outline_leaves_the_person_free(clip: Path, tmp_path: Path) -> None:
    alpha = _alpha(_render(FakeAnalyzer(), clip, "electric-aura", tmp_path).overlay, 1)
    assert alpha[150:250, 215:295].max() < 8 and alpha.max() > 200


@needs_ffmpeg
def test_the_mind_theater_needs_other_footage(clip: Path, tmp_path: Path) -> None:
    job = RenderJob("k", clip, 1.0, "mind-theater", dict(TEMPLATES["mind-theater"].params), "", tmp_path)
    with pytest.raises(EffectUnavailable, match="related"):
        FfmpegEffectRenderer(FakeAnalyzer()).render(job)


@needs_ffmpeg
def test_sound_words_must_be_short(clip: Path, tmp_path: Path) -> None:
    job = RenderJob("k", clip, 1.0, "sound-burst", dict(TEMPLATES["sound-burst"].params), "这句话实在太长了", tmp_path)
    with pytest.raises(EffectUnavailable):
        FfmpegEffectRenderer(FakeAnalyzer()).render(job)


def test_a_giant_word_is_split_into_pieces() -> None:
    assert split_word("太硬了！") == ["太", "硬", "了！"]
    assert split_word("So good!") == ["So", "good!"]
    assert split_word("") == []


@needs_ffmpeg
@pytest.mark.parametrize("text", ["", "这句话实在太长了"])
def test_giant_letters_need_a_short_caption(text: str, clip: Path, tmp_path: Path) -> None:
    job = RenderJob("k", clip, 1.0, "giant-word", dict(TEMPLATES["giant-word"].params), text, tmp_path)
    with pytest.raises(EffectUnavailable):
        FfmpegEffectRenderer(FakeAnalyzer()).render(job)


@needs_ffmpeg
def test_the_swirl_sky_leaves_the_person_visible(clip: Path, tmp_path: Path) -> None:
    result = _render(FakeAnalyzer(), clip, "swirl-sky", tmp_path)
    raw = subprocess.check_output(["ffmpeg", "-v", "error", "-ss", "1", "-i", str(result.overlay), "-frames:v", "1",
                                   "-f", "rawvideo", "-pix_fmt", "rgba", "-"])
    alpha = np.frombuffer(raw, dtype="uint8").reshape(360, 640, 4)[..., 3]
    assert alpha[150:250, 210:300].max() < 8          # the person
    assert alpha[20:250, 400:].min() > 247            # the sky


@needs_ffmpeg
def test_no_hat_on_a_head_at_the_top_of_the_frame(clip: Path, tmp_path: Path) -> None:
    class Tall(FakeAnalyzer):
        def face_boxes(self, paths: list[Path]) -> list[Any]:
            return [[(.4, .9, .1, .2)] for _ in paths]

    with pytest.raises(EffectUnavailable):
        _render(Tall(), clip, "kettle-steam", tmp_path)


class Close(FakeAnalyzer):
    """A face that reaches down to where captions usually are."""

    box = (.5, .3, .3, .6)

    def face_boxes(self, paths: list[Path]) -> list[Any]:
        return [[self.box] for _ in paths]


@needs_ffmpeg
def test_the_plain_caption_is_low_and_leaves_the_rest_alone(clip: Path, tmp_path: Path) -> None:
    result = _render(FakeAnalyzer(), clip, "caption-pop", tmp_path)
    shown = _alpha(result.overlay, 1.2) > 128
    assert shown[250:].any() and not shown[:250].any() and not result.keys
    assert (_alpha(_render(NobodyAnalyzer(), clip, "caption-pop", tmp_path / "nobody").overlay, 1.2) > 128)[250:].any()


@needs_ffmpeg
def test_the_plain_caption_gives_way_to_the_face(clip: Path, tmp_path: Path) -> None:
    shown = _alpha(_render(Close(), clip, "caption-pop", tmp_path).overlay, 1.2) > 128
    assert shown[:144].any() and not shown[144:].any()              # the face takes up the lower part

    class Whole(Close):
        box = (.5, .5, .9, .95)

    with pytest.raises(EffectUnavailable):
        _render(Whole(), clip, "caption-pop", tmp_path)


@needs_ffmpeg
def test_the_plain_caption_can_have_another_colour(clip: Path, tmp_path: Path) -> None:
    def has(name: str, tweak: EffectTweak) -> bool:
        overlay = _render(FakeAnalyzer(), clip, "caption-pop", tmp_path / name, tweak).overlay
        raw = subprocess.check_output(["ffmpeg", "-v", "error", "-ss", "1.2", "-i", str(overlay), "-frames:v", "1",
                                       "-f", "rawvideo", "-pix_fmt", "rgba", "-"])
        rgb = np.frombuffer(raw, dtype="uint8").reshape(-1, 4).astype(int)
        return bool(((abs(rgb[:, :3] - (255, 138, 196)).max(1) < 25) & (rgb[:, 3] > 250)).any())

    assert has("pink", EffectTweak(colour="#FF8AC4")) and not has("own", EffectTweak())
