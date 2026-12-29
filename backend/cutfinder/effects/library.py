"""EffectLibrary — the reusable effects on disk, shared by every footage library.

    <root>/index.json                 what a rough cut searches first
    <root>/library/builtin/<id>/      shipped with CutFinder; refreshed from the code
    <root>/library/custom/<id>/       everything added later; never changed or removed here
    <root>/disabled.json              ids the user switched off, apart from the refreshed files
    <root>/sounds.json                effect id → the sound of the user's library it plays instead of its own

Each effect folder holds ``effect.json`` plus a preview and poster made on this
Mac the first time the effect is used, so nothing CutFinder ships shows anyone.
"""

from __future__ import annotations

import datetime as _dt
import json
import logging
import os
import shutil
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from pydantic import ValidationError

from ..domain.models import EffectDef
from .catalog import TEMPLATES, builtin, clean_params

logger = logging.getLogger(__name__)

BUILTIN = "builtin"
CUSTOM = "custom"
# The effects page and a rough cut may use the folder at the same time.
_LOCK = threading.RLock()


@dataclass(frozen=True)
class LibraryEntry:
    """One effect with its place on disk, for browsing."""

    effect: EffectDef
    source: str                      # BUILTIN | CUSTOM
    enabled: bool
    preview: Path | None
    poster: Path | None


def read_json(path: Path) -> dict[str, Any]:
    """The JSON object in *path*, or ``{}`` when it is missing or unreadable."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def write_json(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    partial = path.with_name(path.name + ".part")
    partial.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.replace(partial, path)


class EffectLibrary:
    def __init__(self, root: Path) -> None:
        self.root = root
        self._folders = root / "library"

    def load(self) -> list[EffectDef]:
        """Every usable effect, built-in first. Also refreshes the built-ins and the index."""
        with _LOCK:
            return [effect for _, effect in self._refresh()]

    def entries(self) -> list[LibraryEntry]:
        """The same effects with their samples and whether they are switched on."""
        with _LOCK:
            off, out = self.disabled(), []
            for source, effect in self._refresh():
                folder = self._folders / source / effect.id
                preview, poster = folder / "preview.mp4", folder / "poster.jpg"
                out.append(LibraryEntry(effect, source, effect.id not in off, preview if preview.is_file() else None,
                                        poster if poster.is_file() else None))
            return out

    def disabled(self) -> set[str]:
        """Ids of the effects the user switched off."""
        ids = read_json(self.root / "disabled.json").get("disabled")
        return {i for i in ids if isinstance(i, str)} if isinstance(ids, list) else set()

    def set_enabled(self, effect_id: str, enabled: bool) -> None:
        """Switch one effect on or off; ``KeyError`` when the library has no such effect."""
        with _LOCK:
            if all(effect.id != effect_id for effect in self.load()):
                raise KeyError(effect_id)
            off = self.disabled()
            off = off - {effect_id} if enabled else off | {effect_id}
            write_json(self.root / "disabled.json", {"schema_version": 1, "disabled": sorted(off)})

    def sounds(self) -> dict[str, str]:
        """Effect id → id of the user's sound it plays instead of its own."""
        found = read_json(self.root / "sounds.json").get("sounds")
        return {k: v for k, v in found.items() if isinstance(v, str)} if isinstance(found, dict) else {}

    def set_sound(self, effect_id: str, sound_id: str) -> None:
        """Let one effect play a sound of the user's library, or its own again when that is ``""``.

        ``KeyError`` when the library has no such effect.
        """
        with _LOCK:
            if all(effect.id != effect_id for effect in self.load()):
                raise KeyError(effect_id)
            kept = {k: v for k, v in self.sounds().items() if k != effect_id} | ({effect_id: sound_id} if sound_id else {})
            write_json(self.root / "sounds.json", {"schema_version": 1, "sounds": kept})

    def _refresh(self) -> list[tuple[str, EffectDef]]:
        self._migrate_flat_layout()
        effects: list[tuple[str, EffectDef]] = []
        for template in TEMPLATES.values():
            effect = builtin(template)
            folder = self._folders / BUILTIN / effect.id
            data = _document(effect)
            old = read_json(folder / "effect.json")
            if old != data:
                if old.get("version", effect.version) != effect.version:  # its sample shows the old look
                    for name in ("preview.mp4", "poster.jpg"):
                        (folder / name).unlink(missing_ok=True)
                write_json(folder / "effect.json", data)
            effects.append((BUILTIN, effect))
        for path in sorted((self._folders / CUSTOM).glob("*/effect.json")):
            custom = _read_effect(path)
            if custom is not None and custom.id not in TEMPLATES:
                effects.append((CUSTOM, custom))
        self._write_index(effects)
        return effects

    def add(self, effect: EffectDef) -> None:
        """Store a new custom effect; one with this id that is already there stays as it is."""
        path = self._folders / CUSTOM / effect.id / "effect.json"
        if not path.is_file():
            write_json(path, {**_document(effect), "created": _dt.date.today().isoformat()})
            self.load()

    def add_sample(self, effect_id: str, preview: Path, poster: Path) -> None:
        """Keep a rendered *preview* and *poster* as the effect's sample when it has none yet."""
        folder = self._folders / (BUILTIN if effect_id in TEMPLATES else CUSTOM) / effect_id
        for source, name in ((preview, "preview.mp4"), (poster, "poster.jpg")):
            if folder.is_dir() and source.is_file() and not (folder / name).exists():
                shutil.copyfile(source, folder / name)

    def _migrate_flat_layout(self) -> None:
        """Move ``library/<id>/`` of the first drafts to its built-in or custom place."""
        for path in list(self._folders.glob("*/effect.json")):
            folder = path.parent
            target = self._folders / (BUILTIN if folder.name in TEMPLATES else CUSTOM) / folder.name
            if not target.exists():
                target.parent.mkdir(parents=True, exist_ok=True)
                os.replace(folder, target)

    def _write_index(self, effects: list[tuple[str, EffectDef]]) -> None:
        index = {
            "schema_version": 2,
            "applied_location": "<library>/<YYYY-MM-DD>/effects/<clip>/",
            "effects": [{
                "id": e.id, "source": source, "version": e.version, "name": e.name, "template": e.template,
                "category": TEMPLATES[e.template].category, "use_when": e.use_when, "keywords": e.keywords,
                "needs": list(TEMPLATES[e.template].needs), "path": f"library/{source}/{e.id}/effect.json",
            } for source, e in effects],
        }
        if read_json(self.root / "index.json") != index:
            write_json(self.root / "index.json", index)


def _document(effect: EffectDef) -> dict[str, Any]:
    template = TEMPLATES[effect.template]
    return {
        "schema_version": 2, **effect.model_dump(), "category": template.category, "needs": list(template.needs),
        "preview": "preview.mp4", "poster": "poster.jpg",
        "sfx": [{"ref": "fcp-sound-effects:" + s.ref, "offset_s": s.offset_s, "gain_db": s.gain_db,
                 "if_missing": "skip"} for s in template.sfx],
    }


def _read_effect(path: Path) -> EffectDef | None:
    data = read_json(path)
    template, raw = data.get("template"), data.get("params")
    if template not in TEMPLATES:
        logger.warning("Skipping effect %s: unknown template %r", path.parent.name, template)
        return None
    fields = {k: v for k, v in data.items() if k in EffectDef.model_fields}
    fields |= {"id": path.parent.name, "params": clean_params(template, raw if isinstance(raw, dict) else {})}
    try:
        return EffectDef(**fields)
    except ValidationError as exc:
        logger.warning("Skipping unreadable effect %s: %s", path.parent.name, exc)
        return None
