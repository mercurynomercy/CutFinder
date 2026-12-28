"""LLMEffectPicker — which moments deserve an effect, judged by the text and vision models.

The words come first (a few lines per call), then the vision model looks at one
frame of every pick and may swap or drop the effect. Where an effect may legally
go is not the model's business: see :mod:`cutfinder.effects.placement`.
"""

from __future__ import annotations

import json
import logging
import math
from collections.abc import Callable
from pathlib import Path
from typing import Any

from ..cutplan.habits import habits_note
from ..domain.models import EffectDef
from ..effects.catalog import TEMPLATES, clean_text
from ..effects.placement import MAX_PER_MINUTE
from ..ports.cutplan import LLMAgentClient
from ..ports.effects import Line, Moment, NewEffect
from ._jsonparse import parse_json_object
from .openai_cover import _data_uri

logger = logging.getLogger(__name__)

_FRAMES_PER_CALL = 4

_PICK_ZH = """你是综艺节目的后期导演，给 vlog 初剪加搞笑特效。下面是按时间顺序的台词（B-roll 写的是画面内容）。
挑出真正有笑点、情绪或反差的瞬间，最多 {count} 个，尽量分散；平淡的叙述不要硬加。

特效库（优先用这里已有的）：
{effects}

每个瞬间给出：
- line：行号
- quote：触发特效的那几个字，照抄该行原文
- effect：特效 id
- text：花字，不超过 8 个字，用说话人的语言，写情绪或吐槽，不编造事实，不用表情符号
- score：1–10，好笑程度

同一个特效不要连续用。只有库里确实没有合适的，才在 new_effects 里新建（最多 1 个），它必须基于一个 template 改外观：
key（自定的短名字，在 moments 的 effect 里引用）、template（只能是：{templates}）、name、use_when（适用场景列表）、
params（可选：mark 贴纸上的 1–2 个字，仅 question-head / exclaim-head；color "#RRGGBB"；zoom 1.1–2.0；text 滚动文字，仅 caption-haha）。

只输出 JSON：
{{"moments":[{{"line":3,"quote":"太硬了","effect":"punch-in","text":"太硬了！","score":8}}],"new_effects":[]}}

台词：
{lines}"""

_PICK_EN = """You are the post-production director of a variety show, adding comic effects to a vlog rough cut.
Below are the lines in time order (for B-roll, what the picture shows).
Pick the moments with a real joke, emotion or contrast: at most {count}, spread out. Leave plain narration alone.

Effect library (prefer what is already here):
{effects}

For each moment give:
- line: the line number
- quote: the few words that trigger the effect, copied from that line
- effect: the effect id
- text: a caption of at most 4 words, in the speaker's language; a feeling or a quip, no invented facts, no emoji
- score: 1-10, how funny it is

Do not use the same effect twice in a row. Only when nothing in the library fits, add one entry to new_effects.
It must be a new look of a template:
key (a short name of your own, referenced by "effect" in moments), template (one of: {templates}), name, use_when (a list),
params (optional: mark, 1-2 characters on the sticker, question-head / exclaim-head only; color "#RRGGBB"; zoom 1.1-2.0;
text, the scrolling words, caption-haha only).

Output JSON only:
{{"moments":[{{"line":3,"quote":"way too hard","effect":"punch-in","text":"Too hard!","score":8}}],"new_effects":[]}}

Lines:
{lines}"""

_REVIEW_ZH = """下面 {count} 张画面，各配了一句台词和打算加的综艺特效。看人物的表情、动作和画面，判断特效合不合适。
合适就保留原特效；换一个明显更好就换成别的 id；画面严肃、悲伤、涉及伤病，或加了会很怪，就填 "none"。
画在头上、脸上的特效（大头、冒火、水壶、乌云、鼻涕泡等）需要看得清的正脸。
可用特效：
{effects}
只输出 JSON：{{"items":[{{"i":1,"effect":"punch-in"}}]}}"""

_REVIEW_EN = """Each of the {count} pictures below comes with a line and the comic effect planned for it.
Judge from the expressions, the action and the scene whether the effect suits it.
Keep the effect if it does; name another id if that is clearly better; answer "none" when the scene is serious, sad or
about an injury, or the effect would look odd. Effects on the head need a clearly visible face.
Effects:
{effects}
Output JSON only: {{"items":[{{"i":1,"effect":"punch-in"}}]}}"""


def _listing(effects: list[EffectDef]) -> str:
    return "\n".join(
        f"- {e.id}: {e.name}; {'、'.join(e.use_when)}" + (f"; {'、'.join(e.keywords)}" if e.keywords else "")
        for e in effects
    )


def _rows(data: dict[str, Any] | None, key: str) -> list[dict[str, Any]]:
    rows = data.get(key) if data else None
    return [r for r in rows if isinstance(r, dict)] if isinstance(rows, list) else []


def _int(value: Any) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return 0


class LLMEffectPicker:
    """:class:`EffectPicker` on top of the director's chat client."""

    def __init__(self, text: LLMAgentClient, vision: LLMAgentClient, language: str = "zh",
                 habits: Callable[[], list[str]] = list) -> None:
        self._text = text
        self._vision = vision
        self._en = language == "en"
        self._habits = habits

    def pick(self, lines: list[Line], effects: list[EffectDef]) -> tuple[list[Moment], list[NewEffect]]:
        minutes = sum(line.end_s - line.start_s for line in lines) / 60
        prompt = (_PICK_EN if self._en else _PICK_ZH).format(
            count=max(1, math.ceil(minutes * MAX_PER_MINUTE)), effects=_listing(effects),
            # A template the user switched off is no base for a new effect either.
            templates=", ".join(t for t in TEMPLATES if any(e.id == t for e in effects)),
            lines="\n".join(
                f"{n}. {'' if line.spoken else '[B-roll] '}{' '.join(line.text.split())}"
                for n, line in enumerate(lines, start=1)
            ),
        ) + habits_note(self._habits(), "en" if self._en else "zh")
        data = parse_json_object(self._text.complete([{"role": "user", "content": prompt}]))
        if data is None:
            raise RuntimeError("the model's effect picks were not usable JSON")
        new = [
            NewEffect(
                key=str(r.get("key") or ""), template=str(r.get("template") or ""), name=str(r.get("name") or ""),
                use_when=[str(u) for u in r["use_when"]] if isinstance(r.get("use_when"), list) else [],
                params=r["params"] if isinstance(r.get("params"), dict) else {},
            )
            for r in _rows(data, "new_effects")[:1]
        ]
        moments = [
            Moment(line=n - 1, effect=str(r.get("effect") or ""), quote=str(r.get("quote") or ""),
                   text=clean_text(r.get("text")), score=float(_int(r.get("score"))))
            for r in _rows(data, "moments") if 1 <= (n := _int(r.get("line"))) <= len(lines)
        ]
        return moments, new

    def review(self, items: list[tuple[Path, str, str]], effects: list[EffectDef]) -> list[str | None]:
        known = {e.id for e in effects}
        out: list[str | None] = [effect for _, _, effect in items]
        for start in range(0, len(items), _FRAMES_PER_CALL):
            batch = items[start:start + _FRAMES_PER_CALL]
            content: list[dict[str, Any]] = [{"type": "text", "text": (_REVIEW_EN if self._en else _REVIEW_ZH).format(
                count=len(batch), effects=_listing(effects))}]
            for n, (frame, line, effect) in enumerate(batch, start=1):
                note = json.dumps({"i": n, "line": line, "effect": effect}, ensure_ascii=False)
                content.append({"type": "text", "text": note})
                content.append({"type": "image_url", "image_url": {"url": _data_uri(frame)}})
            try:
                data = parse_json_object(self._vision.complete([{"role": "user", "content": content}]))
            except RuntimeError as exc:  # the words alone were good enough to pick it
                logger.warning("Effect review failed, keeping the picks: %s", exc)
                continue
            for row in _rows(data, "items"):
                n, effect = _int(row.get("i")), str(row.get("effect") or "")
                if 1 <= n <= len(batch) and (effect in known or effect == "none"):
                    out[start + n - 1] = None if effect == "none" else effect
        return out
