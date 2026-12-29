"""Which narration a rough cut left out, and putting it back — pure, no I/O."""

from __future__ import annotations

import re
from collections.abc import Container, Iterable, Mapping, Sequence

from ..domain.models import ClipDetail, CutPlan, Shot, UnusedReason
from .cover import place_covers

HARDLY_SPEECH = 12                   # at most this much is a "wow" or a "thank you"
_REAL_SPEECH = 40                    # with this much, "nothing said" is not true
_EPS = 0.01

_REFS = r"#\d+(?:\s*[/、,，]\s*#?\d+)*"
_GROUP = re.compile(rf"\s*[（(]\s*{_REFS}[^（()）]{{0,4}}[）)]")
_SAYS_NOTHING = re.compile(r"无实质|没有实质|无台词|没有台词|无解说|转写|语气词|no (?:real |substantive )?speech", re.IGNORECASE)


def speech_length(text: str) -> int:
    """How much is said: Chinese and Japanese characters plus words of other languages."""
    return len(re.findall(r"[\u3040-\u30ff\u4e00-\u9fff]|[^\W_\u3040-\u30ff\u4e00-\u9fff]+(?:'\w+)?", text))


def noted_reason(note: str, clip_id: int) -> str:
    """What the day's note says about leaving the clip out, or "".

    One clause usually speaks of many clips at once, either "why (#7/#9)" or
    "#7/#9 why"; the ids themselves say nothing here and are left out.
    """
    own = re.compile(rf"#{clip_id}(?!\d)|(?<=/){clip_id}(?!\d)")
    clause = next((c for c in reversed(re.split(r"[。；;\n]|\. ", note)) if own.search(c)), "")
    start = 0
    for group in _GROUP.finditer(clause):
        if own.search(group.group()):
            clause = re.sub(r"^[\s，,、]*(?:和|以及|及|and )?", "", clause[start:group.start()])
            break
        start = group.end()
    # "#3 a repeat (…)、#6 laughter": the item about this clip, if each has its own words.
    items = re.split(r"、(?![^（(]*[）)])", clause)
    item = next((i for i in items if own.search(i)), "")
    if re.sub(rf"{_REFS}|[\s、，,]", "", item):
        clause = item
    return re.sub(rf"^[^#]{{0,4}}{_REFS}\s*等?", "", clause).strip(" ，,：:")


def doubtful(reason: str, spoken: str) -> bool:
    """The reason says there is no speech, but there is."""
    return bool(_SAYS_NOTHING.search(reason)) and speech_length(spoken) >= _REAL_SPEECH


def unfounded(written: UnusedReason, spoken: str, kept: Container[int]) -> bool:
    """The written reason does not fit: something is said after all, or it points to a clip that was not kept."""
    if not written.look and any(int(i) not in kept for i in re.findall(r"#(\d+)", written.reason)):
        return True
    if written.kind == "silent":
        return speech_length(spoken) >= _REAL_SPEECH
    if written.kind in ("repeat", "better_take"):
        return not any(c in kept for c in written.same_as)
    return doubtful(written.reason, spoken)


def day_versions(plans: Iterable[CutPlan], day: str) -> list[frozenset[int]]:
    """The narration of each version of *day*, oldest first.

    A version that only changed pictures is not a new one, and what the user
    added back does not count as the director's choice.
    """
    versions: list[frozenset[int]] = []
    for plan in plans:
        clips = frozenset(
            s.clip_id for s in plan.shots if s.roll == "a" and s.clip_date == day and s.clip_id not in plan.added
        )
        if clips and (not versions or versions[-1] != clips):
            versions.append(clips)
    return versions


# ── adding back ──────────────────────────────────────────────────

def original(plan: CutPlan) -> CutPlan:
    """The plan as the director made it, without what the user added back."""
    if plan.base is None:
        return plan
    return _with_shots(plan, plan.base).model_copy(update={"added": [], "base": None})


def with_added(plan: CutPlan, added: Sequence[int], details: Mapping[int, ClipDetail], day_of: Mapping[int, str]) -> CutPlan:
    """The director's plan plus the *added* clips, each at its shooting time.

    Always built from the director's own shots, so taking a clip out again leaves
    no trace. No other shot changes, except that a cover ends with the narration
    it lies on instead of running onto the new clip.
    """
    plan = original(plan)
    used = {s.clip_id for s in plan.shots}
    wanted = [c for c in dict.fromkeys(added) if c in details and c not in used]
    if not wanted:
        return plan
    shots = list(plan.shots)
    for clip_id in sorted(wanted, key=lambda c: details[c].capture_time or ""):
        shots = _insert(shots, details[clip_id], day_of[clip_id], details)
    return _with_shots(plan, shots).model_copy(update={"added": wanted, "base": list(plan.shots)})


def _with_shots(plan: CutPlan, shots: list[Shot]) -> CutPlan:
    total = round(sum(max(0.0, s.out_s - s.in_s) for s in shots if s.placement != "cover"), 3)
    within = True
    if plan.target_min_s is not None and plan.target_max_s is not None:
        within = plan.target_min_s <= total <= plan.target_max_s
    return plan.model_copy(update={"shots": shots, "total_s": total, "within_target": within})


def _insert(shots: list[Shot], clip: ClipDetail, day: str, details: Mapping[int, ClipDetail]) -> list[Shot]:
    taken = clip.capture_time or ""

    def when(shot: Shot) -> str:
        detail = details.get(shot.clip_id)
        return (detail.capture_time if detail else None) or ""

    of_day = [i for i, s in enumerate(shots) if s.clip_date == day]
    main = [i for i in of_day if shots[i].placement != "cover"]
    spoken = [i for i in main if shots[i].roll == "a"]
    earlier = [i for i in spoken or main if when(shots[i]) <= taken]
    if earlier:
        at = max(earlier, key=lambda i: (when(shots[i]), i)) + 1
        while at < len(shots) and at in of_day and shots[at].placement == "cover":
            at += 1
    else:
        at = min(of_day, default=len(shots))
    while at in main and shots[at].roll != "a" and when(shots[at]) <= taken:
        at += 1

    start, end = _speech_span(clip)
    neighbour = shots[at - 1] if at - 1 in of_day else shots[at] if at in of_day else None
    path = clip.library_path or clip.source_path
    new = Shot(
        clip_id=clip.clip_id, roll="a", in_s=start, out_s=end,
        content="".join(s.text for s in clip.segments), chapter=neighbour.chapter if neighbour else day,
        clip_label=path.rsplit("/", 1)[-1] if path else "", clip_date=day,
        thumb_ref=f"/api/clips/{clip.clip_id}/thumbnail", clip_path=path,
    )
    first = at
    while first - 1 in of_day and (shots[first - 1].roll == "a" or shots[first - 1].placement == "cover"):
        first -= 1
    passage = shots[first:at]
    if _runs_over(passage):
        passage = place_covers(passage, details)
    return [*shots[:first], *passage, new, *shots[at:]]


def _speech_span(clip: ClipDetail) -> tuple[float, float]:
    end = clip.duration_s or 0.0
    if not clip.segments:
        return 0.0, end
    last = clip.segments[-1].end_s
    return max(0.0, clip.segments[0].start_s), min(last, end) if end else last


def _runs_over(passage: Sequence[Shot]) -> bool:
    """Whether a cover goes on past the end of the narration in *passage*."""
    end = start = 0.0
    host: Shot | None = None
    covers: list[float] = []
    for shot in passage:
        length = max(0.0, shot.out_s - shot.in_s)
        if shot.placement != "cover":
            host, start, end = shot, end, end + length
        elif host is not None:
            covers.append(start + (host.in_s if shot.cover_at_s is None else shot.cover_at_s) - host.in_s + length)
    return any(c > end + _EPS for c in covers)
