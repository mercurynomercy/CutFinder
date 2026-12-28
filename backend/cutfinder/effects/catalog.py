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
    needs: tuple[str, ...] = ()      # "face" | "person_mask"
    captioned: bool = True           # draws the caption the model wrote
    copies_picture: bool = False     # the overlay carries footage, so its colours must match
    params: Mapping[str, Any] = field(default_factory=dict)
    sfx: tuple[EffectSfx, ...] = ()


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
        id=template.id, template=template.id, name=template.name, use_when=list(template.use_when),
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
