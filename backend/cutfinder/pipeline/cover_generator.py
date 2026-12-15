"""CoverGenerator — collage-style 16:9 covers from a finished vlog.

Pipeline: sample frames -> sharpness/brightness pre-filter -> drop frames with
burned-in subtitles or date watermarks -> cut out the people -> vision model rates the
rest -> pick background / cutout / insets -> titles (typed, or written from the frames
just picked and the speech around them, so words and imagery agree) -> compose.

The source video is only ever read; frames and renders live in the cache.
"""

from __future__ import annotations

import logging
import re
import shutil
import uuid
from pathlib import Path
from typing import Callable

from PIL import Image, ImageFilter, ImageStat

from ..domain.models import (
    CoverItem,
    CoverRequest,
    CoverResult,
    CoverScene,
    CoverTitle,
    FrameNote,
    FrameScore,
    SubjectMask,
    TextBox,
    Transcript,
)
from ..ports.cover import CoverModel, CoverRenderer, FrameSampler, ImageAnalyzer
from ..ports.speech import Transcriber

logger = logging.getLogger(__name__)

SAMPLE_INTERVAL_S = 1.0
INSET_COUNT = 3
# Frames sent to the vision model (spread over the whole video).
MAX_SCORED = 60
# How many of those are reserved for frames with several people, which a spread alone rarely hits.
MAX_SCORED_GROUPS = 20
# Most people cut out of one frame.
MAX_PEOPLE = 3
# People covering this much of a frame spoil it as a background (they compete with the cutout).
_BUSY_AREA = 0.02
# Speech around a chosen frame that is shown to the title writer, in seconds either side.
_SPEECH_WINDOW_S = 6.0
_SPEECH_MAX_CHARS = 80
# Frames offered to the title matcher, per kind of slot.
_MATCH_POOL = 15
# Cached jobs kept on disk (older renders are pruned).
KEEP_JOBS = 5

# Anything whose baseline sits in the bottom strip is treated as a subtitle.
_SUBTITLE_ZONE = 0.22
# Camera / editor date stamps, anywhere in the picture.
_DATE_RE = re.compile(
    r"\b(jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\.?\s*\d{1,2}\b"
    r"|(19|20)\d\d\s*(jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)"
    r"|(19|20)\d\d\s*[./\-年]\s*\d{1,2}\s*[./\-月]\s*\d{1,2}"
    r"|\d{1,2}月\d{1,2}日",
    re.IGNORECASE,
)

_ERRORS = {
    "no_frames": ("没有找到可用的画面（太暗、太糊，或都带字幕/日期水印）", "No usable frames (too dark, blurry, or all carry subtitles / date stamps)"),
    "no_scores": ("视觉模型没有返回可用的评分", "The vision model returned no usable ratings"),
}


def has_burned_text(boxes: list[TextBox]) -> bool:
    """True when a frame carries a burned-in subtitle or a date watermark."""
    return any(
        (b.y < _SUBTITLE_ZONE and len(b.text.strip()) > 1) or _DATE_RE.search(b.text)
        for b in boxes
    )


def frame_stats(path: Path) -> tuple[float, float]:
    """``(sharpness, mean brightness)`` of a frame."""
    with Image.open(path) as im:
        gray = im.convert("L").resize((480, 270))
    mean = ImageStat.Stat(gray).mean[0]
    edges = gray.filter(ImageFilter.Kernel((3, 3), (0, 1, 0, 1, -4, 1, 0, 1, 0), scale=1, offset=128))
    return ImageStat.Stat(edges.crop((1, 1, 479, 269))).var[0], mean


def prefilter(stats: list[tuple[float, float]]) -> list[int]:
    """Indexes of frames that are neither too dark, blown out, nor blurry.

    "Blurry" is relative: below a third of the video's median sharpness.
    """
    lit = [i for i, (_, mean) in enumerate(stats) if 30 <= mean <= 232]
    if not lit:
        return []
    median = sorted(stats[i][0] for i in lit)[len(lit) // 2]
    return [i for i in lit if stats[i][0] >= median / 3]


def spread(indexes: list[int], stats: list[tuple[float, float]], limit: int) -> list[int]:
    """Up to *limit* frames covering the whole video: the sharpest of each time bucket."""
    if len(indexes) <= limit:
        return list(indexes)
    out = []
    for b in range(limit):
        bucket = indexes[b * len(indexes) // limit:(b + 1) * len(indexes) // limit]
        out.append(max(bucket, key=lambda i: stats[i][0]))
    return out


def select_people(masks: list[SubjectMask]) -> list[SubjectMask]:
    """The people to cut out of a frame, left to right; empty when it makes a bad cutout.

    Passers-by and faces on posters (under a quarter of the largest person) are
    ignored. Together they need a sensible size, with every head inside the frame
    and every face turned towards the camera.
    """
    if not masks:
        return []
    largest = max(m.area for m in masks)
    people = sorted((m for m in masks if m.area >= largest / 4), key=lambda m: -m.area)[:MAX_PEOPLE]
    if any(m.top or not m.face for m in people) or not 0.08 <= sum(m.area for m in people) <= 0.8:
        return []
    return sorted(people, key=lambda m: m.x)


def _near(frame: int, others: list[int], gap: int) -> bool:
    return any(abs(frame - o) < gap for o in others)


def _pick(
    ranked: list[FrameScore], used: list[int], shown: list[int], gap: int,
) -> FrameScore | None:
    """Best frame away from this cover's (*used*) and earlier covers' (*shown*) frames.

    When the pool runs out, first repeats across covers are allowed, then a
    near neighbour within the cover — never the very same frame twice in one.
    """
    for avoid in (used + shown, used):
        for score in ranked:
            if not _near(score.frame, avoid, gap):
                return score
    return next((s for s in ranked if s.frame not in used), None)


def plan_variants(
    scores: list[FrameScore],
    cutouts: list[int],
    count: int,
    busy: frozenset[int] = frozenset(),
    preferred: frozenset[int] = frozenset(),
) -> list[tuple[FrameScore, int | None, list[FrameScore]]]:
    """``(background, cutout_frame, insets)`` for each variant, different where possible.

    *cutouts* are frame indexes with people to cut out, best first. *busy* frames
    have someone large in them, so they are the last choice for a background.
    *preferred* frames (those matching titles the user typed) lead the background
    and inset rankings.
    """
    by_scenic = sorted(scores, key=lambda s: (s.frame in busy, s.frame not in preferred, -s.scenic))
    by_highlight = sorted(scores, key=lambda s: (s.frame not in preferred, -s.highlight))
    # Different moments first, so neighbouring variants don't show the same shot.
    distinct: list[int] = []
    for frame in cutouts:
        if not _near(frame, distinct, 30):
            distinct.append(frame)
    ordered = distinct + [f for f in cutouts if f not in distinct]

    plans = []
    backgrounds: list[int] = []
    shown: list[int] = []
    for v in range(count):
        cut = ordered[v % len(ordered)] if ordered else None
        used = [cut] if cut is not None else []
        # A scenic shot keeps a minute's distance from earlier backgrounds.
        background = next(
            (s for s in by_scenic if not _near(s.frame, backgrounds, 60) and not _near(s.frame, used, 8)),
            None,
        ) or _pick(by_scenic[v % len(by_scenic):] + by_scenic[:v % len(by_scenic)], used, [], 8) or by_scenic[0]
        backgrounds.append(background.frame)
        used.append(background.frame)
        insets: list[FrameScore] = []
        for _ in range(INSET_COUNT):
            pick = _pick(by_highlight, used, shown, 20)
            if pick is None:
                break
            used.append(pick.frame)
            insets.append(pick)
        shown += [s.frame for s in insets]
        plans.append((background, cut, insets))
    return plans


def safe_name(title: str) -> str:
    """Title made safe for a file name."""
    cleaned = re.sub(r'[/\\:*?"<>|\x00-\x1f]+', " ", title)
    return " ".join(cleaned.split()).strip(". ")[:60] or "cover"


def export_covers(items: list[CoverItem], out_dir: Path) -> list[Path]:
    """Copy each cover's files into *out_dir* as ``封面-<title>-<size>.<ext>``.

    Nothing is overwritten: a cover whose names are taken gets `` (n)`` on all
    of its files, so the four files of one cover stay matched.
    """
    written: list[Path] = []
    for item in items:
        base = f"封面-{safe_name(item.title)}"
        n = 0
        while True:
            suffix = f" ({n})" if n else ""
            targets = {}
            for key, cached in item.files.items():
                size, ext = key.rsplit(".", 1)
                targets[out_dir / f"{base}-{size}{suffix}.{ext}"] = Path(cached)
            if not any(t.exists() for t in targets):
                break
            n += 1
        for target, src in targets.items():
            shutil.copyfile(src, target)
            written.append(target)
    return written


def _prune_old_jobs(cache_dir: Path, keep: int) -> None:
    jobs = sorted(
        (p for p in cache_dir.glob("job-*") if p.is_dir()),
        key=lambda p: p.stat().st_mtime,
        reverse=True,
    )
    for old in jobs[keep:]:
        shutil.rmtree(old, ignore_errors=True)


class CoverGenerator:
    """Run one cover job from start to finish.

    *transcriber* is only used when a title has to be written by the AI.
    """

    def __init__(
        self,
        sampler: FrameSampler,
        analyzer: ImageAnalyzer,
        model: CoverModel,
        renderer: CoverRenderer,
        transcriber: Transcriber,
        cache_dir: Path,
        *,
        language: str = "zh",
        ui_language: str = "zh",
    ) -> None:
        self._sampler = sampler
        self._analyzer = analyzer
        self._model = model
        self._renderer = renderer
        self._transcriber = transcriber
        self._cache_dir = cache_dir
        self._language = language
        self._ui_language = ui_language

    def _error(self, code: str) -> RuntimeError:
        zh, en = _ERRORS[code]
        return RuntimeError(en if self._ui_language == "en" else zh)

    def generate(
        self, req: CoverRequest, on_progress: Callable[[float, str], None] | None = None,
    ) -> CoverResult:
        """Generate ``req.count`` covers. *on_progress* gets ``(0..1, stage)``."""
        video = Path(req.video_path)

        def stage(name: str, lo: float, hi: float) -> Callable[[float], None]:
            def report(f: float) -> None:
                if on_progress is not None:
                    on_progress(lo + (hi - lo) * min(1.0, max(0.0, f)), name)
            report(0.0)
            return report

        need_titles = not (req.title.strip() and req.subtitle.strip())
        # Transcription dominates when titles are needed; give it its share of the bar.
        vision_end = 0.65 if need_titles else 0.85

        self._cache_dir.mkdir(parents=True, exist_ok=True)
        _prune_old_jobs(self._cache_dir, KEEP_JOBS - 1)
        job_dir = self._cache_dir / f"job-{uuid.uuid4().hex[:12]}"
        frames_dir = job_dir / "frames"
        frames_dir.mkdir(parents=True)
        try:
            report = stage("sample", 0.0, 0.15)
            frames = self._sampler.sample(video, frames_dir, SAMPLE_INTERVAL_S, progress=report)
            stats = [frame_stats(p) for p in frames]
            sharp = prefilter(stats)

            report = stage("ocr", 0.15, 0.35)
            boxes = self._analyzer.text_boxes([frames[i] for i in sharp], progress=report)
            clean = [i for i, b in zip(sharp, boxes) if not has_burned_text(b)]
            logger.info("Cover: %d frames, %d sharp, %d without burned-in text", len(frames), len(sharp), len(clean))
            if not clean:
                raise self._error("no_frames")

            stage("cutout", 0.35, 0.4)
            found = self._analyzer.subject_masks([frames[i] for i in clean], job_dir / "masks")
            masks = dict(zip(clean, found))
            people = {i: chosen for i in clean if (chosen := select_people(masks[i]))}

            report = stage("vision", 0.4, vision_end)
            groups = spread([i for i in people if len(people[i]) > 1], stats, MAX_SCORED_GROUPS)
            others = [i for i in clean if i not in groups]
            picked = sorted(groups + spread(others, stats, MAX_SCORED - len(groups)))
            scores = self._model.score_frames([(i, frames[i]) for i in picked], progress=report)
            if not scores:
                raise self._error("no_scores")

            busy = frozenset(i for i, m in masks.items() if sum(p.area for p in m) >= _BUSY_AREA)
            rated = [s.frame for s in sorted(scores, key=lambda s: -s.subject) if s.subject >= 5]
            # Frames with more people first, then those reaching the bottom edge, then the model's order.
            cutouts = sorted(
                (i for i in rated if i in people),
                key=lambda i: (-len(people[i]), not all(m.bottom for m in people[i])),
            )

            transcript = self._transcribe(video, stage, vision_end) if need_titles else None
            typed = bool(req.title.strip() and req.subtitle.strip())
            preferred = frozenset(self._match_typed(req, scores, busy)) if typed else frozenset()
            plans = plan_variants(scores, cutouts, req.count, busy, preferred)
            titles = self._titles(req, scores, plans, transcript, stage)

            report = stage("compose", 0.9, 1.0)
            covers: list[CoverItem] = []
            for v, (background, cut, insets) in enumerate(plans):
                title = titles[v]
                logger.info("Cover %d: cutout frame %s, %d people", v + 1, cut, len(people[cut]) if cut is not None else 0)
                files = self._renderer.render(
                    background=frames[background.frame],
                    cutout=(frames[cut], [Path(m.mask_path) for m in people[cut]]) if cut is not None else None,
                    insets=[(frames[s.frame], s.focus_x) for s in insets],
                    title=title,
                    out_dir=job_dir,
                    variant=v,
                )
                covers.append(CoverItem(
                    index=v, title=title.title, subtitle=title.subtitle,
                    preview_path=str(files["1280x720.jpg"]),
                    files={k: str(p) for k, p in files.items()},
                    has_cutout=cut is not None,
                ))
                report((v + 1) / req.count)

            with Image.open(frames[0]) as first:
                height = first.height
            return CoverResult(covers=covers, source_height=height)
        except BaseException:
            shutil.rmtree(job_dir, ignore_errors=True)
            raise
        finally:
            shutil.rmtree(frames_dir, ignore_errors=True)
            shutil.rmtree(job_dir / "masks", ignore_errors=True)

    def _transcribe(
        self, video: Path, stage: Callable[[str, float, float], Callable[[float], None]], start: float,
    ) -> Transcript:
        report = stage("transcribe", start, 0.82)
        return self._transcriber.transcribe(
            video, language=self._language, progress=lambda f, *_: report(f),
        )

    def _match_typed(self, req: CoverRequest, scores: list[FrameScore], busy: frozenset[int]) -> list[int]:
        """Frames that fit the titles the user typed; empty (silently) when none do."""
        pool = {
            s.frame: s.desc
            for ranked in (
                sorted((s for s in scores if s.frame not in busy), key=lambda s: -s.scenic),
                sorted(scores, key=lambda s: -s.highlight),
            )
            for s in ranked[:_MATCH_POOL]
            if s.desc
        }
        if not pool:
            return []
        try:
            return self._model.match_frames(req.title.strip(), req.subtitle.strip(), list(pool.items()))
        except Exception:  # noqa: BLE001 — the typed titles stand regardless of the imagery
            logger.warning("Cover: matching imagery to the typed titles failed", exc_info=True)
            return []

    def _titles(
        self,
        req: CoverRequest,
        scores: list[FrameScore],
        plans: list[tuple[FrameScore, int | None, list[FrameScore]]],
        transcript: Transcript | None,
        stage: Callable[[str, float, float], Callable[[float], None]],
    ) -> list[CoverTitle]:
        """One title pair per planned cover, written from the frames that cover shows."""
        title, subtitle = req.title.strip(), req.subtitle.strip()
        if title and subtitle:
            # Typed by hand: never rewritten.
            return [CoverTitle(title=title, subtitle=subtitle)] * len(plans)

        def note(frame: int, desc: str) -> FrameNote:
            t = frame * SAMPLE_INTERVAL_S
            return FrameNote(time_s=t, desc=desc, speech=_speech_near(transcript, t))

        desc = {s.frame: s.desc for s in scores}
        scenes = [
            CoverScene(
                background=note(bg.frame, bg.desc),
                cutout=note(cut, desc.get(cut, "")) if cut is not None else None,
                insets=[note(s.frame, s.desc) for s in insets],
            )
            for bg, cut, insets in plans
        ]
        stage("titles", 0.82, 0.85)
        return self._model.write_titles(scenes, title, subtitle, tokens_per_cover=req.title_tokens)


def _speech_near(transcript: Transcript | None, t: float) -> str:
    """What was said within a few seconds of *t* (trimmed)."""
    if transcript is None:
        return ""
    text = "".join(
        seg.text.strip() for seg in transcript.segments
        if seg.end_s >= t - _SPEECH_WINDOW_S and seg.start_s <= t + _SPEECH_WINDOW_S
    )
    return text[:_SPEECH_MAX_CHARS]
