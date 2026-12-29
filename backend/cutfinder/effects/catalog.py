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
from dataclasses import dataclass, field, replace
from typing import Any

from ..domain.models import EffectDef, EffectSfx

MAX_TEXT = 12
WORDS = "words"                      # the layer of the caption
# "……": six small copies of the person's own head, one after another.
DOTS = 6
DOT_FIRST_S = .04
DOT_STEP_S = .14
SWEAT_S = .15
BUBBLE_POP_S = 2.1
WORD_FIRST_S = .1
WORD_LAST_S = .32
GLOOM_BOLT_S = .95                       # it flickers a second time .2 s later
BOLTS_S = (.95, 2.05)                    # lightning beside the thinking head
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
    needs: tuple[str, ...] = ()      # "face" | "person_mask" | "headroom" | "short_caption" | "caption_room" | "scene" (other footage)
    recolour: bool = False           # the user may ask for another colour
    captioned: bool = True           # draws the caption the model wrote
    needs_caption: bool = False      # and is nothing without it
    # What it is made of, from the lowest up: id → zh, en. Each is a video of its own in Final Cut Pro, with the
    # caption as one more on top. Empty: it cannot be taken apart, or is just one thing.
    parts: Mapping[str, tuple[str, str]] = field(default_factory=dict)
    behind: str = ""                 # the part that can go behind the people
    copies_picture: bool = False     # the overlay carries footage, so its colours must match
    alone: bool = False              # moves the picture or redraws the people, so no other effect fits at the same time
    params: Mapping[str, Any] = field(default_factory=dict)
    sfx: tuple[EffectSfx, ...] = ()
    version: int = 1                 # goes up when the look changes, so old samples and renders are made again
    # One part of the template `of` by itself. Only for who asks for it by name: a rough cut uses the whole effect.
    of: str = ""
    part: str = ""

    def layers(self, text: str) -> list[str]:
        """The ids of its layers with the caption *text*, from the lowest up; none when it stays in one piece."""
        return [*self.parts, *([WORDS] if self.captioned and (text or self.needs_caption) else [])] if self.parts else []


def _sfx(*items: tuple[str, float, float]) -> tuple[EffectSfx, ...]:
    return tuple(EffectSfx(ref=ref, offset_s=at, gain_db=gain) for ref, at, gain in items)


TEMPLATES: dict[str, Template] = {t.id: t for t in (
    Template("bighead-track", "跟踪大头", "head", ("表情夸张", "震惊", "报价格/数字"), ("大头", "震惊", "多少钱"),
             2.0, needs=("face", "person_mask"), copies_picture=True, parts={"head": ("大头", "big head")}, alone=True, params={"color": "#FFFFFF"},
             sfx=_sfx(("Motions & Transitions/Cartoon Accent 01.caf", 0, -8), ("Impacts & Crashes/Impact Hit.caf", .5, -12))),
    Template("person-popout", "人物凸出", "person", ("得意", "大笑", "夸人"), ("描边", "复制", "分身"),
             2.0, needs=("person_mask",), copies_picture=True, parts={"person": ("人物", "person")}, alone=True, params={"color": "#7A48EB"},
             sfx=_sfx(("Motions & Transitions/Swish 1.caf", 0, -6), ("Motions & Transitions/Swish 2.caf", .15, -8))),
    Template("question-head", "问号大头", "head", ("疑惑", "反问"), ("吗", "什么", "？"),
             1.8, "end", ("face",), parts={"marks": ("问号", "question marks")}, alone=True, params={"mark": "？", "color": "#46BEFF", "zoom": 1.55},
             sfx=_sfx(("People/Huh? Cartoon.caf", .05, -6))),
    Template("exclaim-head", "感叹号大头", "head", ("吐槽", "下结论", "惊讶"), ("不会", "绝对", "！"),
             1.7, needs=("face",), parts={"marks": ("感叹号", "exclamation marks")}, alone=True, params={"mark": "！", "color": "#FF4646", "zoom": 1.75},
             sfx=_sfx(("Impacts & Crashes/Impact Hit.caf", 0, -10), ("People/No! Cartoon 1.caf", .3, -8))),
    Template("caption-pop", "花字", "caption", ("说到重点", "补一句吐槽", "点题"), ("重点是", "其实", "记住"),
             2.4, needs=("caption_room",), needs_caption=True, recolour=True, params={"color": "#FFE228"},
             sfx=_sfx(("Motions & Transitions/Swish 2.caf", 0, -12))),
    Template("caption-bar", "名字条+台词条", "caption", ("金句", "人物自我标签"), ("我们是", "我就是"),
             2.6, needs_caption=True, params={"color": "#FF7A3C"},
             sfx=_sfx(("Motions & Transitions/Swish 2.caf", 0, -8), ("Motions & Transitions/Bell Small.caf", .4, -10))),
    Template("caption-haha", "满屏哈哈哈", "caption", ("集体大笑",), ("哈哈哈",),
             2.4, needs=("person_mask",), captioned=False, params={"text": "哈哈哈哈哈~", "color": "#FFFFFF"},
             sfx=_sfx(("People/Laugh Cartoon 1.caf", 0, -10))),
    Template("punch-in", "突然推镜+花字", "camera", ("吐槽重音", "强调"), ("太…了",),
             1.6, alone=True, params={"zoom": 1.6, "color": "#FFE228"},
             sfx=_sfx(("Impacts & Crashes/Impact Knock.caf", 0, -6), ("Impacts & Crashes/Impact Hit.caf", .5, -6))),
    Template("screen-shake", "震屏", "camera", ("崩溃", "喊叫", "撞击"), ("太饿了", "啊"),
             1.6, alone=True, params={"color": "#FF3E3E"},
             sfx=_sfx(("Impacts & Crashes/Impact Hit Reverb 01.caf", 0, -6))),
    Template("speed-lines", "漫画速度线", "overlay", ("下决心", "冲刺", "宣言"), ("我就要", "冲"),
             1.8, parts={"lines": ("速度线", "speed lines")}, alone=True, params={"color": "#FF3E3E", "zoom": 1.25},
             sfx=_sfx(("Motions & Transitions/Whoosh 01.caf", 0, -8), ("Impacts & Crashes/Impact Hit.caf", .2, -10))),
    Template("freeze-frame", "定格+花字", "time", ("金句收尾", "表情定格"), ("就是",),
             1.6, "end", ("face",), copies_picture=True, parts={"still": ("定格画面", "still")}, alone=True, params={"color": "#FFE228"},
             sfx=_sfx(("Mech:Tech/Camera 1.caf", 0, -4))),
    Template("speechless-dots", "无语六个点", "head", ("无语", "尴尬", "冷场", "被噎住"), ("无语", "尴尬", "算了", "……"),
             2.4, "end", ("face", "person_mask"), captioned=False, copies_picture=True, params={"color": "#9CCBFF"},
             sfx=_sfx(*(("Mech:Tech/Click Off FX.caf", DOT_FIRST_S + i * DOT_STEP_S, -4) for i in range(DOTS))), version=2),
    Template("sweat-drop", "无语大汗滴", "head", ("无语", "无奈", "心虚", "头大"), ("头大", "汗", "无语", "服了"),
             2.6, "end", ("face",), captioned=False, alone=True, params={"color": "#2FA8F5"},
             sfx=_sfx(("Work:Home/Bathtub Drip.caf", SWEAT_S - .1, 2))),
    Template("fire-eyes", "气到冒火", "head", ("生气", "愤怒", "斗志"), ("气死", "生气", "火大", "拼了"),
             2.2, needs=("face",), parts={"fire": ("火焰", "fire")}, params={"color": "#F2461D"},
             sfx=_sfx(("Weapons/Flame Thrower.caf", 0, -8)), version=2),
    Template("kettle-steam", "头顶水壶冒气", "head", ("气炸", "憋着火", "不耐烦"), ("气炸", "受不了", "忍不了", "等太久"),
             2.4, needs=("face", "headroom"), parts={"kettle": ("水壶", "kettle")}, params={"color": "#F2A33A"},
             sfx=_sfx(("Motions & Transitions/Cartoon Accent 05.caf", 0, -8), ("Mech:Tech/Steam FX 01.caf", .4, -4))),
    Template("gloom-cloud", "头顶乌云", "head", ("郁闷", "发懵", "倒霉", "没精神"), ("郁闷", "好累", "懵", "倒霉"),
             2.6, needs=("face", "headroom"), parts={"rain": ("雨", "rain"), "cloud": ("乌云", "cloud")}, params={"color": "#6A4E9C"},
             sfx=_sfx(("Ambience/Rain 1.caf", .3, -8), ("Ambience/Thunder and Lightning 1.caf", GLOOM_BOLT_S, -6)), version=2),
    Template("snot-bubble", "鼻涕泡", "head", ("呆住", "冷", "犯困"), ("好困", "好冷", "发呆", "睡"),
             2.4, needs=("face",), parts={"bubble": ("鼻涕泡", "bubble")}, params={"color": "#9ADCF5"},
             sfx=_sfx(("People/Snore 1.caf", 0, -8), ("Misc./Balloon Pop.caf", BUBBLE_POP_S - .2, -4))),
    Template("swirl-sky", "漩涡天空", "person", ("崩溃", "震惊", "天旋地转"), ("崩溃", "天哪", "怎么会", "晕"),
             2.4, needs=("person_mask",), parts={"sky": ("漩涡", "swirls")}, params={"color": "#F0703C"},
             sfx=_sfx(("People/Oh-No Cartoon 1.caf", .1, -6))),
    Template("giant-word", "超大字砸屏（花字限 1–4 个字）", "caption", ("强调情绪", "一个字的反应"), ("痛", "绝", "爽", "饿"),
             1.7, needs=("short_caption",), needs_caption=True, params={"color": "#FFFFFF"},
             sfx=_sfx(("Impacts & Crashes/Impact Knock.caf", WORD_FIRST_S, -4),
                      ("Impacts & Crashes/Impact Hit.caf", WORD_LAST_S, -6))),
    Template("thinking-cloud", "紫色思考云（花字用空格分成 2–3 个短词）", "head", ("苦想", "等灵感", "接收信号"),
             ("怎么说呢", "我在想", "想想", "灵感"), 3.0, needs=("face", "person_mask"), needs_caption=True,
             params={"text": "让我想想", "color": "#8A5CE6"},
             sfx=_sfx(("Motions & Transitions/Shimmer Motion.caf", 0, 4),
                      *(("Motions & Transitions/Zap.caf", at, -12) for at in BOLTS_S)), version=2),
    Template("sound-burst", "魔性字喷涌（花字写 1–4 个字的拟声词）", "head", ("嚼嚼嚼", "魔性重复", "碎碎念"),
             ("噼里啪啦", "嗡嗡", "咔嚓", "嘎嘣脆"), 2.6, needs=("face", "short_caption"), needs_caption=True, params={"color": "#FF5C8A"},
             sfx=_sfx(*(("Motions & Transitions/Cartoon Accent 16.caf", round(i * BURST_STEP_S, 2), -10) for i in range(12)))),
    Template("brain-loading", "大脑启动中（花字就是大标题）", "head", ("反应不过来", "卡壳", "努力理解"),
             ("反应过来", "等一下", "没听懂", "什么意思"), 2.6, needs=("face",), needs_caption=True,
             parts={"sweat": ("汗滴", "sweat"), "ring": ("转圈", "ring")}, params={"text": "大脑启动中", "color": "#2F9BFF"},
             sfx=_sfx(("Motions & Transitions/Cartoon Accent 22.caf", .1, -12), ("Motions & Transitions/Clock Cartoon.caf", .5, -2))),
    Template("laugh-heads", "哈哈哈飞头", "head", ("大笑", "笑出声", "嘲笑"), ("哈哈", "笑死", "太好笑"),
             2.6, needs=("face", "person_mask"), copies_picture=True, parts={"heads": ("飞头", "heads")}, params={"color": "#4AA8FF"},
             sfx=_sfx(("People/Laugh Cartoon 3.caf", 0, -6), ("People/Laugh Cartoon 5.caf", 1.0, -10))),
    Template("tear-falls", "瀑布泪", "head", ("委屈", "感动", "心疼钱"), ("好感动", "委屈", "想哭", "好贵"),
             2.4, needs=("face",), parts={"tears": ("眼泪", "tears")}, params={"color": "#6CC4FF"},
             sfx=_sfx(("People/Cry Cartoon 1.caf", 0, -8), ("Ambience/Water Fountain.caf", .1, -14)), version=2),
    Template("sparkle-eyes", "闪亮大眼", "head", ("装无辜", "期待", "求求了"), ("想要", "可以吗", "求你", "期待"),
             2.4, needs=("face",), copies_picture=True, params={"color": "#FFEC82"},
             parts={"eyes": ("大眼", "big eyes"), "stars": ("星星", "stars")}, behind="stars",
             sfx=_sfx(("Motions & Transitions/Bell Cascade 1.caf", 0, -8),)),
    Template("electric-aura", "闪电气场", "person", ("燃起来了", "霸气", "开挂"), ("我来", "看我的", "有的就是钱", "冲啊"),
             2.4, needs=("person_mask",), parts={"aura": ("电光", "sparks")}, params={"color": "#35D6FF"},
             sfx=_sfx(("Motions & Transitions/Zap.caf", 0, -6), ("Mech:Tech/Electrical Noise 1.caf", .1, -12))),
    Template("thunder-hair", "雷劈炸毛", "head", ("震惊", "翻车", "晴天霹雳"), ("什么", "完了", "不会吧", "翻车"),
             2.4, needs=("face", "person_mask", "headroom"), parts={"light": ("背后的光", "light"), "hair": ("爆炸头", "hair"), "bolt": ("闪电", "lightning")}, params={"color": "#4A3630"},
             sfx=_sfx(("Ambience/Thunder and Lightning 1.caf", STRIKE_S, -2), ("Motions & Transitions/Zap.caf", STRIKE_S, -6))),
    Template("mind-theater", "脑内小剧场", "overlay", ("回忆", "脑补", "嘴馋"), ("想起", "想吃", "上次", "好像"),
             3.0, needs=("face", "scene"), parts={"bubble": ("气泡", "bubble")}, params={"color": "#6C63C7"},
             sfx=_sfx(("Motions & Transitions/Harp Transition 1.caf", 0, -8),)),
)}
# The effects made of several drawings: each drawing on its own, with which of the sounds go with it.
_SINGLES: dict[str, dict[str, tuple[int, ...]]] = {
    "gloom-cloud": {"cloud": (1,), "rain": (0,)},
    "brain-loading": {"ring": (1,), "sweat": (0,)},
    "sparkle-eyes": {"eyes": (0,), "stars": (0,)},
    "thunder-hair": {"hair": (1,), "bolt": (0, 1), "light": (0,)},
}


def _single(whole: Template, part: str, sounds: tuple[int, ...]) -> Template:
    return replace(
        whole, id=f"{whole.id}-{part}", of=whole.id, part=part, name=whole.parts[part][0], parts={},
        use_when=(f"{re.sub('（.*）', '', whole.name)}的单件",), keywords=(), captioned=False, needs_caption=False,
        behind=part if part == whole.behind else "", copies_picture=whole.copies_picture and part == "eyes",
        sfx=tuple(whole.sfx[n] for n in sounds))


TEMPLATES.update({t.id: t for t in [
    _single(TEMPLATES[whole], part, sounds) for whole, parts in _SINGLES.items() for part, sounds in parts.items()]})
# Needs nothing from the picture, and is no longer than any template it stands in for.
# What each one looks like, for finding the effect a picture shows.
LOOKS: dict[str, str] = {
    "bighead-track": "人物自己的头被抠出来放大，带白色描边，盖在原来的头上跟着动，旁边有花字",
    "person-popout": "整个上半身带彩色描边凸出来，旁边排着几个变小的同一个人，都带身体",
    "question-head": "画面推近到脸上，头两边冒出大问号",
    "exclaim-head": "画面推近到脸上，头两边冒出大感叹号",
    "caption-pop": "只有一行描边花字，画面本身没有变化，也没有别的图案",
    "caption-bar": "画面上方一行花字，下方一条综艺字幕条：左边是带图标的名字条，右边是台词",
    "caption-haha": "人物背后铺满一行行重复的“哈哈哈哈”文字",
    "punch-in": "画面突然推近放大，加一行描边花字，没有别的图案",
    "screen-shake": "整个画面剧烈抖动，没有贴图",
    "speed-lines": "四周向中心聚拢的黑白漫画集中线、速度线",
    "freeze-frame": "整个画面外围一圈白色相框边，像一张定格的照片，加花字",
    "speechless-dots": "人物自己的头缩成六个描边小贴纸，头两边各三个，排成一排像省略号",
    "sweat-drop": "额角挂着一大滴蓝色汗珠，没有别的图案",
    "fire-eyes": "头发上方烧着一圈逼真的火焰，或者两只耳朵往外喷火",
    "kettle-steam": "头顶有一个生气表情的卡通水壶在冒蒸汽",
    "gloom-cloud": "头顶一团紫黑色乌云，下雨并打闪电",
    "snot-bubble": "鼻子上吹出一个蓝色鼻涕泡",
    "swirl-sky": "人物背后变成彩色漩涡花纹，像梵高的星空",
    "giant-word": "一两个超大的白底黑边字砸在画面上，几乎占满屏幕",
    "thinking-cloud": "头顶和头两侧罩着一团蓬松的紫色云，几个小字和黄蓝弧线绕着云转，带细闪电",
    "sound-burst": "从嘴边向两侧喷出一串串弧形排列、越来越大的拟声词",
    "brain-loading": "头上有加载转圈图标和汗滴，下方是蓝白大标题",
    "laugh-heads": "只有头、没有身体的描边小贴纸，从人物旁边一个接一个飞出去，由小变大",
    "tear-falls": "两眼下方喷出瀑布一样的卡通泪水，眼睛完整露出",
    "sparkle-eyes": "人物自己的眼睛被放大成带白边的大眼贴纸，周围有星光",
    "electric-aura": "人物身体轮廓发光，周围窜出锯齿状电光",
    "thunder-hair": "闪电劈到头上，头发变成炸开的黑色爆炸头，冒电火花",
    "mind-theater": "头旁边冒出一个思考气泡，气泡里播放另一段画面",
}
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
    if template not in TEMPLATES or TEMPLATES[template].of:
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
