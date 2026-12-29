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
_LIST = r"(?P<{}>#\d+(?:\s*(?:[-–—~～、和与及]|至|到|and)\s*#?\d+)*)(?!\d)"
# "删掉 #3 和 #5" / "把 #3 整条删除"; not "不要删掉 #3", nor a part of a shot as in "删掉 #3 的后半句".
_DELETES = re.compile(
    r"(?<!不)(?<!不要)(?<!不能)(?<!别)(?<!not )(?<!n't )(?:删掉|删除|删去|去掉|drop|delete|remove)\s*"
    + _LIST.format("after") + r"(?!\s*(?:的|里|中|前|后|开头|结尾|末))"
    + "|" + _LIST.format("before") + r"\s*(?:整条|整段|全部|都)?(?:删掉|删除|删去)",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class Scope:
    """What a review allows to change, as indexes into the reviewed list."""

    change: frozenset[int]
    drop: frozenset[int]
    may_drop: frozenset[int]             # only the text says to delete it
    add_speech: bool


def scope_of(revisions: Iterable[Mapping[str, Any]], count: int) -> Scope:
    """Read the rows from the reviews' fields and from ``#12`` / ``#12–#19`` in their text.

    A review that names no row speaks of the day as a whole: every shot may be
    trimmed or moved, but narration still only goes when the review says so.
    """
    change: set[int] = set()
    drop: set[int] = set()
    may_drop: set[int] = set()
    add_speech = False
    for revision in revisions:
        dropped = _rows(revision.get("drop"))
        rows = _rows(revision.get("change")) | dropped
        rows |= _named(f"{revision.get('issue') or ''} {revision.get('action') or ''}", count)
        for found in _DELETES.finditer(str(revision.get("action") or "")):
            may_drop |= _named(found["after"] or found["before"], count)
        wants_speech = revision.get("add_speech") is True
        if not rows and not wants_speech:
            rows = set(range(1, count + 1))
        change |= rows
        drop |= dropped
        add_speech = add_speech or wants_speech
    return Scope(
        change=frozenset(r - 1 for r in change if 1 <= r <= count),
        drop=frozenset(r - 1 for r in drop if 1 <= r <= count),
        may_drop=frozenset(r - 1 for r in may_drop if 1 <= r <= count),
        add_speech=add_speech,
    )


def _named(text: str, count: int) -> set[int]:
    return {
        r for first, last in _ROWS.findall(text) for r in range(int(first), min(int(last or first), count) + 1)
    }


def _rows(raw: Any) -> set[int]:
    if not isinstance(raw, list):
        return set()
    texts = (str(r).strip().lstrip("#") for r in raw)
    return {int(t) for t in texts if t.isdigit()}


def keep_unmentioned(
    old: list[_ShotDict], new: list[_ShotDict], scope: Scope, rolls: Mapping[int, str],
) -> list[_ShotDict]:
    """*new* with everything put back that the review did not ask to change.

    What the review asked to drop goes, also when the redo returned it.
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

    row_of = _matched(old, new, scope.drop)
    returned = set(row_of.values())
    dropped = scope.drop | (scope.may_drop - returned)
    returned -= dropped
    gone = dropped | {
        i for i in range(len(old)) if i not in returned
        and ((i in scope.change and not is_a(old[i])) or host.get(i) in dropped)
    }

    def repeats(shot: _ShotDict) -> bool:
        """Mostly footage that was dropped."""
        return any(
            _clip(shot) == _clip(old[d]) and _overlap(shot, old[d]) * 2 > min(_length(shot), _length(old[d]))
            for d in scope.drop
        )

    changed_clips = {_clip(old[i]) for i in scope.change}

    # Shots stay in the reviewed order; the others go behind whatever they follow in the new list.
    out: list[tuple[int, _ShotDict]] = [
        (i, shot) for i, shot in enumerate(old) if i not in gone and not (i in movable and i in returned)
    ]
    before: _ShotDict | None = None
    skipped = False                      # the last main shot was a dropped one
    for n, shot in enumerate(new):
        row = row_of.get(n, -1)
        if row in dropped:
            row = -1                     # the same footage again, or a replacement from the same clip
        if row < 0 and repeats(shot):
            skipped = skipped or not is_cover(shot)
            continue
        if not is_cover(shot):
            skipped = False
        elif skipped and (row < 0 or host.get(row) in dropped):
            continue                     # lies over the dropped shot
        if row >= 0 and row not in movable:
            before = old[row]
            continue
        if row < 0 and is_a(shot) and not (scope.add_speech or _clip(shot) in changed_clips):
            continue
        item = shot if row < 0 or row in scope.change else old[row]
        if row >= 0 and repeats(item) and not repeats(old[row]):
            item = old[row]              # grew over the dropped shot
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


def _matched(old: list[_ShotDict], new: list[_ShotDict], drop: frozenset[int]) -> dict[int, int]:
    """New index → the old row it is a version of: same clip, most footage in common.

    Of two equal rows, one in *drop* comes last.
    """
    pairs = sorted(
        ((-_overlap(o, n), i in drop, abs(i - j), j, i) for i, o in enumerate(old) for j, n in enumerate(new)
         if _clip(o) == _clip(n)),
    )
    rows: dict[int, int] = {}
    for *_, j, i in pairs:
        if j not in rows and i not in rows.values():
            rows[j] = i
    return rows


def _overlap(a: _ShotDict, b: _ShotDict) -> float:
    return max(0.0, min(_num(a.get("out_s")), _num(b.get("out_s"))) - max(_num(a.get("in_s")), _num(b.get("in_s"))))


def _length(shot: _ShotDict) -> float:
    return _num(shot.get("out_s")) - _num(shot.get("in_s"))


def _num(value: Any) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return 0.0


def _clip(shot: _ShotDict) -> int:
    return int(_num(shot.get("clip_id")))
