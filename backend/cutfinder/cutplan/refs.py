"""Clip references in the director's texts: ``#59`` → ``A-0040`` — pure, no I/O.

Stored texts keep the catalog id, because a clip's name changes when it is moved
between A and B; the current name is put in when a text is shown. Names start
over every shooting day, so a clip of another day also gets its date.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass

# "#59", "clip 59", "clip59" and "clip_id 59", which older notes used.
_CLIP = re.compile(r"#(\d+)|(?<![A-Za-z])clip(?:_id)?\s*[#=]?\s*(\d+)(?![\d-])", re.IGNORECASE)
# Numbers that stand alone, "93–96" or "18/21/23"; not a time, a date, an amount or a count.
_BARE = re.compile(
    r"(?<![A-Za-z0-9_#.:/\-–$¥￥第约共])(?<![第约共] )\d+(?:[/–]\d+)*(?![A-Za-z0-9_.:/\-–%])"
    r"(?!\s*(?:秒|分|点|时(?!长)|月|日|号|岁|元|刀|块|条|个|家|度|遍|段|次|人|天|年|种|杯|镜|s\b))"
)
_ROW = re.compile(r"#(\d+)(?:\s*[-–—~～]\s*#(\d+))?")


@dataclass(frozen=True)
class ClipRef:
    """A clip as the user knows it."""

    clip_id: int
    name: str                        # "A-0040"
    day: str                         # local shooting day, "" when unknown
    path: str = ""


class Refs:
    """Puts names into texts and remembers which clips it named."""

    def __init__(self, find: Callable[[int], ClipRef | None], lang: str = "zh") -> None:
        self._find = find
        self._lang = lang
        self._known: dict[int, ClipRef | None] = {}

    def clip(self, clip_id: int) -> ClipRef | None:
        if clip_id not in self._known:
            self._known[clip_id] = self._find(clip_id)
        return self._known[clip_id]

    def label(self, clip_id: int, day: str = "") -> str:
        """The clip's name, with its date outside of *day*."""
        clip = self.clip(clip_id)
        if clip is None:
            return "a deleted clip" if self._lang == "en" else "已删除的素材"
        if not clip.day or clip.day == day:
            return clip.name
        _, month, date = clip.day.split("-")
        return f"{int(month)}/{int(date)} {clip.name}"

    def marked(self, text: str, day: str) -> str:
        """Older notes gave bare ids ("7/9/14"); write them as ``#7/#9/#14``.

        Only when every number is a clip of *day*, and never in a text that marks
        its ids already.
        """
        if not day or any(c and c.day == day for c in map(self.clip, map(int, re.findall(r"#(\d+)", text)))):
            return text
        date = "/".join(str(int(part)) for part in day.split("-")[1:])

        def mark(m: re.Match[str]) -> str:
            clips = [self.clip(int(n)) for n in re.findall(r"\d+", m.group())]
            if m.group() == date or any(c is None or c.day != day for c in clips):
                return m.group()
            return re.sub(r"\d+", r"#\g<0>", m.group())
        return _BARE.sub(mark, text)

    def named(self, text: str, day: str = "", used: dict[str, ClipRef] | None = None) -> str:
        """*text* with every clip id replaced; *used* collects label → clip.

        A day is cut from its own clips only, so in a text about *day* the number
        of another day's clip is really a row of the shot list.
        """
        def put(m: re.Match[str]) -> str:
            clip_id = int(m.group(1) or m.group(2))
            clip = self.clip(clip_id)
            if clip is None and m.group(1) is None:
                return m.group(0)
            if day and clip is not None and clip.day != day:
                return self.named_rows(f"#{clip_id}", None)
            label = self.label(clip_id, day)
            if clip is not None and used is not None:
                used[label] = clip
            return label
        return _CLIP.sub(put, text)

    def named_shot(self, text: str, day: str = "") -> str:
        """A shot's own text: some models number the shots there, others name clips."""
        def put(m: re.Match[str]) -> str:
            clip = self.clip(int(m.group(1)))
            return clip.name if clip is not None and clip.day == day else self.named_rows(m.group(0), None)
        return re.sub(r"#(\d+)", put, text)

    def named_rows(self, text: str, rows: Sequence[int] | None, day: str = "",
                   spans: Sequence[Sequence[float]] | None = None) -> str:
        """A review's text, where ``#30`` is the 30th shot of the day it reviewed.

        *rows* are the clips of those shots and *spans* the seconds they use;
        reviews made before they were kept can only say which shot it was.
        """
        def label(clip: int, first: int, last: int) -> str:
            """The clip's name, with the seconds meant when the day uses other parts of it as well."""
            name = self.label(clip, day)
            mine = [i for i in range(first - 1, last) if rows and rows[i] == clip]
            if not rows or not spans or len(mine) == list(rows).count(clip):
                return name
            times = ("、" if self._lang == "zh" else ", ").join(
                f"{round(spans[i][0], 1):g}–{round(spans[i][1], 1):g}" for i in mine)
            return f"{name}（{times} 秒）" if self._lang == "zh" else f"{name} ({times} s)"

        def put(m: re.Match[str]) -> str:
            first, last = int(m.group(1)), int(m.group(2) or m.group(1))
            if rows and 1 <= first <= last <= len(rows):
                clips = list(dict.fromkeys(rows[first - 1:last]))
                ends = clips if len(clips) < 3 else [clips[0], clips[-1]]
                return ("–" if len(clips) != 2 else "、" if self._lang == "zh" else ", ").join(
                    label(c, first, last) for c in ends)
            span = str(first) if first == last else f"{first}–{last}"
            return f"shot {span}" if self._lang == "en" else f"第 {span} 个镜头"
        return _ROW.sub(put, text)
