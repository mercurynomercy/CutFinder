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
"""

from __future__ import annotations

import datetime as _dt
import hashlib
import json
import logging
import math
import re
import tempfile
import threading
from collections.abc import Callable, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ..cutplan.fcp_timeline import EffectRecord
from ..cutplan.fcpxml import EffectClip, effect_key
from ..cutplan.habits import disliked
from ..cutplan.prompts import message
from ..domain.models import (
    ClipBrief,
    ClipDetail,
    CutPlan,
    EffectCue,
    EffectDef,
    EffectSfx,
    EffectTweak,
    SessionEffects,
    Shot,
    SoundDef,
)
from ..effects.catalog import FALLBACK, TEMPLATES, WORDS, builtin, variant
from ..effects.library import EffectLibrary, read_json, write_json
from ..effects.placement import Window, fit_beat, place_effects, visible_windows
from ..ports.cutplan import CutSessionStore, FootageRetriever
from ..ports.effects import EffectPicker, EffectRenderer, EffectUnavailable, Line, Moment, NewEffect, RenderJob
from ..sounds.library import SoundLibrary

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


def _file(detail: ClipDetail | None) -> Path | None:
    """The clip's library copy, else its original."""
    paths = (detail.library_path, detail.source_path) if detail else ()
    return next((Path(p) for p in paths if p and Path(p).is_file()), None)


def _spread(clips: list[ClipBrief], count: int) -> list[ClipBrief]:
    """At most *count* of *clips*, evenly spaced."""
    step = max(1, math.ceil(len(clips) / count))
    return clips[::step]


def _made(cue: EffectCue) -> bool:
    """All of its videos are there."""
    return all(Path(path).is_file() for path in cue.files.values())


def _drawn(tweak: EffectTweak) -> EffectTweak:
    """What matters for drawing: layers that are not used are drawn all the same."""
    return tweak.model_copy(update={"without": []})


def _related(line: str, clips: list[ClipBrief], own: int) -> ClipBrief | None:
    """The B-roll that shows what *line* talks about: the one with the most tags named in it."""
    said = line.lower()
    named = {c.clip_id: sum(len(t) for t in set(c.tags) if len(t) > 1 and t.lower() in said) for c in clips}
    best = max((c for c in clips if c.roll == "b" and c.clip_id != own), key=lambda c: named[c.clip_id], default=None)
    return best if best is not None and named[best.clip_id] else None


def effect_label(name: str, text: str) -> str:
    """What an effect is called in Final Cut Pro and in the chat: its name and its caption."""
    name = re.sub(r"（.*?）", "", name)   # hints for the model
    return f"{name} {text}" if text else name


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
        habits: Callable[[], list[str]] = list,
        own_sounds: SoundLibrary | None = None,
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
        self._habits = habits
        self._own_sounds = own_sounds
        self._record_lock = threading.Lock()  # an export may run while a turn renders

    @property
    def library(self) -> EffectLibrary:
        return self._effects

    @property
    def enabled(self) -> bool:
        """The switch for all effects."""
        return self._enabled

    def _enabled_effects(self) -> list[EffectDef]:
        library = self._effects.load()
        off = self.unwanted(library)
        return [e for e in library if e.id not in off]

    def unwanted(self, library: list[EffectDef]) -> set[str]:
        """Effects never to choose unasked: switched off, named as disliked, or a single part of another."""
        singles = {e.id for e in library if TEMPLATES[e.template].of}
        return self._effects.disabled() | disliked(self._habits(), library) | singles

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
            self._update(session_id, plan, on_step)
        except Exception as exc:  # noqa: BLE001
            logger.exception("Effects failed for session #%s", session_id)
            on_step(message("effects_failed", self._lang, reason=str(exc)[:200]), True)

    def _update(self, session_id: int, plan: CutPlan, on_step: Callable[[str, bool], None]) -> None:
        stored = self._store.get_effects(session_id)
        in_plan = {s.clip_id for s in plan.shots}
        kept = [c for c in stored.cues if c.clip_id in in_plan and _made(c)]
        # An overlay deleted by hand is made again: its line counts as new.
        gone = [c for c in stored.cues if c not in kept]
        kept = self._up_to_date(plan.shots, kept, on_step)
        seen = [s for s in stored.seen if s[0] in in_plan
                and not any(c.clip_id == s[0] and s[1] <= c.at_s + c.dur_s and c.at_s <= s[2] for c in gone)]
        library = self._enabled_effects()
        # With every effect switched off nothing is picked, and the lines stay new for later.
        lines = self._new_lines(plan.shots, seen) if library else []
        if lines:
            on_step(message("effects_picking", self._lang), True)
            proposed: list[_Pick] = []
            for start in range(0, len(lines), _LINES_PER_CALL):
                chunk = lines[start:start + _LINES_PER_CALL]
                moments, new = self._picker.pick([line for line, _ in chunk], library)
                library = self._with_new(library, new, moments)
                proposed += self._to_picks(chunk, moments, new, library)
            chosen = self._choose(plan.shots, self._switched_on(kept), proposed, library)
            kept += self._render_all(plan.shots, chosen, on_step)
            seen += [(line.clip_id, line.start_s, line.end_s) for line, _ in lines]
        self._store.save_effects(session_id, SessionEffects(cues=kept, seen=seen))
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

    def _new_lines(self, shots: list[Shot], seen: list[tuple[int, float, float]]) -> list[tuple[Line, Window]]:
        """What is said (or shown) in the visible parts of the cut and was not looked at before."""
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
                ):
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
                         dur_s=template.dur_s, text=text, score=score, sfx=list(template.sfx), version=template.version)

    def _choose(self, shots: list[Shot], kept: list[EffectCue], proposed: list[_Pick],
                library: list[EffectDef]) -> list[_Pick]:
        """The picks that fit next to *kept*, best first, after the vision model has seen them."""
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

    def _up_to_date(self, shots: list[Shot], cues: list[EffectCue],
                    on_step: Callable[[str, bool], None] | None = None) -> list[EffectCue]:
        """*cues*, those drawn by an older version of their template drawn again where possible."""
        old = [c for c in self._switched_on(cues) if c.version != TEMPLATES[c.template].version]
        effects = {e.id: e for e in self._effects.load()} if old else {}
        fresh: dict[int, EffectCue] = {}
        for n, cue in enumerate(old, start=1):
            if on_step is not None:
                on_step(message("effects_rendering", self._lang, n=n, total=len(old)), False)
            try:
                now = cue.model_copy(update={"version": TEMPLATES[cue.template].version})
                made = self._render_exact(now, effects[cue.effect], self._clip_path(shots, cue),
                                          self._folder(shots, cue), self._scene(_Pick(cue, cue.text)))
                with self._record_lock:
                    self._record(made)
                fresh[id(cue)] = made
            except Exception as exc:  # noqa: BLE001 — the old picture is still better than none
                logger.warning("Effect %s at %.1fs keeps its old look: %s", cue.effect, cue.at_s, exc)
        return [fresh.get(id(c), c) for c in cues]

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
        """The cue with its overlay; a plain punch-in when the effect does not work here, else ``None``."""
        try:
            return self._render_exact(cue, effect, clip, folder, scene)
        except EffectUnavailable as exc:
            logger.info("Effect %s does not work at %.1fs of %s: %s", effect.id, cue.at_s, clip.name, exc)
            if effect.template == FALLBACK or not cue.text or FALLBACK in self._effects.disabled():
                return None
            plain = builtin(TEMPLATES[FALLBACK])
            return self._render(self._cue(plain, cue.clip_id, cue.at_s, cue.text, cue.score), plain, clip, folder)
        except Exception as exc:  # noqa: BLE001 — one bad moment must not cost the others
            logger.warning("Effect %s failed at %.1fs of %s: %s", effect.id, cue.at_s, clip.name, exc)
            return None

    def _render_exact(self, cue: EffectCue, effect: EffectDef, clip: Path, folder: Path,
                      scene: tuple[Path, float] | None = None) -> EffectCue:
        """The cue with its overlay, reused when it was made before."""
        stat = clip.stat()
        look = [_RENDER_VERSION, effect.template, cue.version, effect.params, cue.text, str(clip), stat.st_size,
                int(stat.st_mtime), cue.at_s, cue.dur_s]
        if scene is not None:
            look += [str(scene[0]), scene[1]]
        layers = TEMPLATES[effect.template].layers(cue.text)
        if layers:
            look.append(layers)
        drawn = _drawn(cue.tweak)
        if drawn != EffectTweak():
            look.append(drawn.model_dump())
        key = hashlib.sha256(json.dumps(look, ensure_ascii=False, sort_keys=True).encode()).hexdigest()[:16]
        overlay = folder / "overlays" / (f"{key}-{layers[0]}.mov" if layers else f"{key}.mov")
        made = next((i for i in read_json(folder / "applied.json").get("items", []) if i.get("cache_key") == key), None)
        if made is not None:
            stored = cue.model_copy(update={
                "key": key, "overlay": str(overlay), "layers": layers, "keys": [tuple(k) for k in made["keys"]]})
            if _made(stored):
                return stored
        result = self._renderer.render(
            RenderJob(key, clip, cue.at_s, effect.template, effect.params, cue.text, folder, scene, drawn))
        if drawn.model_copy(update={"seed": ""}) == EffectTweak():
            self._effects.add_sample(effect.id, result.preview, result.poster)
        return cue.model_copy(update={"key": key, "overlay": str(result.overlay), "layers": result.layers, "keys": result.keys})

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

    # ── for a Final Cut Pro project ──────────────────────────────

    def frame(self, clip: Path, at_s: float, out: Path) -> Path:
        """Write the clip's picture at *at_s* as a JPEG."""
        return self._renderer.frame(clip, at_s, out)

    def make(self, effect: EffectDef, clip: Path, clip_id: int, at_s: float, text: str, line: str, day: str,
             tweak: EffectTweak = EffectTweak()) -> EffectCue:
        """Render *effect* for one moment of any file; :class:`EffectUnavailable` when the picture does not allow it.

        *day* names the folder for footage that is not in the library.
        """
        cue = self._cue(effect, clip_id, at_s, text, 0).model_copy(update={"tweak": tweak})
        shot = Shot(clip_id=clip_id, roll="a", in_s=0, out_s=0, clip_path=str(clip), clip_date=day)
        made = self._render_exact(cue, effect, clip, self._folder([shot], cue), self._scene(_Pick(cue, line)))
        with self._record_lock:
            self._record(made)
        return made

    def record_of(self, overlay: Path, key: str) -> EffectRecord:
        """What the file next to an overlay says about it; empty when it is gone."""
        items = read_json(overlay.parent.parent / "applied.json").get("items", [])
        item = next((i for i in items if i.get("cache_key") == key), None)
        if item is None:
            return EffectRecord()
        effect = next((e for e in self._effects.load() if e.id == item["effect"]), None)
        return EffectRecord(
            effect=item["effect"], name=effect_label(effect.name, "") if effect else item["effect"],
            text=item.get("text", "") if effect and TEMPLATES[effect.template].captioned else "",
            at_s=item["at_s"], dur_s=item["duration_s"], keys=tuple((k[0], k[1], k[2], k[3]) for k in item["keys"]),
            tweak=EffectTweak(**item.get("tweak", {})), layers=tuple(item.get("layers", ())),
            sounds=frozenset(Path(s.ref).stem for s in TEMPLATES[effect.template].sfx) if effect else None,
        )

    def own_sound(self, effect_id: str, plays: str | None = None) -> SoundDef | None:
        """The user's sound that this effect plays, when there is one to be used.

        *plays* is the id of the one at a single place, also when it is switched off by now, or "" for none there.
        """
        chosen = self._effects.sounds().get(effect_id) if plays is None else plays
        if not chosen or self._own_sounds is None:
            return None
        try:
            sound = self._own_sounds.get(chosen)
        except KeyError:
            return None
        return sound if sound.enabled or plays else None

    def sounds_of(self, effect_id: str, own: SoundDef | None) -> tuple[list[tuple[str, float, float]], set[str]]:
        """What an effect plays with the user's sound *own*, or without; see :meth:`_sounds`."""
        effect = next(e for e in self._effects.load() if e.id == effect_id)
        return self._sounds(TEMPLATES[effect.template].sfx, own)

    def _sounds(self, sfx: Sequence[EffectSfx], own: SoundDef | None) -> tuple[list[tuple[str, float, float]], set[str]]:
        """The sounds as (file, delay, gain), and the names of those this Mac lacks.

        *own* takes the place of all of them, at the moment of the loudest.
        """
        file = self._own_sounds.file(own) if own is not None and self._own_sounds is not None else None
        if own is not None and file is not None and self._own_sounds is not None:
            if not own.used:             # projects link to the file from now on
                self._own_sounds.change(own.id, used=True)
            return [(str(file), max(sfx, key=lambda s: s.gain_db).offset_s if sfx else 0, own.gain_db)], set()
        found, silent = [], set()
        for sound in sfx:
            path = self._sounds_dir / sound.ref
            if path.is_file():
                found.append((str(path), sound.offset_s, sound.gain_db))
            else:
                silent.add(Path(sound.ref).stem)
        return found, silent

    def effect_clip(self, cue: EffectCue, name: str, shot: int = 0, plays: str | None = None) -> tuple[EffectClip, set[str]]:
        """*cue* as something to write into a project, and the names of the sounds this Mac lacks.

        For *plays*, see :meth:`own_sound`.
        """
        own = self.own_sound(cue.effect, plays)
        sounds, silent = self._sounds(cue.sfx, own)
        template = TEMPLATES[cue.template]
        videos = []
        for layer, path in cue.files.items():
            if layer in cue.tweak.without:
                continue
            label = effect_label(name, cue.text if template.captioned and layer in ("", WORDS) else "")
            if layer:
                part = message("part_caption", self._lang) if layer == WORDS else template.parts[layer][self._lang == "en"]
                label = f"{name} · {effect_label(part, cue.text) if layer == WORDS else part}"
            videos.append((path, label))
        (lowest, label), *above = videos
        return EffectClip(shot, cue.at_s, cue.dur_s, lowest, cue.keys, sounds, label, above, own.name if own else ""), silent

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
            "overlay": f"overlays/{Path(cue.overlay).name}", **({"layers": cue.layers} if cue.layers else {}),
            "preview": f"previews/{cue.key}.mp4",
            "poster": f"previews/{cue.key}.jpg", "created": _dt.datetime.now().isoformat(timespec="seconds"),
            **({"tweak": _drawn(cue.tweak).model_dump()} if _drawn(cue.tweak) != EffectTweak() else {}),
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
                key = item["cache_key"]
                videos = [f"{key}-{layer}.mov" for layer in item.get("layers", ())] or [f"{key}.mov"]
                for name in (*(f"overlays/{v}" for v in videos), f"previews/{key}.mp4", f"previews/{key}.jpg"):
                    (path.parent / name).unlink(missing_ok=True)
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

    # ── export ───────────────────────────────────────────────────

    def for_export(self, session_id: int, plan: CutPlan) -> tuple[list[EffectClip], list[str]]:
        """The effects that go into the project, and notes about what had to be left out."""
        if not self._enabled:
            return [], []
        clips: list[EffectClip] = []
        lost = 0
        silent: set[str] = set()
        names = {e.id: e.name for e in self._effects.load()}
        placed = place_effects(plan.shots, self._switched_on(self._store.get_effects(session_id).cues))
        # Not saved here: a turn may be changing the session's effects at the same time.
        for spot, cue in zip(placed, self._up_to_date(plan.shots, [p.cue for p in placed])):
            if not _made(cue):
                lost += 1
                continue
            clip, missing = self.effect_clip(cue, names.get(cue.effect, ""), spot.shot)
            clips.append(clip)
            silent |= missing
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
            by_folder.setdefault(overlay.parent.parent, set()).add(effect_key(clip.overlay))
        now = _dt.datetime.now().isoformat(timespec="seconds")
        with self._record_lock:
            for folder, keys in by_folder.items():
                manifest = read_json(folder / "applied.json")
                for item in manifest.get("items", []):
                    if item.get("cache_key") in keys:
                        item["exported_at"] = now
                if manifest:
                    write_json(folder / "applied.json", manifest)
