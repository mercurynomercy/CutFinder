"""Routes for the sound library page: browse, add, cut up a collection, change and delete."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any, Literal

from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel, Field

from cutfinder.domain.models import SoundDef
from cutfinder.ports.sounds import SoundUnusable
from cutfinder.sounds.library import PICTURE, POSTER


class SoundFile(BaseModel):
    path: str


class SoundChange(BaseModel):
    """Only the fields sent are changed."""

    name: str | None = Field(None, min_length=1)
    aliases: list[str] | None = None
    scenes: list[str] | None = None
    kind: Literal["card", "reaction"] | None = None
    enabled: bool | None = None


class KeptPieces(BaseModel):
    names: dict[str, str]            # key of the piece → its name


def _build_router(ctx: Any) -> Any:
    """Construct the sounds ``APIRouter`` reading the service from *ctx*."""
    from fastapi import APIRouter, HTTPException

    router = APIRouter(prefix="/api/sounds", tags=["Sounds"])

    def _service() -> Any:
        if getattr(ctx, "sounds", None) is None:
            raise HTTPException(status_code=503, detail="Sounds not available")
        return ctx.sounds

    def _dict(sound: SoundDef) -> dict[str, Any]:
        library = ctx.sounds.library
        paths = {key: library.file(sound, name) for key, name in (("picture", PICTURE), ("poster", POSTER))}
        return {**sound.model_dump(), "file": str(library.file(sound)),
                **{key: str(path) if path else None for key, path in paths.items()}}

    async def _try(work: Callable[[Path], Any], path: str) -> Any:
        """*work* on a file, away from the event loop; 422 says why the file is no good."""
        try:
            return await run_in_threadpool(work, Path(path))
        except SoundUnusable as exc:
            raise HTTPException(status_code=422, detail=ctx.sounds.explain(exc)) from exc

    @router.get("")
    def list_sounds() -> dict[str, Any]:
        library = _service().library
        return {"dir": str(library.root), "sounds": [_dict(s) for s in library.load()]}

    @router.post("")
    async def add_sound(body: SoundFile) -> dict[str, Any]:
        """Copy one audio or video file into the library."""
        return _dict(await _try(_service().add, body.path))

    @router.post("/split")
    async def split_collection(body: SoundFile) -> dict[str, Any]:
        """Cut a file with several sounds; they wait until ``/keep`` says which to take."""
        pieces = await _try(_service().split, body.path)
        return {"pieces": [{**vars(p), "file": str(p.file)} for p in pieces]}

    @router.post("/keep")
    async def keep_pieces(body: KeptPieces) -> dict[str, Any]:
        kept = await run_in_threadpool(_service().keep, body.names)
        return {"sounds": [_dict(s) for s in kept]}

    @router.put("/{sound_id}")
    def change_sound(sound_id: str, body: SoundChange) -> dict[str, Any]:
        library = _service().library
        fields = body.model_dump(exclude_none=True)
        try:
            if "kind" in fields and library.get(sound_id).kind == "sound":
                raise HTTPException(status_code=422, detail="This sound has no picture")
            return _dict(library.change(sound_id, **fields))
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="Sound not found") from exc

    @router.delete("/{sound_id}")
    def delete_sound(sound_id: str) -> dict[str, Any]:
        """Delete a sound; 409 when a Final Cut Pro project uses it."""
        try:
            _service().library.delete(sound_id)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="Sound not found") from exc
        except SoundUnusable as exc:
            raise HTTPException(status_code=409, detail=ctx.sounds.explain(exc)) from exc
        return {"deleted": sound_id}

    return router


__all__: list[str] = []
