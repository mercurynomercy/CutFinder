"""EffectsService — comic effects for a rough cut, added after the shot list is done.

Pipeline: lines still visible in the cut -> the model picks moments, each with a
library effect (a missing one is created first) -> placement rules -> the vision
model checks one frame each -> overlays are rendered next to the footage, in
``<library>/<date>/effects/<clip>/``.

Effects hang on clip + source time in their own store, so a turn that rebuilds
the shot list neither loses nor shifts them: whatever still fits is placed again,
and only lines never looked at before go to the model.

An effect the user switched off is not offered to the model, and moments that
already carry it stay stored but are neither placed nor exported, so switching
it on again brings them back.

What the user decides outlives all that: an effect they asked for stays as it
is, and where they deleted one none is picked again.
"""

from __future__ import annotations

import datetime as _dt
import hashlib
import json
import logging
import math
import tempfile
import threading
from collections import defaultdict
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ..cutplan.fcpxml import EffectClip
from ..cutplan.prompts import message
from ..domain.models import ClipBrief, ClipDetail, CutPlan, EffectCue, EffectDef, Shot
from ..effects.catalog import FALLBACK, TEMPLATES, builtin, variant
from ..effects.library import EffectLibrary, read_json, write_json
from ..effects.placement import PlacedEffect, Window, fit_beat, place_effects, visible_windows
from ..ports.cutplan import CutSessionStore, FootageRetriever
from ..ports.effects import EffectPicker, EffectRenderer, EffectUnavailable, Line, Moment, NewEffect, RenderJob

logger = logging.getLogger(__name__)

FCP_SOUNDS = Path("/Library/Audio/Apple Loops/Apple/Final Cut Pro Sound Effects")
# Bump when the drawing changes, so cached overlays are made again.
_RENDER_VERSION = 1
_LINES_PER_CALL = 60
_MIN_VISIBLE_S = 0.6
_WORKERS = 3
_PREVIEW_TRIES = 12
_MARK = "cutfinder"      # only files recorded with it are ever cleaned up


@dataclass(frozen=True)
class _Pick:
    cue: EffectCue
    line: str


def _overlaps(cue: EffectCue, spans: list[tuple[int, float, float]]) -> bool:
    return any(c == cue.clip_id and cue.at_s < b and a < cue.at_s + cue.dur_s for c, a, b in spans)


def _file(detail: ClipDetail | None) -> Path | None:
    """The clip's library copy, else its original."""
    paths = (detail.library_path, detail.source_path) if detail else ()
    return next((Path(p) for p in paths if p and Path(p).is_file()), None)


def _spread(clips: list[ClipBrief], count: int) -> list[ClipBrief]:
    """At most *count* of *clips*, evenly spaced."""
    step = max(1, math.ceil(len(clips) / count))
    return clips[::step]


def _related(line: str, clips: list[ClipBrief], own: int) -> ClipBrief | None:
    """The B-roll that shows what *line* talks about: the one with the most tags named in it."""
    said = line.lower()
    named = {c.clip_id: sum(len(t) for t in set(c.tags) if len(t) > 1 and t.lower() in said) for c in clips}
    best = max((c for c in clips if c.roll == "b" and c.clip_id != own), key=lambda c: named[c.clip_id], default=None)
    return best if best is not None and named[best.clip_id] else None


class EffectsService:
    def __init__(
        self,
        store: CutSessionStore,
        retriever: FootageRetriever,
        effects: EffectLibrary,
        picker: EffectPicker,
        renderer: EffectRenderer,
        library_dir: Path,
        *,
        enabled: bool = True,
        ui_language: str = "zh",
        sounds_dir: Path = FCP_SOUNDS,
    ) -> None:
        self._store = store
        self._retriever = retriever
        self._effects = effects
        self._picker = picker
        self._renderer = renderer
        self._library_dir = library_dir
        self._enabled = enabled
        self._lang = ui_language
        self._sounds_dir = sounds_dir
        self._record_lock = threading.Lock()  # an export may run while a turn renders
        # One per session: a turn reads its effects first and saves them last.
        self._session_locks: defaultdict[int, threading.RLock] = defaultdict(threading.RLock)

    @property
    def library(self) -> EffectLibrary:
        return self._effects

    @property
    def enabled(self) -> bool:
        """The switch for all effects."""
        return self._enabled

    def _enabled_effects(self) -> list[EffectDef]:
        off = self._effects.disabled()
        return [e for e in self._effects.load() if e.id not in off]

    def _switched_on(self, cues: list[EffectCue]) -> list[EffectCue]:
        off = self._effects.disabled()
        return [c for c in cues if c.effect not in off]

    # ── after a turn ─────────────────────────────────────────────

    def update(self, session_id: int, plan: CutPlan, on_step: Callable[[str, bool], None]) -> None:
        """Bring the session's effects in line with *plan*.

        ``on_step(text, lasting)`` reports progress; lasting steps belong in the
        trace. Never raises: a rough cut without effects is still a rough cut.
        """
        if not self._enabled or not plan.shots:
            return
        try:
            with self._session_locks[session_id]:
                self._update(session_id, plan, on_step)
        except Exception as exc:  # noqa: BLE001
            logger.exception("Effects failed for session #%s", session_id)
            on_step(message("effects_failed", self._lang, reason=str(exc)[:200]), True)

    def _update(self, session_id: int, plan: CutPlan, on_step: Callable[[str, bool], None]) -> None:
        stored = self._store.get_effects(session_id)
        in_plan = {s.clip_id for s in plan.shots}
        cues = [self._made_again(plan.shots, c) for c in stored.cues]
        kept = [c for c in cues if c.origin == "user" or c.clip_id in in_plan and Path(c.overlay).is_file()]
        # An overlay deleted by hand is made again: its line counts as new.
        gone = [c for c in cues if c not in kept]
        seen = [s for s in stored.seen if s[0] in in_plan
                and not any(c.clip_id == s[0] and s[1] <= c.at_s + c.dur_s and c.at_s <= s[2] for c in gone)]
        library = self._enabled_effects()
        # With every effect switched off nothing is picked, and the lines stay new for later.
        lines = self._new_lines(plan.shots, seen, stored.blocked) if library else []
        if lines:
            on_step(message("effects_picking", self._lang), True)
            proposed: list[_Pick] = []
            for start in range(0, len(lines), _LINES_PER_CALL):
                chunk = lines[start:start + _LINES_PER_CALL]
                moments, new = self._picker.pick([line for line, _ in chunk], library)
                library = self._with_new(library, new, moments)
                proposed += [p for p in self._to_picks(chunk, moments, new, library)
                             if not _overlaps(p.cue, stored.blocked)]
            chosen = self._choose(plan.shots, self._switched_on(kept), proposed, library)
            kept += self._render_all(plan.shots, chosen, on_step)
            seen += [(line.clip_id, line.start_s, line.end_s) for line, _ in lines]
        self._store.save_effects(session_id, stored.model_copy(update={"cues": kept, "seen": seen}))
        self.clean_up()
        if not lines:
            return
        names = {e.id: e.name for e in self._effects.load()}
        placed = place_effects(plan.shots, self._switched_on(kept))
        summary = "\n".join(
            f"{int(p.timeline_s) // 60:02d}:{int(p.timeline_s) % 60:02d} {names.get(p.cue.effect, p.cue.effect)}"
            + (f" · {p.cue.text}" if p.cue.text and TEMPLATES[p.cue.template].captioned else "") for p in placed
        )
        on_step(message("effects_done", self._lang, n=len(placed)) + ("\n" + summary if summary else ""), True)

    def _made_again(self, shots: list[Shot], cue: EffectCue) -> EffectCue:
        """The user's *cue* with its overlay rendered anew if the file is gone; others are left alone."""
        if (cue.origin != "user" or Path(cue.overlay).is_file()
                or not any(s.clip_id == cue.clip_id and s.clip_path and Path(s.clip_path).is_file() for s in shots)):
            return cue
        effect = next((e for e in self._effects.load() if e.id == cue.effect), None)
        if effect is None:
            return cue
        try:
            made = self._render(cue, effect, self._clip_path(shots, cue), self._folder(shots, cue),
                                self._scene(_Pick(cue, self._said(cue))))
        except EffectUnavailable as exc:
            logger.warning("Could not make effect %s at %.1fs again: %s", cue.effect, cue.at_s, exc)
            return cue
        if made is None:
            return cue
        with self._record_lock:
            self._record(made)
        return made

    def _said(self, cue: EffectCue) -> str:
        """The words spoken where *cue* starts."""
        detail = self._retriever.get_clip_detail(cue.clip_id)
        return next((s.text for s in (detail.segments if detail else []) if s.end_s > cue.at_s), "")

    def _new_lines(self, shots: list[Shot], seen: list[tuple[int, float, float]],
                   blocked: list[tuple[int, float, float]]) -> list[tuple[Line, Window]]:
        """What is said (or shown) in the visible parts of the cut and was not looked at before.

        A line the user deleted an effect from is left out as well.
        """
        out: list[tuple[Line, Window]] = []
        for window in visible_windows(shots):
            shot = shots[window.shot]
            if not (shot.clip_path and Path(shot.clip_path).is_file()):
                continue
            if shot.roll == "a":
                detail = self._retriever.get_clip_detail(shot.clip_id)
                rows = [Line(shot.clip_id, s.start_s, s.end_s, s.text) for s in (detail.segments if detail else [])]
            else:
                rows = [Line(shot.clip_id, window.start_s, window.end_s, shot.content, spoken=False)]
            for line in rows:
                visible = min(line.end_s, window.end_s) - max(line.start_s, window.start_s)
                if line.text.strip() and visible >= min(_MIN_VISIBLE_S, line.end_s - line.start_s) and not any(
                    c == line.clip_id and a <= line.start_s + .05 and line.end_s <= b + .05 for c, a, b in seen
                ) and not any(c == line.clip_id and a < line.end_s and line.start_s < b for c, a, b in blocked):
                    out.append((line, window))
        return out

    def _with_new(self, library: list[EffectDef], new: list[NewEffect], moments: list[Moment]) -> list[EffectDef]:
        """Create the effects the library lacks — but only the ones a moment uses."""
        used, off = {m.effect for m in moments}, self._effects.disabled()
        for item in new:
            effect = variant(item.template, item.name, item.use_when, item.params) if item.key in used else None
            if effect is None or effect.id in off or effect.template in off:
                continue
            if all(e.id != effect.id for e in library):
                self._effects.add(effect)
                library = [*library, effect]
        return library

    def _to_picks(self, chunk: list[tuple[Line, Window]], moments: list[Moment], new: list[NewEffect],
                  library: list[EffectDef]) -> list[_Pick]:
        known = {e.id: e for e in library}
        for item in new:       # its key stands for the stored effect, or the template it does not differ from
            made = variant(item.template, item.name, item.use_when, item.params)
            effect = known.get(made.id if made else item.template)
            if effect is not None and item.key not in known:
                known[item.key] = effect
        out = []
        for moment in moments:
            line, window = chunk[moment.line]
            effect = known.get(moment.effect)
            if effect is None:
                continue
            template = TEMPLATES[effect.template]
            where = line.text.find(moment.quote) if moment.quote else -1
            if where < 0:
                begin, end = 0.0, 1.0
            else:
                begin, end = where / len(line.text), (where + len(moment.quote)) / len(line.text)
            share = end if template.anchor == "end" else begin
            if not line.spoken:
                share = .3
            at = fit_beat(window, line.start_s + share * (line.end_s - line.start_s), template.dur_s)
            if at is not None:
                out.append(_Pick(self._cue(effect, line.clip_id, at, moment.text, moment.score), line.text))
        return out

    @staticmethod
    def _cue(effect: EffectDef, clip_id: int, at_s: float, text: str, score: float) -> EffectCue:
        template = TEMPLATES[effect.template]
        return EffectCue(key="", effect=effect.id, template=template.id, clip_id=clip_id, at_s=round(at_s, 3),
                         dur_s=template.dur_s, text=text, score=score, sfx=list(template.sfx))

    def _choose(self, shots: list[Shot], kept: list[EffectCue], proposed: list[_Pick],
                library: list[EffectDef]) -> list[_Pick]:
        """The picks that fit next to *kept*, best first, after the vision model has seen them."""
        # Automatic picks keep their distance from the user's effects too.
        kept = [c.model_copy(update={"origin": "auto"}) for c in kept]
        proposed = sorted(proposed, key=lambda p: -p.cue.score)
        placed = {id(p.cue) for p in place_effects(shots, [*kept, *(p.cue for p in proposed)])}
        picks = [p for p in proposed if id(p.cue) in placed]
        effects = {e.id: e for e in library}
        with tempfile.TemporaryDirectory(prefix="cutfinder-effects-") as tmp:
            items = [
                (self._renderer.frame(self._clip_path(shots, p.cue), p.cue.at_s + .3, Path(tmp) / f"{n}.jpg"),
                 p.line, p.cue.effect)
                for n, p in enumerate(picks)
            ]
            verdicts = self._picker.review(items, library) if items else []
        out = []
        for pick, verdict in zip(picks, verdicts):
            if verdict is None:
                continue
            if verdict != pick.cue.effect:
                c = pick.cue
                pick = _Pick(self._cue(effects[verdict], c.clip_id, c.at_s, c.text, c.score), pick.line)
            out.append(pick)
        # A swapped effect may be longer or repeat its neighbour.
        placed = {id(p.cue) for p in place_effects(shots, [*kept, *(p.cue for p in out)])}
        return [p for p in out if id(p.cue) in placed]

    # ── rendering ────────────────────────────────────────────────

    def _render_all(self, shots: list[Shot], picks: list[_Pick], on_step: Callable[[str, bool], None]) -> list[EffectCue]:
        effects = {e.id: e for e in self._effects.load()}
        out: list[EffectCue] = []
        with ThreadPoolExecutor(max_workers=_WORKERS) as pool:
            jobs = [
                pool.submit(self._render, p.cue, effects[p.cue.effect], self._clip_path(shots, p.cue),
                            self._folder(shots, p.cue), self._scene(p))
                for p in picks
            ]
            for n, job in enumerate(jobs, start=1):
                on_step(message("effects_rendering", self._lang, n=n, total=len(jobs)), False)
                cue = job.result()
                if cue is not None:
                    with self._record_lock:
                        self._record(cue)
                    out.append(cue)
        return out

    def _scene(self, pick: _Pick) -> tuple[Path, float] | None:
        """Footage of what the line is about, for the effect that shows some."""
        template = TEMPLATES[pick.cue.template]
        if "scene" not in template.needs:
            return None
        clip = _related(pick.line, self._retriever.search_footage(), pick.cue.clip_id)
        return self._middle(clip, template.dur_s) if clip else None

    def _middle(self, clip: ClipBrief, dur_s: float) -> tuple[Path, float] | None:
        detail = self._retriever.get_clip_detail(clip.clip_id)
        path = _file(detail)
        return (path, max(0.0, ((clip.duration_s or 0) - dur_s) / 2)) if path else None

    def _render(self, cue: EffectCue, effect: EffectDef, clip: Path, folder: Path,
                scene: tuple[Path, float] | None = None) -> EffectCue | None:
        """The cue with its overlay, reused when it was made before; ``None`` when it cannot be made.

        An effect the user asked for is never replaced by the plain one: that raises
        :class:`EffectUnavailable`.
        """
        stat = clip.stat()
        look = [_RENDER_VERSION, effect.template, effect.version, effect.params, cue.text, str(clip), stat.st_size,
                int(stat.st_mtime), cue.at_s, cue.dur_s]
        if scene is not None:
            look += [str(scene[0]), scene[1]]
        key = hashlib.sha256(json.dumps(look, ensure_ascii=False, sort_keys=True).encode()).hexdigest()[:16]
        overlay = folder / "overlays" / f"{key}.mov"
        made = next((i for i in read_json(folder / "applied.json").get("items", []) if i.get("cache_key") == key), None)
        if made is not None and overlay.is_file():
            return cue.model_copy(update={"key": key, "overlay": str(overlay), "keys": [tuple(k) for k in made["keys"]]})
        try:
            result = self._renderer.render(
                RenderJob(key, clip, cue.at_s, effect.template, effect.params, cue.text, folder, scene))
        except EffectUnavailable as exc:
            logger.info("Effect %s does not work at %.1fs of %s: %s", effect.id, cue.at_s, clip.name, exc)
            if cue.origin == "user":
                raise
            if effect.template == FALLBACK or not cue.text or FALLBACK in self._effects.disabled():
                return None
            plain = builtin(TEMPLATES[FALLBACK])
            return self._render(self._cue(plain, cue.clip_id, cue.at_s, cue.text, cue.score), plain, clip, folder)
        except Exception as exc:  # noqa: BLE001 — one bad moment must not cost the others
            logger.warning("Effect %s failed at %.1fs of %s: %s", effect.id, cue.at_s, clip.name, exc)
            return None
        self._effects.add_sample(effect.id, result.preview, result.poster)
        return cue.model_copy(update={"key": key, "overlay": str(result.overlay), "keys": result.keys})

    @staticmethod
    def _clip_path(shots: list[Shot], cue: EffectCue) -> Path:
        return Path(next(s.clip_path for s in shots if s.clip_id == cue.clip_id and s.clip_path))

    def _folder(self, shots: list[Shot], cue: EffectCue) -> Path:
        """``<library>/<date>/effects/<clip>``, next to the clip's own date folder."""
        clip = self._clip_path(shots, cue)
        if clip.is_relative_to(self._library_dir) and len(clip.relative_to(self._library_dir).parts) > 2:
            day = clip.relative_to(self._library_dir).parts[0]
        else:
            day = next((s.clip_date for s in shots if s.clip_id == cue.clip_id and s.clip_date), "undated")
        return self._library_dir / day / "effects" / clip.stem

    # ── samples for the effects page ─────────────────────────────

    def make_preview(self, effect_id: str) -> None:
        """Give an effect without a sample one, rendered on a clip of this library.

        ``KeyError`` for an unknown effect; :class:`EffectUnavailable`, worded for
        the user, when no clip tried can carry it.
        """
        entry = next((e for e in self._effects.entries() if e.effect.id == effect_id), None)
        if entry is None:
            raise KeyError(effect_id)
        if entry.preview is not None:
            return
        effect, template = entry.effect, TEMPLATES[entry.effect.template]
        clips = [c for c in self._retriever.search_footage()
                 if c.roll in ("a", "b") and (c.duration_s or 0) >= template.dur_s]
        # People talk to the camera in A-roll. Neighbouring clips look alike, so spread the tries.
        clips = [c for roll in ("a", "b") for c in _spread([c for c in clips if c.roll == roll], _PREVIEW_TRIES)]
        scenes = [c for c in clips if c.roll == "b"] if "scene" in template.needs else []
        tried, error = 0, ""
        for clip in clips:
            detail = self._retriever.get_clip_detail(clip.clip_id)
            path = _file(detail)
            if detail is None or path is None:
                continue
            if tried == _PREVIEW_TRIES:
                break
            tried += 1
            latest = (clip.duration_s or 0) - template.dur_s
            speech = max(detail.segments, key=lambda s: s.end_s - s.start_s, default=None)
            at = min(speech.start_s if speech else latest / 2, latest)
            other = next((c for c in scenes if c.clip_id != clip.clip_id), None)
            scene = self._middle(other, template.dur_s) if other else None
            with tempfile.TemporaryDirectory(prefix="cutfinder-effect-preview-") as tmp:
                try:
                    made = self._renderer.render(RenderJob(
                        effect.id, path, at, template.id, effect.params, template.use_when[0], Path(tmp), scene))
                except EffectUnavailable as exc:
                    logger.info("No preview of %s from %s: %s", effect.id, path.name, exc)
                    continue
                except Exception as exc:  # noqa: BLE001 — another clip may still work
                    logger.warning("Preview of %s failed on %s: %s", effect.id, path.name, exc)
                    error = str(exc)[:200]
                    continue
                self._effects.add_sample(effect.id, made.preview, made.poster)
                return
        if not tried:
            raise EffectUnavailable(message("effect_preview_no_clips", self._lang))
        if error:
            raise EffectUnavailable(message("effect_preview_failed", self._lang, reason=error))
        raise EffectUnavailable(message("effect_preview_no_fit", self._lang, n=tried))

    # ── the record next to the footage ───────────────────────────

    def _record(self, cue: EffectCue) -> None:
        folder = Path(cue.overlay).parent.parent
        manifest = read_json(folder / "applied.json") or {"schema_version": 2}
        items: list[dict[str, Any]] = manifest.get("items", [])
        if any(i.get("cache_key") == cue.key for i in items):
            return
        items.append({
            "cache_key": cue.key, "rendered_by": _MARK, "effect": cue.effect, "clip_id": cue.clip_id,
            "at_s": cue.at_s, "duration_s": cue.dur_s, "text": cue.text, "keys": cue.keys,
            "overlay": f"overlays/{cue.key}.mov", "preview": f"previews/{cue.key}.mp4",
            "poster": f"previews/{cue.key}.jpg", "created": _dt.datetime.now().isoformat(timespec="seconds"),
        })
        write_json(folder / "applied.json", {
            **manifest, "applied_dir": str(folder), "effects_library": str(self._effects.root), "items": items,
        })

    def clean_up(self) -> None:
        """Delete renders no session uses. Ones sent to Final Cut Pro stay: its projects link to them."""
        used = self._store.effect_keys()
        with self._record_lock:
            self._delete_unused(used)

    def _delete_unused(self, used: set[str]) -> None:
        for path in self._library_dir.glob("*/effects/*/applied.json"):
            manifest = read_json(path)
            items = manifest.get("items", [])
            stale = [i for i in items if i.get("rendered_by") == _MARK and not i.get("exported_at")
                     and i.get("cache_key") not in used]
            if not stale:
                continue
            for item in stale:
                for folder, suffix in (("overlays", "mov"), ("previews", "mp4"), ("previews", "jpg")):
                    (path.parent / folder / f"{item['cache_key']}.{suffix}").unlink(missing_ok=True)
            left = [i for i in items if i not in stale]
            if left:
                write_json(path, {**manifest, "items": left})
                continue
            path.unlink()
            for empty in (path.parent / "overlays", path.parent / "previews", path.parent, path.parent.parent):
                try:
                    empty.rmdir()
                except OSError:  # something else lives here
                    pass

    # ── what the cut carries ─────────────────────────────────────

    def _placed(self, session_id: int, plan: CutPlan) -> list[PlacedEffect]:
        """The session's effects on *plan*'s timeline, overlay file or not."""
        if not self._enabled:
            return []
        return place_effects(plan.shots, self._switched_on(self._store.get_effects(session_id).cues))

    def applied(self, session_id: int, plan: CutPlan) -> list[dict[str, Any]]:
        """The effects an export would carry, in timeline order, for the shot list."""
        library = {e.effect.id: e for e in self._effects.entries()}
        out = []
        for placed in self._placed(session_id, plan):
            cue, entry = placed.cue, library.get(placed.cue.effect)
            overlay = Path(cue.overlay)
            if not overlay.is_file():
                continue
            preview = overlay.parent.parent / "previews" / f"{cue.key}.mp4"
            out.append({
                "key": cue.key, "shot": placed.shot + 1, "effect": cue.effect,
                "name": entry.effect.name if entry else cue.effect, "source": entry.source if entry else "custom",
                "timeline_s": round(placed.timeline_s, 3), "duration_s": cue.dur_s,
                "text": cue.text if TEMPLATES[cue.template].captioned else "", "origin": cue.origin,
                "preview": str(preview) if preview.is_file() else None,
            })
        return out

    def remove(self, session_id: int, key: str) -> None:
        """Delete one effect for good; ``KeyError`` when the session has none with this *key*.

        Its render stays on disk until the next turn cleans up: another session
        may be rendering right now, and its new files are in no store yet.
        """
        with self._session_locks[session_id]:
            stored = self._store.get_effects(session_id)
            cue = next((c for c in stored.cues if c.key == key), None)
            if cue is None:
                raise KeyError(key)
            span = (cue.clip_id, cue.at_s, cue.at_s + cue.dur_s)
            # An automatic effect this one kept off the timeline must not take its place.
            cues = [c for c in stored.cues if c.key != key and (c.origin == "user" or not _overlaps(c, [span]))]
            self._store.save_effects(session_id, stored.model_copy(
                update={"cues": cues, "blocked": [*stored.blocked, span]}))

    # ── export ───────────────────────────────────────────────────

    def for_export(self, session_id: int, plan: CutPlan) -> tuple[list[EffectClip], list[str]]:
        """The effects that go into the project, and notes about what had to be left out."""
        clips: list[EffectClip] = []
        lost, silent = 0, set()
        for placed in self._placed(session_id, plan):
            cue = placed.cue
            if not Path(cue.overlay).is_file():
                lost += 1
                continue
            sounds = []
            for sound in cue.sfx:
                path = self._sounds_dir / sound.ref
                if path.is_file():
                    sounds.append((str(path), sound.offset_s, sound.gain_db))
                else:
                    silent.add(Path(sound.ref).stem)
            clips.append(EffectClip(placed.shot, cue.at_s, cue.dur_s, cue.overlay, cue.keys, sounds))
        notes = []
        if lost:
            notes.append(message("effects_lost", self._lang, n=lost))
        if silent:
            notes.append(message("effects_no_sound", self._lang, names=", ".join(sorted(silent))))
        return clips, notes

    def mark_exported(self, clips: list[EffectClip]) -> None:
        """Remember which renders a Final Cut Pro project now links to."""
        by_folder: dict[Path, set[str]] = {}
        for clip in clips:
            overlay = Path(clip.overlay)
            by_folder.setdefault(overlay.parent.parent, set()).add(overlay.stem)
        now = _dt.datetime.now().isoformat(timespec="seconds")
        with self._record_lock:
            for folder, keys in by_folder.items():
                manifest = read_json(folder / "applied.json")
                for item in manifest.get("items", []):
                    if item.get("cache_key") in keys:
                        item["exported_at"] = now
                if manifest:
                    write_json(folder / "applied.json", manifest)
