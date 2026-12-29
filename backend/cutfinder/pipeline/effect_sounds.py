"""The user's own sound in place of the one an effect comes with, asked for in the chat.

"From now on use X for the storm cloud" is kept in the effects library and counts for
what is added later; what is in a project changes only when the user says so.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass

from ..cutplan.assist_parse import parse_range
from ..cutplan.cut_requests import Unclear
from ..domain.models import EffectDef, SoundDef
from ..effects.catalog import TEMPLATES
from ..sounds.library import SoundLibrary
from .effects_service import EffectsService, effect_label

_SOUND = re.compile(r"声音|音效|\bsounds?\b", re.I)
_STANDING = re.compile(r"以后|今后|从现在起|每次|默认|都|\balways\b|from now on|every time", re.I)
_OWN = re.compile(r"恢复|改回|换回|原来的|自带的|\boriginal\b|\brestore\b|\breset\b|built-in", re.I)
_CHANGE = re.compile(r"换|用|改|配|\b(?:use|change|replace|swap|set|give)\b", re.I)
_ADD = re.compile(r"加|\badd\b", re.I)
_INTO = re.compile(r"(?:声音|音效)[^，。]{0,3}(?:换成|改成|用)|(?:sound) (?:to|with)\b", re.I)
_EFFECT = re.compile(r"特效|\beffect\b", re.I)


@dataclass(frozen=True)
class Wish:
    effect: EffectDef | None         # None: the one at the time that was said
    sound: SoundDef | None           # None: the sounds it comes with
    always: bool                     # for what is added from now on, not for one place


class EffectSounds:
    def __init__(self, effects: EffectsService, library: SoundLibrary, say: Callable[..., str]) -> None:
        self._effects = effects
        self._library = library
        self._say = say

    def read(self, text: str) -> Wish | None:
        """What *text* wants about the sound of an effect, or ``None`` when it is about something else."""
        timed, standing = parse_range(text) is not None, bool(_STANDING.search(text))
        own = bool(_OWN.search(text))
        if not (own or _CHANGE.search(text)) or not (_SOUND.search(text) or standing and not timed):
            return None
        if _ADD.search(text) and not standing:
            return None
        labels = [effect_label(e.name, "") for e in self._effects.library.load()]
        named = sorted(((n, s) for s in self._library.load() for n in (s.name, *s.aliases) if _said(n, _without(
            text, [label for label in labels if n != label and n in label]))),
                       key=lambda pair: -len(pair[0]))
        rest = text
        for name, _ in named:
            rest = re.sub(re.escape(name), " ", rest, flags=re.I)
        sound = None if own or not named else named[0][1]
        if sound is None and not own and not (_INTO.search(text) and _SOUND.search(text)):
            return None
        effect = self._effect(rest)
        if effect is None and not (timed and _EFFECT.search(text)):
            return None
        if sound is None and not own:
            raise Unclear("effect_sound_unknown")
        if sound is not None and not sound.enabled:
            raise Unclear("sound_switched_off", name=sound.name)
        return Wish(effect, sound, not timed)

    def keep(self, wish: Wish) -> str:
        """Use the sound from now on → what to tell the user."""
        assert wish.effect is not None
        self._effects.library.set_sound(wish.effect.id, wish.sound.id if wish.sound else "")
        name = effect_label(wish.effect.name, "")
        return self._say("effect_sound_set", effect=name, name=wish.sound.name) if wish.sound else self._say(
            "effect_sound_reset", effect=name)

    def _effect(self, text: str) -> EffectDef | None:
        """The effect *text* names, also by a part of its name; :class:`Unclear` when it could be several."""
        found: list[tuple[tuple[bool, bool, int], EffectDef]] = []
        singles = []
        for effect in self._effects.library.load():
            label = effect_label(effect.name, "")
            if TEMPLATES[effect.template].of:
                singles += [effect] if _said(label, text) else []
                continue
            for part in {*label.split("+"), effect.id.replace("-", " ")}:
                shared = len(part) if _said(part, text) else 0 if part.isascii() else _shared(part, text)
                if shared >= 2:
                    found.append(((shared == len(part), part == label, shared), effect))
        if not found:
            return max(singles, key=lambda e: len(e.name), default=None)
        best = max(key for key, _ in found)
        effects = list({e.id: e for key, e in found if key == best}.values())
        if len(effects) > 1:
            raise Unclear("effect_sound_which", list="、".join(effect_label(e.name, "") for e in effects))
        return effects[0]


def _without(text: str, names: list[str]) -> str:
    for name in names:
        text = text.replace(name, " ")
    return text


def _said(name: str, text: str) -> bool:
    return re.search(rf"(?<![a-z]){re.escape(name)}(?![a-z])", text, re.I) is not None


def _shared(a: str, b: str) -> int:
    """Length of the longest text that is in both."""
    return max((n for i in range(len(a)) for n in range(1, len(a) - i + 1) if a[i:i + n] in b), default=0)
