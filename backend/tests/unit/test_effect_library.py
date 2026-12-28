"""The effects folder: built-in effects are refreshed, custom ones are left alone."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from cutfinder.effects.catalog import TEMPLATES, variant
from cutfinder.effects.library import EffectLibrary


def _json(path: Path) -> dict[str, Any]:
    data: dict[str, Any] = json.loads(path.read_text(encoding="utf-8"))
    return data


def _angry() -> Any:
    return variant("exclaim-head", "怒字大头", ["生气"], {"mark": "怒"})


def test_a_new_mac_gets_the_builtin_effects(tmp_path: Path) -> None:
    effects = EffectLibrary(tmp_path).load()
    assert [e.id for e in effects] == list(TEMPLATES)
    entries = _json(tmp_path / "index.json")["effects"]
    assert {e["source"] for e in entries} == {"builtin"}
    for entry in entries:
        assert _json(tmp_path / entry["path"])["id"] == entry["id"]
    # Nothing shipped shows a person: samples are made on this Mac when an effect is first used.
    assert not list(tmp_path.rglob("*.mp4")) + list(tmp_path.rglob("*.jpg"))


def test_loading_refreshes_builtins_and_never_touches_custom(tmp_path: Path) -> None:
    library = EffectLibrary(tmp_path)
    library.load()
    library.add(_angry())
    custom = tmp_path / "library/custom" / _angry().id
    (custom / "preview.mp4").write_bytes(b"mine")
    document = _json(custom / "effect.json") | {"name": "我改过的名字"}
    (custom / "effect.json").write_text(json.dumps(document), encoding="utf-8")
    builtin = tmp_path / "library/builtin/punch-in/effect.json"
    builtin.write_text(json.dumps(_json(builtin) | {"name": "旧名字", "version": 0}), encoding="utf-8")
    (builtin.parent / "preview.mp4").write_bytes(b"old look")

    effects = {e.id: e for e in EffectLibrary(tmp_path).load()}

    assert effects["punch-in"].name == _json(builtin)["name"] == "突然推镜+花字"
    assert not (builtin.parent / "preview.mp4").exists()      # it showed the old version
    assert effects[_angry().id].name == "我改过的名字"
    assert _json(custom / "effect.json") == document
    assert (custom / "preview.mp4").read_bytes() == b"mine"
    assert _json(tmp_path / "index.json")["effects"][-1]["source"] == "custom"


def test_the_flat_draft_layout_is_moved(tmp_path: Path) -> None:
    for name in ("punch-in", "my-own"):
        folder = tmp_path / "library" / name
        folder.mkdir(parents=True)
        (folder / "effect.json").write_text(json.dumps({"id": name, "version": 1, "template": "punch-in"}))
        (folder / "preview.mp4").write_bytes(name.encode())
    effects = EffectLibrary(tmp_path).load()
    assert sorted(p.name for p in (tmp_path / "library").iterdir()) == ["builtin", "custom"]
    assert (tmp_path / "library/builtin/punch-in/preview.mp4").read_bytes() == b"punch-in"
    assert (tmp_path / "library/custom/my-own/preview.mp4").read_bytes() == b"my-own"
    assert effects[-1].id == "my-own"


def test_unusable_custom_effects_are_skipped(tmp_path: Path) -> None:
    for name, text in (("broken", "{"), ("unknown", '{"template": "explode"}'), ("bad", '{"template": "punch-in", "version": "x"}')):
        (tmp_path / "library/custom" / name).mkdir(parents=True)
        (tmp_path / "library/custom" / name / "effect.json").write_text(text)
    assert len(EffectLibrary(tmp_path).load()) == len(TEMPLATES)


def test_the_first_sample_is_kept(tmp_path: Path) -> None:
    library = EffectLibrary(tmp_path)
    library.load()
    for content in (b"first", b"second"):
        (tmp_path / "p.mp4").write_bytes(content)
        (tmp_path / "p.jpg").write_bytes(content)
        library.add_sample("punch-in", tmp_path / "p.mp4", tmp_path / "p.jpg")
    assert (tmp_path / "library/builtin/punch-in/preview.mp4").read_bytes() == b"first"
    assert (tmp_path / "library/builtin/punch-in/poster.jpg").read_bytes() == b"first"


def test_a_switched_off_effect_stays_off_after_an_update(tmp_path: Path) -> None:
    library = EffectLibrary(tmp_path)
    library.load()
    library.add(_angry())
    for effect_id in ("punch-in", _angry().id, "screen-shake"):
        library.set_enabled(effect_id, False)
    library.set_enabled("screen-shake", True)
    builtin = tmp_path / "library/builtin/punch-in/effect.json"
    builtin.write_text(json.dumps(_json(builtin) | {"version": 0}), encoding="utf-8")      # an older app wrote it

    updated = EffectLibrary(tmp_path)
    assert _json(tmp_path / "library/custom" / _angry().id / "effect.json")["name"] == "怒字大头"
    assert {e.effect.id for e in updated.entries() if not e.enabled} == {"punch-in", _angry().id}
    assert _json(builtin)["version"] == 1
    assert len(updated.load()) == len(TEMPLATES) + 1       # still there to be browsed


def test_switching_an_unknown_effect_is_refused(tmp_path: Path) -> None:
    with pytest.raises(KeyError):
        EffectLibrary(tmp_path).set_enabled("nope", False)
    assert not (tmp_path / "disabled.json").exists()


def test_entries_show_the_sample_only_when_it_exists(tmp_path: Path) -> None:
    library = EffectLibrary(tmp_path)
    first = library.entries()[0]
    assert (first.source, first.enabled, first.preview, first.poster) == ("builtin", True, None, None)
    preview = tmp_path / "library/builtin" / first.effect.id / "preview.mp4"
    preview.write_bytes(b"x")
    assert library.entries()[0].preview == preview
