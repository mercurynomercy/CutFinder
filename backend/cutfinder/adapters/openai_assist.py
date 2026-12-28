"""LLMAssistModel — reads instructions and picks effects for one part of a timeline."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any

from ..cutplan.habits import habits_note
from ..domain.models import EffectDef
from ..effects.catalog import LOOKS, clean_text
from ..ports.assist import Instruction, Look, PictureMatch, Suggestion
from ..ports.cutplan import LLMAgentClient
from ._jsonparse import parse_json_object
from .openai_cover import _data_uri
from .openai_effects import _int, _listing, _rows

_UNDERSTAND_ZH = """用户在修改一个 Final Cut Pro 项目里的综艺特效。把这句话变成 JSON。
- op："add" 加特效；"replace" 把已有的特效换成别的；"remove" 去掉特效；其他要求（剪辑、字幕、调色、提问等）一律填 ""
- start、end：说到的时间，单位秒；没说就填 null
- existing：指的是下面哪几个已有特效（编号列表）；没有特指就填 []
- effect：点名要用的新特效的 id；没点名就填 ""
- text：指定的花字；没指定就填 ""
- count：要加几个，默认 1

时间线上已有的特效：
{placed}

特效库：
{effects}

只输出 JSON：{{"op":"add","start":90,"end":106,"existing":[],"effect":"","text":"","count":1}}

用户说：{text}"""

_UNDERSTAND_EN = """The user is changing the comic effects in a Final Cut Pro project. Turn the message into JSON.
- op: "add" an effect; "replace" effects that are there with others; "remove" effects; anything else (cuts, captions,
  colour, questions) is ""
- start, end: the times mentioned, in seconds; null when there are none
- existing: the numbers of the effects below that are meant; [] when none in particular
- effect: the id of the new effect asked for by name, else ""
- text: the caption asked for, else ""
- count: how many to add, 1 by default

Effects now on the timeline:
{placed}

Effect library:
{effects}

Output JSON only: {{"op":"add","start":90,"end":106,"existing":[],"effect":"","text":"","count":1}}

The user says: {text}"""

_SUGGEST_ZH = """你是综艺节目的后期导演。用户要在 vlog 的这一段里加一个特效。下面是这一段里的台词（或画面内容），有的附了画面。
选出最适合加特效的瞬间和特效，按好坏给出 3–4 个不同的方案，最好的放第一个。必须至少给一个，平淡也要选相对最合适的。
每个方案给出：
- i：第几条
- quote：触发特效的那几个字，照抄台词原文；画面内容就填 ""
- effect：特效 id
- text：花字，不超过 8 个字，用说话人的语言，写情绪或吐槽，不编造事实，不用表情符号
画在头上、脸上的特效需要看得清的正脸。{caption}

可用特效：
{effects}

只输出 JSON：{{"items":[{{"i":1,"quote":"太硬了","effect":"punch-in","text":"太硬了！"}}]}}"""

_SUGGEST_EN = """You are the post-production director of a variety show. The user wants one effect in this part of a vlog.
Below are the lines of this part (or what the picture shows), some with their picture.
Give 3-4 different proposals of a moment and an effect, the best one first. There must be at least one, even if the
part is plain: then take what suits it best. For each proposal:
- i: the number of the line
- quote: the few words that trigger the effect, copied from the line; "" for what a picture shows
- effect: the effect id
- text: a caption of at most 4 words, in the speaker's language; a feeling or a quip, no invented facts, no emoji
Effects on the head need a clearly visible face.{caption}

Effects:
{effects}

Output JSON only: {{"items":[{{"i":1,"quote":"way too hard","effect":"punch-in","text":"Too hard!"}}]}}"""

_MATCH_ZH = """用户发来图片，里面有想要的综艺特效。对照特效库，找出长得最像的一个。
只看后期加上去的东西（贴图、花字、描边、背景图案、画面处理），不看拍的是谁、在哪里。
主要的图案或手法一样才算接近；只是情绪相近、或都有花字，不算。没有接近的，effect 填 ""，不要勉强选。
- seen：图里的特效是什么样子，一句话，不超过 30 个字；看不出有后期特效就写“没有看到特效”
- effect：最接近的特效 id，或 ""
- difference：那个特效和图里主要哪里不一样，不超过 20 个字；没有就填 ""

特效库：
{effects}

只输出 JSON：{{"seen":"头两边冒出大问号","effect":"question-head","difference":"图里的问号是红色"}}"""

_MATCH_EN = """The user sent pictures showing a variety-show effect they want. Find the one in the library that looks most like it.
Look only at what was added afterwards (stickers, lettering, outlines, patterns, treatment), not at who or where it is.
It is close only when the main drawing or technique is the same; a similar mood, or lettering on both, is not enough.
When nothing is close, effect is ""; don't force a choice.
- seen: what the effect in the picture looks like, one phrase of at most 20 words; "no effect visible" when there is none
- effect: the id of the closest effect, or ""
- difference: the main difference between that effect and the picture, at most 12 words, or ""

Effect library:
{effects}

Output JSON only: {{"seen":"big question marks beside the head","effect":"question-head","difference":"red in the picture"}}"""

_PICTURE_WIDTH = 1600                # as stored: small lettering in a screenshot stays readable

_CAPTION = {"zh": "\n用户指定了花字，text 一律写：{text}", "en": "\nThe user chose the caption; text is always: {text}"}


def _seconds(value: Any) -> float | None:
    return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) and value >= 0 else None


class LLMAssistModel:
    """:class:`AssistModel` on top of the director's chat client."""

    def __init__(self, text: LLMAgentClient, vision: LLMAgentClient, language: str = "zh",
                 habits: Callable[[], list[str]] = list) -> None:
        self._text = text
        self._vision = vision
        self._en = language == "en"
        self._habits = habits

    def understand(self, text: str, placed: list[str], effects: list[EffectDef]) -> Instruction:
        prompt = (_UNDERSTAND_EN if self._en else _UNDERSTAND_ZH).format(
            placed="\n".join(f"{n}. {p}" for n, p in enumerate(placed, start=1)) or "-",
            effects=_listing(effects), text=text)
        data = parse_json_object(self._text.complete([{"role": "user", "content": prompt}]))
        if data is None:
            raise RuntimeError("the model's reading of the instruction was not usable JSON")
        known = {e.id for e in effects}
        existing = data.get("existing")
        op, effect = str(data.get("op") or ""), str(data.get("effect") or "")
        return Instruction(
            op=op if op in ("add", "replace", "remove") else "",
            start_s=_seconds(data.get("start")), end_s=_seconds(data.get("end")),
            existing=[n - 1 for n in map(_int, existing) if 1 <= n <= len(placed)] if isinstance(existing, list) else [],
            effect=effect if effect in known else "",
            text=clean_text(data.get("text")), count=min(max(1, _int(data.get("count"))), 5),
        )

    def match(self, pictures: list[Path], effects: list[EffectDef]) -> PictureMatch:
        listing = "\n".join(f"- {e.id}: {LOOKS.get(e.template, e.name)}" for e in effects)
        content: list[dict[str, Any]] = [
            {"type": "text", "text": (_MATCH_EN if self._en else _MATCH_ZH).format(effects=listing)},
            *({"type": "image_url", "image_url": {"url": _data_uri(p, _PICTURE_WIDTH)}} for p in pictures)]
        data = parse_json_object(self._vision.complete([{"role": "user", "content": content}]))
        if data is None:
            raise RuntimeError("the model's reading of the picture was not usable JSON")
        effect = str(data.get("effect") or "")
        return PictureMatch(
            seen=clean_text(data.get("seen"), 120), effect=effect if effect in {e.id for e in effects} else "",
            difference=clean_text(data.get("difference"), 80))

    def suggest(self, looks: list[Look], effects: list[EffectDef], caption: str) -> list[Suggestion]:
        lang = "en" if self._en else "zh"
        content: list[dict[str, Any]] = [{"type": "text", "text": (_SUGGEST_EN if self._en else _SUGGEST_ZH).format(
            effects=_listing(effects), caption=(_CAPTION[lang].format(text=caption) if caption else "") + habits_note(self._habits(), lang))}]
        for n, look in enumerate(looks, start=1):
            content.append({"type": "text", "text": f"{n}. {'' if look.spoken else '[B-roll] '}{look.text or '-'}"})
            if look.frame is not None:
                content.append({"type": "image_url", "image_url": {"url": _data_uri(look.frame)}})
        data = parse_json_object(self._vision.complete([{"role": "user", "content": content}]))
        known = {e.id for e in effects}
        return [
            Suggestion(look=n - 1, effect=effect, quote=str(row.get("quote") or ""),
                       text=caption or clean_text(row.get("text")))
            for row in _rows(data, "items")
            if 1 <= (n := _int(row.get("i"))) <= len(looks) and (effect := str(row.get("effect") or "")) in known
        ]
