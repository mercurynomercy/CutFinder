"""Tests for the settings routes, focused on POST /settings/openai/test."""
from __future__ import annotations

from types import SimpleNamespace
from unittest import mock

from fastapi import FastAPI
from fastapi.testclient import TestClient


def _client(env, models_result=None, raise_exc=None):
    from cutfinder.api.settings_routes import _build_router

    config = SimpleNamespace(env=SimpleNamespace(**env), prefs=SimpleNamespace())

    def load_config_fn(_lib):
        return config

    router = _build_router(
        load_config_fn=load_config_fn,
        save_prefs_fn=lambda *a, **k: None,
        get_library_fn=lambda: "/tmp/lib",
        save_global_fn=lambda *a, **k: None,
        save_global_prefs_fn=lambda *a, **k: None,
    )
    app = FastAPI()
    app.include_router(router)

    def fake_check(base_url, api_key, expected_models=None):
        if raise_exc is not None:
            raise raise_exc
        return list(models_result or [])

    return TestClient(app, raise_server_exceptions=False), fake_check


ENV = {
    "OPENAI_BASE_URL": "http://localhost:1235/v1",
    "OPENAI_API_KEY": "stored-key",
    "TEXT_MODEL": "Qwen4-35B-A3B",
    "VISION_MODEL": "Qwen4-35B-A3B",
}


def test_test_connection_ok_uses_stored_key_when_blank():
    client, fake = _client(ENV, models_result=["Qwen4-35B-A3B"])
    with mock.patch("cutfinder.adapters.openai_check.check_openai_compat", side_effect=fake) as m:
        r = client.post("/api/settings/openai/test", json={})
    assert r.status_code == 200
    body = r.json()
    assert body["ok"] is True
    assert body["missing"] == []
    # blank key in body → falls back to stored key
    assert m.call_args.args[1] == "stored-key"


def test_test_connection_reports_missing_model():
    # Both model fields default to the same multimodal model — a server
    # without it must report the name once, not twice.
    client, fake = _client(ENV, models_result=[])
    with mock.patch("cutfinder.adapters.openai_check.check_openai_compat", side_effect=fake):
        r = client.post("/api/settings/openai/test", json={})
    body = r.json()
    assert body["ok"] is True
    assert body["missing"] == ["Qwen4-35B-A3B"]


def test_test_connection_surfaces_auth_error():
    client, fake = _client(ENV, raise_exc=RuntimeError("OpenAI-compatible server returned HTTP 401: Invalid API key"))
    with mock.patch("cutfinder.adapters.openai_check.check_openai_compat", side_effect=fake):
        r = client.post("/api/settings/openai/test", json={})
    assert r.status_code == 200
    body = r.json()
    assert body["ok"] is False
    assert "Invalid API key" in body["error"]


def test_test_connection_empty_key_short_circuits():
    env = {**ENV, "OPENAI_API_KEY": ""}
    client, fake = _client(env)
    with mock.patch("cutfinder.adapters.openai_check.check_openai_compat", side_effect=fake) as m:
        r = client.post("/api/settings/openai/test", json={"OPENAI_API_KEY": ""})
    body = r.json()
    assert body["ok"] is False
    m.assert_not_called()  # never call check_openai_compat with empty key (it sys.exit)


def test_models_status_reports_ready_size_and_link(tmp_path):
    client, _ = _client(ENV)
    asr = tmp_path / "qwen" / "Qwen3-ASR-1.7B-8bit"
    asr.mkdir(parents=True)
    (asr / "w.safetensors").write_bytes(b"x" * 10)
    r = client.get("/api/models/status", params={
        "dir": str(tmp_path),
        "qwen_asr": "https://huggingface.co/mlx-community/Qwen3-ASR-1.7B-8bit/tree/main",
        "whisper": "mlx-community/whisper-large-v3-mlx",
    })
    assert r.status_code == 200
    body = r.json()
    assert body["exists"] is True and body["free_bytes"] > 0
    a = body["models"]["qwen_asr"]
    assert a["ready"] is True and a["size_bytes"] == 10
    assert a["url"] == "https://huggingface.co/mlx-community/Qwen3-ASR-1.7B-8bit"
    assert body["models"]["whisper"]["ready"] is False
    assert "qwen_aligner" not in body["models"]


def test_models_status_free_space_for_missing_dir(tmp_path):
    client, _ = _client(ENV)
    r = client.get("/api/models/status", params={"dir": str(tmp_path / "not" / "yet")})
    assert r.status_code == 200
    assert r.json()["exists"] is False and r.json()["free_bytes"] > 0
