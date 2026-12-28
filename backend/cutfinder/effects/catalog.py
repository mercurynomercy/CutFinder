"""The built-in effect templates and the parameters a library effect may tune.

A template is a renderer plus its timing and sounds. Every library effect names
one, so a new effect is a new look of a template: its own sticker, colour, zoom
or wording. No I/O.
"""

from __future__ import annotations

import hashlib
import json
import re
import unicodedata
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

from ..domain.models import EffectDef, EffectSfx

MAX_TEXT = 12
# "。。。。。。": the head is one of the six dots, the others pop up one after another.
DOTS = 5
DOT_FIRST_S = .04
DOT_STEP_S = .16
BUBBLE_POP_S = 2.1
WORD_FIRST_S = .1
WORD_LAST_S = .32
GLOOM_BOLT_S = .95                       # it flickers a second time .2 s later
BOLTS_S = (.7, 1.25, 1.9, 2.45)          # lightning around the thinking head
STRIKE_S = .3                            # when the lightning hits the head
BURST_STEP_S = .17                       # between two strings of sound words
_HEX = re.compile(r"#[0-9a-fA-F]{6}")


@dataclass(frozen=True)
class Template:
    id: str
    name: str
    category: str
    use_when: tuple[str, ...]
    keywords: tuple[str, ...]
    dur_s: float
    anchor: str = "start"            # the quote's "start" or "end" triggers it
    needs: tuple[str, ...] = ()      # "face" | "person_mask" | "headroom" | "short_caption" | "scene" (other footage)
    captioned: bool = True           # draws the caption the model wrote
    copies_picture: bool = False     # the overlay carries footage, so its colours must match
    params: Mapping[str, Any] = field(default_factory=dict)
    sfx: tuple[EffectSfx, ...] = ()
    version: int = 1                 # goes up when the look changes, so old samples and renders are made again


def _sfx(*items: tuple[str, float, float]) -> tuple[EffectSfx, ...]:
    return tuple(EffectSfx(ref=ref, offset_s=at, gain_db=gain) for ref, at, gain in items)


TEMPLATES: dict[str, Template] = {t.id: t for t in (
    Template("bighead-track", "跟踪大头", "head", ("表情夸张", "震惊", "报价格/数字"), ("大头", "震惊", "多少钱"),
             2.0, needs=("face", "person_mask"), copies_picture=True, params={"color": "#FFFFFF"},
             sfx=_sfx(("Motions & Transitions/Cartoon Accent 01.caf", 0, -8), ("Impacts & Crashes/Impact Hit.caf", .5, -12))),
    Template("person-popout", "人物凸出", "person", ("得意", "大笑", "夸人"), ("描边", "复制", "分身"),
             2.0, needs=("person_mask",), copies_picture=True, params={"color": "#7A48EB"},
             sfx=_sfx(("Motions & Transitions/Swish 1.caf", 0, -6), ("Motions & Transitions/Swish 2.caf", .15, -8))),
    Template("question-head", "问号大头", "head", ("疑惑", "反问"), ("吗", "什么", "？"),
             1.8, "end", ("face",), params={"mark": "？", "color": "#46BEFF", "zoom": 1.55},
             sfx=_sfx(("People/Huh? Cartoon.caf", .05, -6))),
    Template("exclaim-head", "感叹号大头", "head", ("吐槽", "下结论", "惊讶"), ("不会", "绝对", "！"),
             1.7, needs=("face",), params={"mark": "！", "color": "#FF4646", "zoom": 1.75},
             sfx=_sfx(("Impacts & Crashes/Impact Hit.caf", 0, -10), ("People/No! Cartoon 1.caf", .3, -8))),
    Template("caption-bar", "名字条+台词条", "caption", ("金句", "人物自我标签"), ("我们是", "我就是"),
             2.6, params={"color": "#FF7A3C"},
             sfx=_sfx(("Motions & Transitions/Swish 2.caf", 0, -8), ("Motions & Transitions/Bell Small.caf", .4, -10))),
    Template("caption-haha", "满屏哈哈哈", "caption", ("集体大笑",), ("哈哈哈",),
             2.4, needs=("person_mask",), captioned=False, params={"text": "哈哈哈哈哈~", "color": "#FFFFFF"},
             sfx=_sfx(("People/Laugh Cartoon 1.caf", 0, -10))),
    Template("punch-in", "突然推镜+花字", "camera", ("吐槽重音", "强调"), ("太…了",),
             1.6, params={"zoom": 1.6, "color": "#FFE228"},
             sfx=_sfx(("Impacts & Crashes/Impact Knock.caf", 0, -6), ("Impacts & Crashes/Impact Hit.caf", .5, -6))),
    Template("screen-shake", "震屏", "camera", ("崩溃", "喊叫", "撞击"), ("太饿了", "啊"),
             1.6, params={"color": "#FF3E3E"},
             sfx=_sfx(("Impacts & Crashes/Impact Hit Reverb 01.caf", 0, -6))),
    Template("speed-lines", "漫画速度线", "overlay", ("下决心", "冲刺", "宣言"), ("我就要", "冲"),
             1.8, params={"color": "#FF3E3E", "zoom": 1.25},
             sfx=_sfx(("Motions & Transitions/Whoosh 01.caf", 0, -8), ("Impacts & Crashes/Impact Hit.caf", .2, -10))),
    Template("freeze-frame", "定格+花字", "time", ("金句收尾", "表情定格"), ("就是",),
             1.6, "end", ("face",), copies_picture=True, params={"color": "#FFE228"},
             sfx=_sfx(("Mech:Tech/Camera 1.caf", 0, -4))),
    Template("speechless-dots", "无语六个点", "head", ("无语", "尴尬", "冷场", "被噎住"), ("无语", "尴尬", "算了", "……"),
             2.2, "end", ("face",), captioned=False, params={"color": "#3A3632"},
             sfx=_sfx(*(("Mech:Tech/Click Off FX.caf", DOT_FIRST_S + i * DOT_STEP_S, -4) for i in range(DOTS)))),
    Template("fire-eyes", "眼睛和头顶冒火", "head", ("生气", "愤怒", "斗志"), ("气死", "生气", "火大", "拼了"),
             2.2, needs=("face",), params={"color": "#F2461D"},
             sfx=_sfx(("Weapons/Flame Thrower.caf", 0, -8))),
    Template("kettle-steam", "头顶水壶冒气", "head", ("气炸", "憋着火", "不耐烦"), ("气炸", "受不了", "忍不了", "等太久"),
             2.4, needs=("face", "headroom"), params={"color": "#F2A33A"},
             sfx=_sfx(("Motions & Transitions/Cartoon Accent 05.caf", 0, -8), ("Mech:Tech/Steam FX 01.caf", .4, -4))),
    Template("gloom-cloud", "头顶乌云", "head", ("郁闷", "发懵", "倒霉", "没精神"), ("郁闷", "好累", "懵", "倒霉"),
             2.6, needs=("face", "headroom"), params={"color": "#6A4E9C"},
             sfx=_sfx(("Ambience/Rain 1.caf", .3, -8), ("Ambience/Thunder and Lightning 1.caf", GLOOM_BOLT_S, -6)), version=2),
    Template("snot-bubble", "鼻涕泡", "head", ("呆住", "冷", "犯困"), ("好困", "好冷", "发呆", "睡"),
             2.4, needs=("face",), params={"color": "#9ADCF5"},
             sfx=_sfx(("People/Snore 1.caf", 0, -8), ("Misc./Balloon Pop.caf", BUBBLE_POP_S - .2, -4))),
    Template("swirl-sky", "漩涡天空", "person", ("崩溃", "震惊", "天旋地转"), ("崩溃", "天哪", "怎么会", "晕"),
             2.4, needs=("person_mask",), params={"color": "#F0703C"},
             sfx=_sfx(("People/Oh-No Cartoon 1.caf", .1, -6))),
    Template("giant-word", "超大字砸屏（花字限 1–4 个字）", "caption", ("强调情绪", "一个字的反应"), ("痛", "绝", "爽", "饿"),
             1.7, needs=("short_caption",), params={"color": "#FFFFFF"},
             sfx=_sfx(("Impacts & Crashes/Impact Knock.caf", WORD_FIRST_S, -4),
                      ("Impacts & Crashes/Impact Hit.caf", WORD_LAST_S, -6))),
    Template("thinking-cloud", "紫色思考云（花字用空格分成 2–3 个短词）", "head", ("苦想", "等灵感", "接收信号"),
             ("怎么说呢", "我在想", "想想", "灵感"), 3.0, needs=("face", "person_mask"),
             params={"text": "让我想想", "color": "#8A5CE6"},
             sfx=_sfx(("Motions & Transitions/Shimmer Motion.caf", 0, 4),
                      *(("Motions & Transitions/Zap.caf", at, -12) for at in BOLTS_S))),
    Template("sound-burst", "魔性字喷涌（花字写 1–4 个字的拟声词）", "head", ("嚼嚼嚼", "魔性重复", "碎碎念"),
             ("噼里啪啦", "嗡嗡", "咔嚓", "嘎嘣脆"), 2.6, needs=("face", "short_caption"), params={"color": "#FF5C8A"},
             sfx=_sfx(*(("Motions & Transitions/Cartoon Accent 16.caf", round(i * BURST_STEP_S, 2), -10) for i in range(12)))),
    Template("brain-loading", "大脑启动中（花字就是大标题）", "head", ("反应不过来", "卡壳", "努力理解"),
             ("反应过来", "等一下", "没听懂", "什么意思"), 2.6, needs=("face",),
             params={"text": "大脑启动中", "color": "#2F9BFF"},
             sfx=_sfx(("Motions & Transitions/Cartoon Accent 22.caf", .1, -12), ("Motions & Transitions/Clock Cartoon.caf", .5, -2))),
    Template("laugh-heads", "哈哈哈飞头", "head", ("大笑", "笑出声", "嘲笑"), ("哈哈", "笑死", "太好笑"),
             2.6, needs=("face", "person_mask"), copies_picture=True, params={"color": "#4AA8FF"},
             sfx=_sfx(("People/Laugh Cartoon 3.caf", 0, -6), ("People/Laugh Cartoon 5.caf", 1.0, -10))),
    Template("tear-falls", "瀑布泪", "head", ("委屈", "感动", "心疼钱"), ("好感动", "委屈", "想哭", "好贵"),
             2.4, needs=("face",), params={"color": "#6CC4FF"},
             sfx=_sfx(("People/Cry Cartoon 1.caf", 0, -8), ("Ambience/Water Fountain.caf", .1, -14))),
    Template("sparkle-eyes", "闪亮大眼", "head", ("装无辜", "期待", "求求了"), ("想要", "可以吗", "求你", "期待"),
             2.4, needs=("face",), copies_picture=True, params={"color": "#FFEC82"},
             sfx=_sfx(("Motions & Transitions/Bell Cascade 1.caf", 0, -8),)),
    Template("electric-aura", "闪电气场", "person", ("燃起来了", "霸气", "开挂"), ("我来", "看我的", "有的就是钱", "冲啊"),
             2.4, needs=("person_mask",), params={"color": "#35D6FF"},
             sfx=_sfx(("Motions & Transitions/Zap.caf", 0, -6), ("Mech:Tech/Electrical Noise 1.caf", .1, -12))),
    Template("thunder-hair", "雷劈炸毛", "head", ("震惊", "翻车", "晴天霹雳"), ("什么", "完了", "不会吧", "翻车"),
             2.4, needs=("face", "person_mask", "headroom"), params={"color": "#4A3630"},
             sfx=_sfx(("Ambience/Thunder and Lightning 1.caf", STRIKE_S, -2), ("Motions & Transitions/Zap.caf", STRIKE_S, -6))),
    Template("mind-theater", "脑内小剧场", "overlay", ("回忆", "脑补", "嘴馋"), ("想起", "想吃", "上次", "好像"),
             3.0, needs=("face", "scene"), params={"color": "#6C63C7"},
             sfx=_sfx(("Motions & Transitions/Harp Transition 1.caf", 0, -8),)),
)}
# Needs nothing from the picture, and is no longer than any template it stands in for.
FALLBACK = "punch-in"


def clean_text(value: Any, limit: int = MAX_TEXT) -> str:
    """One short line the caption font can draw: no emoji, control or unassigned characters."""
    line = " ".join(str(value or "").split())
    return "".join(
        c for c in line if unicodedata.category(c) not in ("So", "Cs", "Co", "Cn", "Cc", "Cf", "Mn")
    )[:limit].strip()


def clean_params(template: str, raw: Mapping[str, Any]) -> dict[str, Any]:
    """The template's parameters with every usable value of *raw* applied; the rest is ignored."""
    out = dict(TEMPLATES[template].params)
    for name in out:
        value = raw.get(name)
        if name == "color":
            if isinstance(value, str) and _HEX.fullmatch(value):
                out[name] = value.upper()
        elif name == "zoom":
            if isinstance(value, (int, float)) and not isinstance(value, bool):
                out[name] = min(2.0, max(1.1, float(value)))
        else:
            out[name] = clean_text(value, 2 if name == "mark" else MAX_TEXT) or out[name]
    return out


def builtin(template: Template) -> EffectDef:
    return EffectDef(
        id=template.id, template=template.id, version=template.version, name=template.name, use_when=list(template.use_when),
        keywords=list(template.keywords), params=dict(template.params),
    )


def variant(template: str, name: str, use_when: list[str], raw: Mapping[str, Any]) -> EffectDef | None:
    """A new library effect built on *template*; ``None`` when it would look like the built-in one."""
    if template not in TEMPLATES:
        return None
    params = clean_params(template, raw)
    if params == dict(TEMPLATES[template].params):
        return None
    # The id follows the look, so asking for the same look again finds the same effect.
    digest = hashlib.sha256(json.dumps(params, sort_keys=True, ensure_ascii=False).encode()).hexdigest()[:8]
    return EffectDef(
        id=f"{template}-{digest}", template=template, params=params,
        name=clean_text(name, 20) or TEMPLATES[template].name,
        use_when=[w for w in (clean_text(u, 20) for u in use_when[:5]) if w],
    )
