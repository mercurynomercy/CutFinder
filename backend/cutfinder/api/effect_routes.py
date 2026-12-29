"""Routes for the effects library page: browse, switch on or off, make a missing preview."""

from __future__ import annotations

from typing import Any

from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel

from cutfinder.effects.catalog import TEMPLATES
from cutfinder.effects.library import LibraryEntry
from cutfinder.ports.effects import EffectUnavailable


class EffectSwitch(BaseModel):
    enabled: bool


def _entry_dict(entry: LibraryEntry) -> dict[str, Any]:
    effect, template = entry.effect, TEMPLATES[entry.effect.template]
    return {
        "id": effect.id, "name": effect.name, "source": entry.source, "category": template.category,
        "use_when": effect.use_when, "keywords": effect.keywords, "enabled": entry.enabled,
        "duration_s": template.dur_s, "single": bool(template.of),
        # What the picture must offer; the app words these.
        "limits": [*template.needs, *(["sdr"] if template.copies_picture else [])],
        "preview": str(entry.preview) if entry.preview else None,
        "poster": str(entry.poster) if entry.poster else None,
    }


def _build_router(ctx: Any) -> Any:
    """Construct the effects ``APIRouter`` reading the service from *ctx*."""
    from fastapi import APIRouter, HTTPException

    router = APIRouter(prefix="/api/effects", tags=["Effects"])

    def _service() -> Any:
        if getattr(ctx, "effects", None) is None:
            raise HTTPException(status_code=503, detail="Effects not available")
        return ctx.effects

    @router.get("")
    def list_effects() -> dict[str, Any]:
        """Every effect, the folder they live in, and whether effects are on at all."""
        service = _service()
        return {
            "dir": str(service.library.root), "enabled": service.enabled,
            "effects": [_entry_dict(entry) for entry in service.library.entries()],
        }

    @router.put("/{effect_id}")
    def switch_effect(effect_id: str, body: EffectSwitch) -> dict[str, Any]:
        """Switch one effect on or off for every rough cut and export."""
        try:
            _service().library.set_enabled(effect_id, body.enabled)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="Effect not found") from exc
        return {"id": effect_id, "enabled": body.enabled}

    @router.post("/{effect_id}/preview")
    async def make_preview(effect_id: str) -> dict[str, Any]:
        """Make the effect's preview when it has none; 409 says why that is not possible."""
        service = _service()
        try:
            await run_in_threadpool(service.make_preview, effect_id)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="Effect not found") from exc
        except EffectUnavailable as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        return next(_entry_dict(e) for e in service.library.entries() if e.effect.id == effect_id)

    return router


__all__: list[str] = []
