"""Why each narration clip was left out — the prompt, and reading the answer. Pure, no I/O.

Asked once the cut is final, a few clips at a time, with everything that is
said in them and in the narration that was kept. The director's own note is
written along with the shots and usually has one sentence for many clips.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from ..domain.models import UnusedReason

KINDS = ("silent", "repeat", "better_take", "offtopic", "pacing", "quality", "other")
PER_CALL = 8                         # more clips at once and local models get vague


@dataclass(frozen=True)
class Spoken:
    """A narration clip and what is said in it (for a kept one, in the part that is used)."""

    clip_id: int
    name: str
    text: str
    time: str = ""
    duration_s: float = 0.0


_SYSTEM_ZH = """你是 vlog 剪辑助理。初剪已经定稿，下面的口播素材没有用上。请逐条说明为什么可以不用，帮作者复查有没有漏掉好内容。

规则：
- 只根据给出的台词判断。你看不到画面，也听不到声音；除非台词自己提到，不要说画面、声音或表情有问题。
- 每条素材单独写理由，必须提到这条台词里的具体内容。不要几条共用一句话，不要写“无实质内容”这类空话。
- 说“重复”或“有更好的一遍”时，必须真的讲了同一件事，并在 same_as 里写出是哪条留用素材。只是同一个话题不算重复。
- 没用上的素材都不在成片里，不要拿其中一条当理由删另一条（比如“另一条没用上的讲得更完整”）。
- 如果台词有留用素材里没有的信息、笑点或情节，就是值得复看：look 写 true，reason 写清楚这条独有的是什么。拿不准也写 true。
- {target}
- 素材一律写成 A-0003 这样的名字。

kind 只能是：
repeat（和留用素材重复）、better_take（同一段话有更好的一遍）、offtopic（离题）、pacing（内容可有可无，拖慢节奏）、quality（台词里提到拍摄或收音有问题）、silent（几乎没说话）、other（其他）

只输出 JSON，每条素材一项，一条都不能漏：
{{"clips":[{{"clip":"A-0003","says":"不超过 20 字，这条讲了什么","kind":"repeat","same_as":["A-0007"],"reason":"一两句话","look":false}}]}}"""

_SYSTEM_EN = """You assist the editor of a vlog. The rough cut is final and the narration clips below are not in it.
Say for each one why it can be left out, so that the author can check that nothing good was missed.

Rules:
- Judge only by the words given. You cannot see or hear the clip: unless the words say so, do not claim that picture, sound or expression is bad.
- Give every clip a reason of its own that mentions something concrete that is said in it. Never share one sentence between clips, and never write empty phrases such as "nothing substantial".
- "repeat" and "better_take" mean that the same thing really is said; name the kept clip in same_as. The same topic is not a repeat.
- None of the clips that were left out is in the film, so never give one of them as the reason for leaving out another.
- If a clip has information, a joke or an event that the kept narration does not have, it is worth another look: set look to true and say in reason what only this clip has. When unsure, set it to true as well.
- {target}
- Always write clips as names such as A-0003.

kind is one of:
repeat (same as a kept clip), better_take (there is a better take of the same words), offtopic, pacing (can be missed and slows things down), quality (the words mention a problem with filming or sound), silent (hardly anything is said), other

Output JSON only, one item per clip, leaving none out:
{{"clips":[{{"clip":"A-0003","says":"what it is about, at most 12 words","kind":"repeat","same_as":["A-0007"],"reason":"one or two sentences","look":false}}]}}"""

_TARGET = {
    "zh": ("成片目标时长是 {min}–{max} 分钟。", "成片时长不限，所以不要拿控制时长当理由。"),
    "en": ("The film should run {min}–{max} minutes.", "The film may be of any length, so keeping it short is not a reason."),
}
_HEADERS = {"zh": ("留用的口播：", "没用上的素材（请逐条写）："), "en": ("Narration that was kept:", "Clips that were left out (write about each):")}


def reasons_prompt(kept: Sequence[Spoken], unused: Sequence[Spoken], target: tuple[float, float] | None,
                   lang: str) -> list[dict[str, Any]]:
    lang = "en" if lang == "en" else "zh"
    limited, free = _TARGET[lang]
    system = (_SYSTEM_EN if lang == "en" else _SYSTEM_ZH).format(
        target=limited.format(min=round(target[0] / 60, 1), max=round(target[1] / 60, 1)) if target else free)
    header, todo = _HEADERS[lang]
    # What was kept comes first: it is the same in every call for the day, so the server can reuse it.
    rows = [header, *map(_row, kept), "", todo, *map(_row, unused)]
    return [{"role": "system", "content": system}, {"role": "user", "content": "\n".join(rows)}]


def _row(clip: Spoken) -> str:
    return f"[{clip.name}] {clip.time} {clip.duration_s:.0f}s: {clip.text}"


def read_reasons(data: Mapping[str, Any] | None, unused: Sequence[Spoken], names: Mapping[str, int]) -> list[UnusedReason]:
    """The usable answers about *unused*. *names* maps every clip name of the day to its id."""
    items = data.get("clips") if data else None
    wanted = {c.name: c.clip_id for c in unused}
    out: dict[int, UnusedReason] = {}
    for item in items if isinstance(items, list) else []:
        if not isinstance(item, dict):
            continue
        clip_id = wanted.get(str(item.get("clip") or "").strip("[] "))
        reason = _with_ids(str(item.get("reason") or "").strip(), names)
        if clip_id is None or not reason or clip_id in out:
            continue
        kind, same = str(item.get("kind") or ""), item.get("same_as")
        same = [str(s).strip("[] ") for s in same] if isinstance(same, list) else []
        out[clip_id] = UnusedReason(
            clip_id=clip_id, says=_with_ids(str(item.get("says") or "").strip(), names),
            kind=kind if kind in KINDS else "other", reason=reason,
            same_as=[names[s] for s in dict.fromkeys(same) if s in names and names[s] != clip_id],
            look=item.get("look") is True,
        )
    return list(out.values())


def _with_ids(text: str, names: Mapping[str, int]) -> str:
    """Names can change, so what is stored refers to clips by id."""
    return re.sub(r"A-\d+", lambda m: f"#{names[m.group()]}" if m.group() in names else m.group(), text)
