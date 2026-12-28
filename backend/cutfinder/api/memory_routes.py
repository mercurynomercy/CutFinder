"""Routes for what the assistant remembers: list, add, change, delete."""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel


class MemoryText(BaseModel):
    text: str


def _build_router(ctx: Any) -> Any:
    from fastapi import APIRouter, HTTPException

    router = APIRouter(prefix="/api/assist/memory", tags=["Assistant"])

    @router.get("")
    def list_memory() -> dict[str, Any]:
        return {"entries": [e.model_dump() for e in ctx.memory.entries()]}

    @router.post("")
    def add_memory(body: MemoryText) -> dict[str, Any]:
        try:
            entry: dict[str, Any] = ctx.memory.add(body.text).model_dump()
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        return entry

    @router.put("/{entry_id}")
    def change_memory(entry_id: int, body: MemoryText) -> dict[str, Any]:
        try:
            entry: dict[str, Any] = ctx.memory.update(entry_id, body.text).model_dump()
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="Entry not found") from exc
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        return entry

    @router.delete("/{entry_id}")
    def delete_memory(entry_id: int) -> dict[str, Any]:
        try:
            ctx.memory.delete(entry_id)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="Entry not found") from exc
        return {"id": entry_id}

    return router


__all__: list[str] = []
