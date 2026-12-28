"""Settings route handlers for the CutFinder API.

GET /settings — read current configuration (env vars + prefs)
PUT  /settings   — partial update of user preferences

Delegates to :func:`cutfinder.config.load_config` and
:func:`cutfinder.config.save_prefs`.

Note: thumbnail serving was removed from this module because it had
broken ``repository`` references.  It is not part of the v1 scope anyway.

"""

from __future__ import annotations

import asyncio
import logging
import shutil
from pathlib import Path
from typing import Any

from fastapi import APIRouter, HTTPException

from cutfinder.config import (
    _GLOBAL_KEYS,
    _GLOBAL_PREF_KEYS,
    MODELS_DIR,
    Prefs,
    models_root,
    normalize_hf_repo,
)

logger = logging.getLogger(__name__)

# Sentinel returned by GET for a configured secret; PUT ignores it so the
# real key is never overwritten by the masked value the UI received.
_MASKED = "***MASKED***"


def _build_router(
    load_config_fn: Any,  # config.load_config(library_path) -> AppConfig | None
    save_prefs_fn: Any,   # config.save_prefs(prefs, library_path) -> None
    get_library_fn: Any,  # callable that returns current library path or None
    save_global_fn: Any,  # config.save_global_settings(dict) -> None
    save_global_prefs_fn: Any,  # config.save_global_prefs(dict) -> None
    reload_fn: Any = None,  # async () -> None: rebuild adapters for current lib
) -> APIRouter:
    """Construct and return the settings ``APIRouter``."""

    router = APIRouter(prefix="/api", tags=["Settings"])

    @router.get("/settings", summary="Read current application settings")
    async def get_settings() -> dict[str, Any]:
        """Return current configuration as one unified ``prefs`` view.

        Per-library prefs and the machine-global keys (OpenAI-compatible
        endpoint/key, model names) are merged into a single object — there is
        no separate ``env`` grouping; both are stored in config.json (the env
        keys machine-globally, the prefs per library). The secret is masked.
        """
        library_path = get_library_fn()
        if not library_path:
            raise HTTPException(status_code=404, detail="No library configured")

        try:
            config = load_config_fn(library_path)
        except Exception as exc:  # noqa: BLE001 — return best-effort if config unreadable
            raise HTTPException(status_code=503, detail=f"Config error: {exc}") from exc

        # Merge machine-global keys into the prefs view; mask the secret key.
        prefs = {
            **config.prefs.model_dump(exclude={"cut_limits_default_off", "cut_input_default_off"}),
            "OPENAI_BASE_URL": config.env.OPENAI_BASE_URL,
            "OPENAI_API_KEY": _MASKED if config.env.OPENAI_API_KEY else "",
            "TEXT_MODEL": config.env.TEXT_MODEL,
            "VISION_MODEL": config.env.VISION_MODEL,
        }

        return {"prefs": prefs}

    @router.put("/settings", summary="Update user preferences")
    async def update_settings(
        body: dict[str, Any],
    ) -> dict[str, str]:
        """Apply a partial settings update.

        Per-library prefs are persisted via :func:`cutfinder.config.save_prefs`;
        machine-global keys (OpenAI-compatible endpoint/key, model names) are
        persisted via :func:`cutfinder.config.save_global_settings` so they
        apply across all libraries. Only fields present in the request body
        are touched. A masked ``OPENAI_API_KEY`` is ignored so the stored
        secret is never clobbered.
        """
        library_path = get_library_fn()
        if not library_path:
            raise HTTPException(status_code=404, detail="No library configured")

        # Persist machine-global env keys first (independent of prefs).
        global_updates = {
            k: v
            for k, v in body.items()
            if k in _GLOBAL_KEYS and not (k == "OPENAI_API_KEY" and v == _MASKED)
        }
        if global_updates:
            try:
                save_global_fn(global_updates)
            except Exception as exc:  # noqa: BLE001
                raise HTTPException(status_code=503, detail=f"Save error: {exc}") from exc

        # Machine-global typed prefs (whisper model + toggles): one value for all
        # libraries, persisted to the global store. They still flow through the
        # per-library save below (harmless — load_config overlays the global
        # value on top), but the global store is authoritative.
        global_pref_updates = {k: v for k, v in body.items() if k in _GLOBAL_PREF_KEYS}
        if global_pref_updates:
            try:
                save_global_prefs_fn(global_pref_updates)
            except Exception as exc:  # noqa: BLE001
                raise HTTPException(status_code=503, detail=f"Save error: {exc}") from exc

        # Load current prefs first
        try:
            config = load_config_fn(library_path)
        except Exception as exc:  # noqa: BLE001
            raise HTTPException(status_code=503, detail=f"Config error: {exc}") from exc

        # Apply only known prefs fields from the request body, then re-validate
        # through the Prefs model (enforces ranges, types, etc.).
        allowed = set(Prefs.model_fields)
        updates = {k: v for k, v in body.items() if k in allowed}
        merged = {**config.prefs.model_dump(), **updates}

        try:
            updated = Prefs(**merged)
        except Exception as exc:  # noqa: BLE001 — pydantic ValidationError
            raise HTTPException(status_code=422, detail=f"Invalid settings: {exc}") from exc

        # Persist into the active library directory.
        try:
            save_prefs_fn(updated, library_path)
        except Exception as exc:  # noqa: BLE001
            raise HTTPException(status_code=503, detail=f"Save error: {exc}") from exc

        # Rebuild the live pipeline so the new settings (models, language, VAD,
        # OpenAI-compatible endpoint/key, …) take effect without a restart. The values are
        # snapshotted into the adapters at build time, so a save alone is inert.
        # Best-effort: the settings are already persisted; a failed reload only
        # means a restart is needed for them to apply.
        if reload_fn is not None:
            try:
                await reload_fn()
            except Exception as exc:  # noqa: BLE001
                logger.warning("Settings saved but live reload failed: %s", exc)

        return {"status": "ok", "message": "Settings updated"}

    @router.post("/settings/openai/test", summary="Probe the OpenAI-compatible server connection")
    async def test_openai_connection(body: dict[str, Any]) -> dict[str, Any]:
        """Validate the OpenAI-compatible server's endpoint/key/models.

        Any body field left empty (or the masked key) falls back to the stored
        config, so this verifies either a just-typed key or the saved one.
        Always returns HTTP 200 — the outcome is in the body so the frontend can
        tell a bad key ({"ok": false}) apart from a route/server error.
        """
        from cutfinder.adapters.openai_check import check_openai_compat

        library_path = get_library_fn()
        if not library_path:
            raise HTTPException(status_code=404, detail="No library configured")
        try:
            config = load_config_fn(library_path)
        except Exception as exc:  # noqa: BLE001
            raise HTTPException(status_code=503, detail=f"Config error: {exc}") from exc

        def _pick(key: str, stored: str) -> str:
            v = body.get(key)
            if v is None or v == "" or v == _MASKED:
                return stored
            return str(v)

        base_url = _pick("OPENAI_BASE_URL", config.env.OPENAI_BASE_URL)
        api_key = _pick("OPENAI_API_KEY", config.env.OPENAI_API_KEY)
        text_model = _pick("TEXT_MODEL", config.env.TEXT_MODEL)
        vision_model = _pick("VISION_MODEL", config.env.VISION_MODEL)

        if not api_key:
            return {"ok": False, "error": "未配置 API 密钥"}
        if not base_url:
            return {"ok": False, "error": "未配置 Base URL"}

        try:
            models = await asyncio.to_thread(check_openai_compat, base_url, api_key)
        except Exception as exc:  # noqa: BLE001 — surface the server's error verbatim
            return {"ok": False, "error": str(exc)}

        # Dedupe: text_model and vision_model both default to one multimodal
        # model, so the same name would otherwise be listed twice when missing.
        expected = list(dict.fromkeys(m for m in (text_model, vision_model) if m))
        missing = [m for m in expected if m not in models]
        return {"ok": True, "models": models, "missing": missing}

    @router.get("/models/status", summary="Model folder + per-model download state")
    async def models_status(
        dir: str = "",  # noqa: A002 — query param name the UI sends
        whisper: str = "",
        qwen_asr: str = "",
        qwen_aligner: str = "",
    ) -> dict[str, Any]:
        """Describe the model folder and whether each speech model is on disk.

        ``dir`` previews an unsaved folder choice (blank = the saved one). Each
        model value may be an HF repo id, an HF link, or a local directory.
        """
        root = Path(dir).expanduser() if dir.strip() else models_root()
        return await asyncio.to_thread(
            _models_status,
            root,
            {"whisper": ("whisper", whisper), "qwen_asr": ("qwen", qwen_asr),
             "qwen_aligner": ("qwen", qwen_aligner)},
        )

    return router


def _dir_size(path: Path) -> int:
    return sum(f.stat().st_size for f in path.rglob("*") if f.is_file() and not f.is_symlink())


def _models_status(root: Path, models: dict[str, tuple[str, str]]) -> dict[str, Any]:
    probe = root
    while not probe.exists() and probe != probe.parent:
        probe = probe.parent  # free space of the volume the folder will live on
    out: dict[str, Any] = {
        "dir": str(root),
        "default_dir": str(MODELS_DIR),
        "exists": root.is_dir(),
        "free_bytes": shutil.disk_usage(probe).free,
        "models": {},
    }
    for key, (sub, raw) in models.items():
        if not raw.strip():
            continue
        repo = normalize_hf_repo(raw)
        local = Path(repo).expanduser()
        is_local = local.is_dir()
        path = local if is_local else root / sub / repo.split("/")[-1]
        ready = path.is_dir()
        out["models"][key] = {
            "repo": repo,
            "path": str(path),
            "local": is_local,
            "ready": ready,
            "size_bytes": _dir_size(path) if ready else 0,
            "url": None if is_local else f"https://huggingface.co/{repo}",
        }
    return out


# ── Public exports ────────────────────────────────────────────────

__all__: list[str] = []  # noqa: PLE0611 — module-level helper, no direct exports
