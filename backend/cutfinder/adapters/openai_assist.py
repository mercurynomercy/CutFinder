"""LLMAssistModel — reads instructions and picks effects for one part of a timeline."""

from __future__ import annotations

import re
from collections.abc import Callable
from pathlib import Path
from typing import Any

from ..cutplan.assist_parse import parse_range
from ..cutplan.habits import habits_note
from ..domain.models import EffectDef, SoundDef
from ..effects.catalog import LOOKS, clean_text
from ..ports.assist import CutRequest, Instruction, Look, PictureMatch, SoundIdea, SoundRequest, Suggestion
from ..ports.cutplan import LLMAgentClient
from ._jsonparse import parse_json_object
from .openai_cover import _data_uri
from .openai_effects import _int, _listing, _rows

_USER_TEXT = 20                      # the user's own words may be longer than what a model writes
_HEX = re.compile(r"#[0-9a-fA-F]{6}")

_UNDERSTAND_ZH = """用户在修改一个 Final Cut Pro 项目的综艺特效或剪辑。把这句话变成一个 JSON 对象，说到好几处也只写一个。
- op："add" 加特效；"replace" 把已有的特效整个换成另一种；"remove" 把特效整个去掉；
  "adjust" 特效还是这一个，只改它的一部分：去掉或只留【】里的某个部分（“去掉大眼”指部分，“去掉大眼特效”才是 "remove"）、去掉或改花字、放到人后面，
  改颜色、大小、位置、出现的早晚、时长、跟着谁、声音等；
  "sound" 说的是音效库里的音效：加、插、换、去掉、调大小声或早晚某个音效（“加个鸭子叫”“加个搞笑音效”“音效换成……”“音效小声一点”）；
  特效自带的声音不算，那是 "adjust"；
  "cut" 剪时间线本身：按时间或第几段来删掉、剪短、切开、挪动画面（没提到特效的删、剪都算这个）；
  其他要求一律填 ""：按内容找地方剪（口误、停顿、废话、某句话、某个话题）、插入或替换素材、字幕、调色、音量、提问等
- start、end：说到的时间，单位秒；没说就填 null
- existing：指的是下面哪几个已有特效（编号列表）；没有特指就填 []
- effect：点名要用的新特效的 id；只说加花字、加一行字，没提“特效”，就是 "caption-pop"；“加个特效，花字写……”不算点名；没点名就填 ""。
  注明“……的单件”的只是那个特效里的一样东西，只要这一样时才选它，说整个特效就选整个
- also：同一处还一起要的其他新特效的 id；“加星星和乌云”就是 effect 写第一个，这里写其余的；只要一个就填 []
- text：指定的花字；没指定就填 ""
- colour：说到花字或特效的颜色时，写成 "#RRGGBB"（粉色 "#FF8AC4"、红色 "#FF3E3E"、白色 "#FFFFFF"、黄色 "#FFE228"、蓝色 "#46BEFF"…）；没说就填 ""
- leave_out：adjust 时要去掉的部分，照抄已有特效后面【】里的名字；说“只要 X”就写其他的部分，但没提到花字就不要写花字；没有就填 []
- behind：adjust 时要不要放到人物后面、背后，true 或 false
- other：adjust 时上面几项装不下的要求，每项几个字，比如 ["大一点"]、["往左挪"]、["晚半秒"]；没有就填 []
- count：要加几个，默认 1

时间线上已有的特效：
{placed}

特效库：
{effects}

音效库里的名字（说到它们就是 "sound"，除非和特效库重名又没提“音效”）：
{sounds}

只输出 JSON：{{"op":"add","start":90,"end":106,"existing":[],"effect":"","also":[],"text":"","colour":"","leave_out":[],"behind":false,"other":[],"count":1}}

用户说：{text}"""

_UNDERSTAND_EN = """The user is changing the comic effects or the cut of a Final Cut Pro project. Turn the message into one
JSON object, a single one even when it names several places.
- op: "add" an effect; "replace" an effect that is there with a different one; "remove" whole effects;
  "adjust" when it stays the same effect and only something about it changes: leaving out or keeping only one part
  named in 【】 ("remove the eyes" is a part, "remove the eyes effect" is "remove"),
  dropping or rewording its caption, putting it behind the person, its colour, size, position, timing, length, whom it
  follows, its sound;
  "sound" when it is about a sound from the sound library: adding, swapping or removing one, or making it louder,
  quieter, earlier or later ("add a duck quack", "add a funny sound", "swap the sound for …"); the sounds an effect
  brings along are not meant, those are "adjust";
  "cut" for the timeline itself: deleting, shortening, splitting or moving footage by time or by clip number (deleting
  that does not mention an effect is this);
  anything else is "": finding what to cut by content (slips, pauses, a sentence, a topic), inserting or swapping
  footage, captions, colour, volume, questions
- start, end: the times mentioned, in seconds; null when there are none
- existing: the numbers of the effects below that are meant; [] when none in particular
- effect: the id of the new effect asked for by name; just a caption or some words, without asking for an effect, is "caption-pop"; "an effect with the caption …" names none; else "".
  One marked “……的单件” is a single part of that effect: only for when just that part is asked for
- also: ids of the other new effects wanted at the same place; for "add stars and rain" effect is the first and the rest
  goes here; [] when it is only one
- text: the caption asked for, else ""
- colour: when a colour is asked for, as "#RRGGBB" (pink "#FF8AC4", red "#FF3E3E", white "#FFFFFF", yellow "#FFE228", blue "#46BEFF"…); else ""
- leave_out: for adjust, the parts that should go, copied from the names in 【】 after the effect; "only X" means all the
  other parts, but never the caption unless the user mentions it; else []
- behind: for adjust, whether it should go behind the person, true or false
- other: for adjust, what the fields above cannot say, a few words each, such as ["bigger"], ["more to the left"], ["later"]; else []
- count: how many to add, 1 by default

Effects now on the timeline:
{placed}

Effect library:
{effects}

Names in the sound library (mentioning one means "sound", unless an effect has the same name and no sound is mentioned):
{sounds}

Output JSON only: {{"op":"add","start":90,"end":106,"existing":[],"effect":"","also":[],"text":"","colour":"","leave_out":[],"behind":false,"other":[],"count":1}}

The user says: {text}"""

_CUTS_ZH = """用户要剪一条 Final Cut Pro 时间线。把要求变成 JSON 剪辑清单，一件事一项，不要自己加别的。
时间照用户说的写成 "分:秒"，比如 "1:30"、"0:07.5"，不要换算。op 有四种：
- "delete" 删掉一段：写 start 和 end；删整个片段就只写 clip（下面的编号）
- "trim" 把一个片段剪短或放长：写 clip、edge（"start" 开头，"end" 结尾，没说就是 "end"）、seconds（剪掉几秒；放长 1 秒写 -1）；
  用户说的是剪完剩几秒，就不写 seconds，写 keep
- "split" 只切一刀，什么也不删：写 start
- "move" 挪动一段：写 clip，或者 start 和 end；to 写挪到的时间，或 "start"（最前面）、"end"（最后面）、
  "before 3"（第 3 段前面）、"after 3"（第 3 段后面）
gap：用户明确要删掉后留空、后面不往前移才写 true。没说清楚剪哪里就输出空的 items。

时间线上的片段：
{clips}
{before}
只输出 JSON：{{"items":[{{"op":"delete","start":"1:30","end":"1:35","gap":false}},{{"op":"trim","clip":2,"edge":"end","seconds":1.5}},{{"op":"move","clip":4,"to":"before 2"}}]}}

用户说：{text}"""

_CUTS_EN = """The user wants to cut a Final Cut Pro timeline. Turn the request into a JSON list of cuts, one item for each thing
asked and nothing else. Write times the way the user said them, as "min:sec" such as "1:30" or "0:07.5"; don't convert them.
There are four ops:
- "delete" a stretch: give start and end; for a whole clip give only clip (its number below)
- "trim" makes one clip shorter or longer: give clip, edge ("start" or "end", "end" when not said) and seconds (how much
  goes; -1 to make it 1 second longer); when the user says how long it should be afterwards, give keep instead of seconds
- "split" only cuts, nothing goes: give start
- "move" a stretch: give clip, or start and end; to is the time it goes to, or "start" (the very beginning), "end"
  (the very end), "before 3" or "after 3" (before or after clip 3)
gap: true only when the user clearly wants an empty space left behind. When it is not clear where to cut, items is empty.

Clips on the timeline:
{clips}
{before}
Output JSON only: {{"items":[{{"op":"delete","start":"1:30","end":"1:35","gap":false}},{{"op":"trim","clip":2,"edge":"end","seconds":1.5}},{{"op":"move","clip":4,"to":"before 2"}}]}}

The user says: {text}"""

_SOUNDS_ZH = """用户要在一条 Final Cut Pro 时间线上改音效。把要求变成 JSON 清单，一件事一项，不要自己加别的。
时间照用户说的写成 "分:秒"，比如 "1:32"、"0:07.5"，不要换算；没说就填 null。op 有四种：
- "add" 加一个音效　- "replace" 把已有的换成另一个　- "remove" 去掉　- "adjust" 只调大小声或早晚
每项写：
- sound：点名要用的音效在音效库里的编号，名字、别名、意思对得上就算；没点名（“加个搞笑音效”“合适的音效”）填 null
- start、end：说到的时间；只说了一个时间就只写 start
- words：要对准某句话时，照抄那几个字（“说‘好吃’的时候”→ "好吃"），否则填 ""
- existing：replace、remove、adjust 指的是时间线上哪几个音效（编号列表）；没有特指、列表里也看不出来就填 []
- volume：大声写正数，小声写负数，单位分贝；“一点”是 4，“很多”是 10；没说填 0
- shift：晚几秒写正数，早几秒写负数；“一点”是 0.2；没说填 0

时间线上已有的（字卡和反应画面也算音效）：
{placed}

音效库：
{library}

只输出 JSON：{{"items":[{{"op":"add","sound":3,"start":"1:32","end":null,"words":"","existing":[],"volume":0,"shift":0}}]}}

用户说：{text}"""

_SOUNDS_EN = """The user wants to change the sound effects on a Final Cut Pro timeline. Turn the request into a JSON list, one item
for each thing asked and nothing else. Write times the way the user said them, as "min:sec" such as "1:32" or "0:07.5";
don't convert them; null when there is none. There are four ops: "add" a sound, "replace" one that is there with another,
"remove" one, "adjust" only its loudness or when it starts. Each item has:
- sound: the number in the sound library of the sound asked for, by its name, another name or the same meaning; null when
  none is named ("a funny sound", "something that fits")
- start, end: the times mentioned; only start when there is one time
- words: to hit something that is said, those words as the user wrote them ("when she says 'tasty'" → "tasty"); else ""
- existing: for replace, remove and adjust, the numbers of the sounds on the timeline that are meant; [] when it is not clear
- volume: in dB, more than 0 for louder, less than 0 for quieter; "a bit" is 4, "a lot" is 10; else 0
- shift: seconds, more than 0 for later, less than 0 for earlier; "a bit" is 0.2; else 0

Now on the timeline (cards and reactions count as sounds):
{placed}

Sound library:
{library}

Output JSON only: {{"items":[{{"op":"add","sound":3,"start":"1:32","end":null,"words":"","existing":[],"volume":0,"shift":0}}]}}

The user says: {text}"""

_PICK_ZH = """给 vlog 的这一小段配一个音效。下面是这一段的台词或画面内容，选出音效库里最合适的一个，和它对准的地方。
{text}看情绪和内容，不要只看字面；没有特别合适的也要选相对最合适的。{habits}
- sound：音效的编号
- line：第几条台词
- quote：音效对准的那几个字，照抄台词；画面内容就填 ""

台词：
{lines}

音效库：
{library}

只输出 JSON：{{"sound":3,"line":1,"quote":"太硬了"}}"""

_PICK_EN = """Choose one sound effect for this short part of a vlog. Below is what is said or shown in it. Take the sound of the
library that suits it best, and the place it belongs to.
{text}Go by mood and content, not by single words; when nothing fits perfectly, take what comes closest.{habits}
- sound: the number of the sound
- line: the number of the line
- quote: the few words the sound goes with, copied from the line; "" for what a picture shows

Lines:
{lines}

Sound library:
{library}

Output JSON only: {{"sound":3,"line":1,"quote":"way too hard"}}"""

_BEFORE = {"zh": "\n已经列给用户、还没剪的清单（用户现在要改它，输出改好的完整清单）：\n{list}\n",
           "en": "\nThe list shown to the user, not carried out yet (they are changing it now; output the whole corrected list):\n{list}\n"}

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


def _time(value: Any) -> float | None:
    """``"1:30"``, ``"90"`` or ``90``."""
    if isinstance(value, str):
        said = parse_range(value)
        if said is not None:
            return said[0]
        try:
            value = float(value)
        except ValueError:
            return None
    return _seconds(value)


def _words(value: Any) -> list[str]:
    return [w for w in (clean_text(v, 20) for v in value) if w] if isinstance(value, list) else []


def _sound_rows(library: list[SoundDef]) -> str:
    def row(n: int, s: SoundDef) -> str:
        names = " / ".join([s.name, *s.aliases])
        return f"{n}. {names}" + (f"（{'、'.join(s.scenes)}）" if s.scenes else "")

    return "\n".join(row(n, s) for n, s in enumerate(library, start=1)) or "-"


def _amount(value: Any) -> float | None:
    try:
        return None if value is None or isinstance(value, bool) else float(value)
    except (TypeError, ValueError):
        return None


class LLMAssistModel:
    """:class:`AssistModel` on top of the director's chat client."""

    def __init__(self, text: LLMAgentClient, vision: LLMAgentClient, language: str = "zh",
                 habits: Callable[[], list[str]] = list) -> None:
        self._text = text
        self._vision = vision
        self._en = language == "en"
        self._habits = habits

    def understand(self, text: str, placed: list[str], effects: list[EffectDef], sounds: list[str]) -> Instruction:
        prompt = (_UNDERSTAND_EN if self._en else _UNDERSTAND_ZH).format(
            placed="\n".join(f"{n}. {p}" for n, p in enumerate(placed, start=1)) or "-",
            effects=_listing(effects), sounds="、".join(sounds) or "-", text=text)
        data = parse_json_object(self._text.complete([{"role": "user", "content": prompt}]))
        if data is None:
            raise RuntimeError("the model's reading of the instruction was not usable JSON")
        known = {e.id for e in effects}
        existing = data.get("existing")
        op, also = str(data.get("op") or ""), data.get("also")
        named = [e for e in dict.fromkeys([str(data.get("effect") or ""), *(map(str, also) if isinstance(also, list) else [])])
                 if e in known]
        return Instruction(
            op=op if op in ("add", "replace", "remove", "adjust", "sound", "cut") else "",
            start_s=_seconds(data.get("start")), end_s=_seconds(data.get("end")),
            existing=[n - 1 for n in map(_int, existing) if 1 <= n <= len(placed)] if isinstance(existing, list) else [],
            effect=named[0] if named else "", also=named[1:],
            text=clean_text(data.get("text"), _USER_TEXT), count=min(max(1, _int(data.get("count"))), 5),
            colour=str(data.get("colour") or "").upper() if _HEX.fullmatch(str(data.get("colour") or "")) else "",
            leave_out=_words(data.get("leave_out")), behind=data.get("behind") is True, other=_words(data.get("other")),
        )

    def cuts(self, text: str, clips: list[str], before: list[str]) -> list[CutRequest]:
        lang = "en" if self._en else "zh"
        prompt = (_CUTS_EN if self._en else _CUTS_ZH).format(
            clips="\n".join(clips), before=_BEFORE[lang].format(list="\n".join(before)) if before else "", text=text)
        data = parse_json_object(self._text.complete([{"role": "user", "content": prompt}]))
        if data is None:
            raise RuntimeError("the model's reading of the cuts was not usable JSON")

        def number(value: Any) -> int | None:
            return _int(value) - 1 if _int(value) > 0 else None

        out = []
        for row in _rows(data, "items"):
            op, to = str(row.get("op") or ""), str(row.get("to") or "").strip().lower()
            if op not in ("delete", "trim", "split", "move"):
                continue
            beside = re.fullmatch(r"(before|after)\s*#?(\d+)", to)
            out.append(CutRequest(
                op, _time(row.get("start")), _time(row.get("end")), number(row.get("clip")),
                "start" if row.get("edge") == "start" else "end", _amount(row.get("seconds")), _amount(row.get("keep")),
                None if beside or to in ("start", "end") else _time(row.get("to")),
                beside[1] if beside else to if to in ("start", "end") else "", number(beside[2]) if beside else None,
                row.get("gap") is True))
        return out

    def sounds(self, text: str, placed: list[str], library: list[SoundDef]) -> list[SoundRequest]:
        prompt = (_SOUNDS_EN if self._en else _SOUNDS_ZH).format(
            placed="\n".join(f"{n}. {p}" for n, p in enumerate(placed, start=1)) or "-", library=_sound_rows(library), text=text)
        data = parse_json_object(self._text.complete([{"role": "user", "content": prompt}]))
        if data is None:
            raise RuntimeError("the model's reading of the sounds was not usable JSON")
        out = []
        for row in _rows(data, "items"):
            op, number, existing = str(row.get("op") or ""), _int(row.get("sound")), row.get("existing")
            if op in ("add", "replace", "remove", "adjust"):
                out.append(SoundRequest(
                    op, library[number - 1].id if 1 <= number <= len(library) else "",
                    _time(row.get("start")), _time(row.get("end")), str(row.get("words") or "").strip(),
                    [n - 1 for n in map(_int, existing) if 1 <= n <= len(placed)] if isinstance(existing, list) else [],
                    min(max(_amount(row.get("volume")) or 0.0, -30), 12), min(max(_amount(row.get("shift")) or 0.0, -30), 30)))
        return out

    def pick_sound(self, text: str, lines: list[str], library: list[SoundDef]) -> SoundIdea | None:
        lang = "en" if self._en else "zh"
        wish = ("The user asked: " if self._en else "用户的要求：") + text + "\n" if text else ""
        prompt = (_PICK_EN if self._en else _PICK_ZH).format(
            text=wish, habits=habits_note(self._habits(), lang), library=_sound_rows(library),
            lines="\n".join(f"{n}. {line}" for n, line in enumerate(lines, start=1)) or "-")
        data = parse_json_object(self._text.complete([{"role": "user", "content": prompt}])) or {}
        number, line = _int(data.get("sound")), _int(data.get("line"))
        if not 1 <= number <= len(library):
            return None
        return SoundIdea(library[number - 1].id, line - 1 if 1 <= line <= len(lines) else 0, str(data.get("quote") or ""))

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
