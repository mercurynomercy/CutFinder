"""Holding a redone day to what the review asked for — pure, no I/O.

The review names shots by their row in the day's shot list (counted from 1). The
model that redoes the day returns a whole new list; only the rows the review spoke
of may differ from the cut that was reviewed.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Any

_ShotDict = dict[str, Any]

_ROWS = re.compile(r"#(\d+)(?:\s*(?:[-–—~～]|至|到)\s*#?(\d+))?")


@dataclass(frozen=True)
class Scope:
    """What a review allows to change, as indexes into the reviewed list."""

    change: frozenset[int]
    drop: frozenset[int]
    add_speech: bool


def scope_of(revisions: Iterable[Mapping[str, Any]], count: int) -> Scope:
    """Read the rows from the reviews' fields and from ``#12`` / ``#12–#19`` in their text.

    A review that names no row speaks of the day as a whole: every shot may be
    trimmed or moved, but narration still only goes when the review says so.
    """
    change: set[int] = set()
    drop: set[int] = set()
    add_speech = False
    for revision in revisions:
        dropped = _rows(revision.get("drop"))
        rows = _rows(revision.get("change")) | dropped
        for first, last in _ROWS.findall(f"{revision.get('issue') or ''} {revision.get('action') or ''}"):
            rows |= set(range(int(first), min(int(last or first), count) + 1))
        wants_speech = revision.get("add_speech") is True
        if not rows and not wants_speech:
            rows = set(range(1, count + 1))
        change |= rows
        drop |= dropped
        add_speech = add_speech or wants_speech
    return Scope(
        change=frozenset(r - 1 for r in change if 1 <= r <= count),
        drop=frozenset(r - 1 for r in drop if 1 <= r <= count),
        add_speech=add_speech,
    )


def _rows(raw: Any) -> set[int]:
    if not isinstance(raw, list):
        return set()
    texts = (str(r).strip().lstrip("#") for r in raw)
    return {int(t) for t in texts if t.isdigit()}


def keep_unmentioned(
    old: list[_ShotDict], new: list[_ShotDict], scope: Scope, rolls: Mapping[int, str],
) -> list[_ShotDict]:
    """*new* with everything put back that the review did not ask to change.

    *rolls* gives each clip's roll from the catalog (the model's own can be wrong).
    """
    def is_a(shot: _ShotDict) -> bool:
        return rolls.get(_clip(shot)) == "a"

    def is_cover(shot: _ShotDict) -> bool:
        return not is_a(shot) and shot.get("placement") == "cover"

    host: dict[int, int] = {}            # cover → the shot it lies over
    main = -1
    for i, shot in enumerate(old):
        if is_cover(shot):
            host[i] = main
        else:
            main = i
    # A cover goes where its shot goes, though it stays as it was.
    movable = scope.change | {c for c, h in host.items() if h in scope.change}

    row_of = _matched(old, new)
    returned = set(row_of.values())
    gone = {
        i for i in range(len(old)) if i not in returned
        and (i in scope.drop or (i in scope.change and not is_a(old[i])) or host.get(i) in scope.drop - returned)
    }
    changed_clips = {_clip(old[i]) for i in scope.change}

    # Shots stay in the reviewed order; the others go behind whatever they follow in the new list.
    out: list[tuple[int, _ShotDict]] = [
        (i, shot) for i, shot in enumerate(old) if i not in gone and not (i in movable and i in returned)
    ]
    before: _ShotDict | None = None
    for n, shot in enumerate(new):
        row = row_of.get(n, -1)
        if row >= 0 and row not in movable:
            before = old[row]
            continue
        if row < 0 and is_a(shot) and not (scope.add_speech or _clip(shot) in changed_clips):
            continue
        item = shot if row < 0 or row in scope.change else old[row]
        at = 0 if before is None else next(k for k, (_, s) in enumerate(out) if s is before) + 1
        if not is_cover(item):
            while at < len(out) and is_cover(out[at][1]):
                at += 1
        out.insert(at, (row, item))
        before = item

    # A cover whose shot moved away without it follows now.
    for c in sorted(set(host) & movable - returned - gone):
        if not any(r == host[c] for r, _ in out):
            continue
        cover = out.pop(next(k for k, (r, _) in enumerate(out) if r == c))
        at = next(k for k, (r, _) in enumerate(out) if r == host[c]) + 1
        while at < len(out) and is_cover(out[at][1]) and 0 <= out[at][0] < c:
            at += 1
        out.insert(at, cover)
    return [shot for _, shot in out]


def _matched(old: list[_ShotDict], new: list[_ShotDict]) -> dict[int, int]:
    """New index → the old row it is a version of: same clip, most footage in common."""
    pairs = sorted(
        ((-_overlap(o, n), abs(i - j), j, i) for i, o in enumerate(old) for j, n in enumerate(new)
         if _clip(o) == _clip(n)),
    )
    rows: dict[int, int] = {}
    for _, _, j, i in pairs:
        if j not in rows and i not in rows.values():
            rows[j] = i
    return rows


def _overlap(a: _ShotDict, b: _ShotDict) -> float:
    return max(0.0, min(_num(a.get("out_s")), _num(b.get("out_s"))) - max(_num(a.get("in_s")), _num(b.get("in_s"))))


def _num(value: Any) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return 0.0


def _clip(shot: _ShotDict) -> int:
    return int(_num(shot.get("clip_id")))
