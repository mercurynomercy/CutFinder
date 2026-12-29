"""Effects library API: listing, switching and previews."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any

from fastapi import FastAPI
from fastapi.testclient import TestClient

from cutfinder.api.effect_routes import _build_router
from cutfinder.effects.library import EffectLibrary
from cutfinder.ports.effects import EffectUnavailable


def _client(service: Any) -> TestClient:
    app = FastAPI()
    app.include_router(_build_router(SimpleNamespace(effects=service, sounds=SimpleNamespace(
        library=SimpleNamespace(load=lambda: [SimpleNamespace(id="abc")])))))
    return TestClient(app)


def test_list_and_switch(tmp_path: Path) -> None:
    client = _client(SimpleNamespace(library=EffectLibrary(tmp_path), enabled=False, own_sound=lambda effect_id: None))
    assert client.put("/api/effects/bighead-track", json={"enabled": False}).json() == {"id": "bighead-track", "enabled": False}
    body = client.get("/api/effects").json()
    assert body["dir"] == str(tmp_path) and body["enabled"] is False
    first = body["effects"][0]
    assert first["id"] == "bighead-track" and first["enabled"] is False and first["source"] == "builtin"
    assert first["limits"] == ["face", "person_mask", "sdr"] and first["preview"] is None
    assert all(e["enabled"] for e in body["effects"][1:])
    assert client.put("/api/effects/nope", json={"enabled": True}).status_code == 404


def test_preview_is_made_or_explained(tmp_path: Path) -> None:
    library = EffectLibrary(tmp_path)

    def make(effect_id: str) -> None:
        if effect_id != "punch-in":
            raise EffectUnavailable("没有合适的素材") if effect_id == "fire-eyes" else KeyError(effect_id)
        (tmp_path / "library/builtin/punch-in/preview.mp4").write_bytes(b"x")

    library.load()
    client = _client(SimpleNamespace(library=library, enabled=True, make_preview=make, own_sound=lambda effect_id: None))
    assert client.post("/api/effects/punch-in/preview").json()["preview"].endswith("punch-in/preview.mp4")
    failed = client.post("/api/effects/fire-eyes/preview")
    assert failed.status_code == 409 and failed.json()["detail"] == "没有合适的素材"
    assert client.post("/api/effects/nope/preview").status_code == 404


def test_an_effect_can_play_another_sound(tmp_path: Path) -> None:
    library = EffectLibrary(tmp_path)
    client = _client(SimpleNamespace(library=library, enabled=True, own_sound=lambda effect_id: SimpleNamespace(
        id=library.sounds()[effect_id]) if effect_id in library.sounds() else None))
    assert client.put("/api/effects/punch-in/sound", json={"sound": "abc"}).json() == {"id": "punch-in", "sound": "abc"}
    assert {e["id"]: e["sound"] for e in client.get("/api/effects").json()["effects"] if e["sound"]} == {"punch-in": "abc"}
    assert client.put("/api/effects/punch-in/sound", json={"sound": "zzz"}).status_code == 404
    assert client.put("/api/effects/nope/sound", json={"sound": "abc"}).status_code == 404
    assert client.put("/api/effects/punch-in/sound", json={"sound": ""}).json()["sound"] is None and library.sounds() == {}


def test_without_a_library_effects_are_unavailable() -> None:
    assert _client(None).get("/api/effects").status_code == 503
