"""Routes for the rough-cut director agent (§3.15).

Thin layer: validate → call the session store / worker → serialize. The
heavy lifting (tool loop, plan building, persistence) lives in the cutplan
service + director, reached via the worker queue.
"""

from __future__ import annotations

import base64
import hashlib
import io
import json as _json
import shutil
import tempfile
import uuid
from collections.abc import Callable
from pathlib import Path
from typing import Any, TypeVar

from fastapi import Request  # module-level: FastAPI resolves annotations via globalns
from fastapi.concurrency import run_in_threadpool

from cutfinder.adapters.cut_preview import render_join
from cutfinder.adapters.sqlite_footage import CatalogFootageRetriever
from cutfinder.domain.models import FcpTarget
from cutfinder.pipeline.cut_export import CutExporter, ExportError
from cutfinder.pipeline.unused_service import CannotAdd, UnusedService

_T = TypeVar("_T")


def _keep_pictures(folder: Path | None, images: list[str]) -> list[str]:
    """Store pictures of the chat as JPEGs next to the catalog → their paths."""
    from PIL import Image, ImageOps

    if not images:
        return []
    if folder is None:
        raise ValueError("no library")
    pictures = []
    for data in images:
        with Image.open(io.BytesIO(base64.b64decode(data, validate=True))) as im:
            picture = ImageOps.exif_transpose(im).convert("RGB")
        picture.thumbnail((1600, 1600))
        pictures.append(picture)
    folder.mkdir(parents=True, exist_ok=True)
    paths = []
    for picture in pictures:
        path = folder / f"{uuid.uuid4().hex}.jpg"
        picture.save(path, quality=88)
        paths.append(str(path))
    return paths


def _build_router(ctx: Any) -> Any:
    """Construct the rough-cut ``APIRouter`` reading adapters from *ctx*."""
    from fastapi import APIRouter, HTTPException

    from cutfinder.domain.models import ChatMessage, CutPlan, RoughCutRequest

    router = APIRouter(prefix="/api/cut", tags=["RoughCut"])

    def _store() -> Any:
        if getattr(ctx, "cut_store", None) is None:
            raise HTTPException(status_code=503, detail="Cut Assistance is not available")
        return ctx.cut_store

    def _pictures_dir(session_id: int) -> Path | None:
        library = getattr(ctx, "library_path", None)
        return Path(library) / ".cutfinder" / "chat-pictures" / str(session_id) if library else None

    def _session_dict(s: Any) -> dict[str, Any]:
        pending = getattr(s, "pending", None)
        return {
            "id": s.id, "title": s.title, "status": s.status,
            "progress": getattr(s, "progress", ""),
            "day_index": getattr(s, "day_index", None),
            "day_total": getattr(s, "day_total", None),
            "reasons_done": getattr(s, "reasons_done", None),
            "reasons_total": getattr(s, "reasons_total", None),
            "pending": (
                {
                    "kind": pending.kind, "question": pending.question,
                    "options": list(pending.options),
                    "fields": [f.model_dump() for f in pending.fields],
                    "edits": [e.model_dump() for e in pending.edits],
                }
                if pending is not None else None
            ),
            "created_at": s.created_at, "updated_at": s.updated_at,
        }

    def _unused() -> UnusedService:
        repository: Any = getattr(ctx, "repository", None)
        return getattr(ctx, "unused", None) or UnusedService(_store(), CatalogFootageRetriever(repository))

    def _plan_dict(plan: CutPlan) -> dict[str, Any]:
        return _unused().shown_plan(plan)

    def _exported(action: Callable[[CutExporter], _T]) -> _T:
        exporter = CutExporter(_store(), getattr(ctx, "effects", None), getattr(ctx, "fcp", None))
        try:
            return action(exporter)
        except ExportError as exc:
            raise HTTPException(status_code=exc.status, detail=str(exc)) from exc

    # ── sessions CRUD ────────────────────────────────────────────

    @router.post("/sessions")
    async def create_session(request: Request) -> dict[str, Any]:
        title = ""
        raw = await request.body()
        if raw and raw.strip():
            try:
                body = _json.loads(raw)
                if isinstance(body, dict):
                    title = str(body.get("title") or "")
            except _json.JSONDecodeError:
                pass
        return _session_dict(_store().create_session(title))

    @router.get("/sessions")
    async def list_sessions() -> dict[str, Any]:
        return {"sessions": [_session_dict(s) for s in _store().list_sessions()]}

    @router.get("/sessions/{session_id}")
    async def get_session(session_id: int, events_after: int = 0) -> dict[str, Any]:
        """Session + messages + latest plan + the generation trace.

        *events_after* lets a polling client fetch only trace events it hasn't
        seen (ids greater than the last one it has).
        """
        store = _store()
        session = store.get_session(session_id)
        if session is None:
            raise HTTPException(status_code=404, detail="Session not found")
        messages = [
            {"role": m.role, "content": m.content, "created_at": m.created_at, "queued": m.queued,
             "images": m.images}
            for m in store.get_messages(session_id)
            if m.role in ("user", "assistant")
        ]
        plan = store.get_latest_plan(session_id)
        target = store.get_target(session_id)
        unused = _unused()
        refs = unused.refs()
        return {
            "session": _session_dict(session),
            "target": target.model_dump(exclude={"known"}) if target is not None else None,
            "edits": [e.model_dump() for e in store.get_edits(session_id)],
            "messages": messages,
            "plan": _plan_dict(plan) if plan is not None else None,
            "events": [
                unused.shown_event(e.model_dump(), refs) for e in store.get_events(session_id, after=events_after)
            ],
        }

    @router.delete("/sessions/{session_id}")
    async def delete_session(session_id: int) -> dict[str, Any]:
        store = _store()
        if store.get_session(session_id) is None:
            raise HTTPException(status_code=404, detail="Session not found")
        store.delete_session(session_id)
        if folder := _pictures_dir(session_id):
            shutil.rmtree(folder, ignore_errors=True)
        return {"status": "ok", "session_id": session_id}

    # ── messages (enqueue a director turn) ───────────────────────

    @router.post("/sessions/{session_id}/messages")
    async def send_message(session_id: int, request: Request) -> dict[str, Any]:
        from pydantic import ValidationError

        from cutfinder.api.schemas import SendCutMessageRequest

        store = _store()
        if store.get_session(session_id) is None:
            raise HTTPException(status_code=404, detail="Session not found")
        if ctx.worker_queue is None:
            raise HTTPException(status_code=503, detail="Worker queue not available")

        try:
            raw = _json.loads(await request.body() or b"{}")
            body = SendCutMessageRequest(**raw)
        except (_json.JSONDecodeError, ValidationError, TypeError) as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

        req_obj: RoughCutRequest | None = None
        if body.request is not None:
            fields = {k: v for k, v in body.request.model_dump().items() if v is not None}
            req_obj = RoughCutRequest(**fields)

        # Persist the user message + mark the session running *now*, before the
        # job is enqueued — so it survives even if the worker is slow, queued, or
        # the process restarts before the turn finishes. It stays queued until
        # the service starts its turn.
        try:
            images = await run_in_threadpool(_keep_pictures, _pictures_dir(session_id), body.images)
        except (ValueError, OSError) as exc:
            raise HTTPException(status_code=422, detail=f"Not a usable picture: {exc}") from exc
        store.append_message(session_id, ChatMessage(role="user", content=body.text, queued=True, images=images))
        if req_obj is not None:
            import json as _j

            store.set_session_request(session_id, _j.dumps(req_obj.model_dump(), ensure_ascii=False))
        store.set_session_status(session_id, "running")

        job_id = await ctx.worker_queue.enqueue_cutplan(session_id, body.text, req_obj)
        return {"job_id": job_id, "session_id": session_id}

    # ── latest plan ──────────────────────────────────────────────

    @router.get("/sessions/{session_id}/plan")
    async def get_plan(session_id: int) -> dict[str, Any]:
        store = _store()
        if store.get_session(session_id) is None:
            raise HTTPException(status_code=404, detail="Session not found")
        plan = store.get_latest_plan(session_id)
        return {"plan": _plan_dict(plan) if plan is not None else None}

    # ── narration the rough cut left out ─────────────────

    @router.get("/sessions/{session_id}/unused")
    def unused_clips(session_id: int) -> dict[str, Any]:
        if _store().get_session(session_id) is None:
            raise HTTPException(status_code=404, detail="Session not found")
        return {"days": [d.model_dump() for d in _unused().days(session_id)]}

    @router.post("/sessions/{session_id}/unused/reasons")
    async def write_reasons(session_id: int) -> dict[str, Any]:
        """Have the missing reasons written; the session runs until that is done."""
        return await _run(session_id, "write_reasons")

    async def _run(session_id: int, action: str) -> dict[str, Any]:
        """Queue something about the rough cut that is not a message."""
        store = _store()
        session = store.get_session(session_id)
        if session is None or store.get_latest_plan(session_id) is None:
            raise HTTPException(status_code=404, detail="No rough cut")
        if session.status in ("running", "waiting_for_input"):
            raise HTTPException(status_code=409, detail="The session is busy")
        if ctx.worker_queue is None:
            raise HTTPException(status_code=503, detail="Worker queue not available")
        store.set_session_status(session_id, "running")
        job_id = await ctx.worker_queue.enqueue_cutplan(session_id, "", action=action)
        return {"job_id": job_id, "session_id": session_id}

    @router.put("/sessions/{session_id}/added/{clip_id}")
    def add_back(session_id: int, clip_id: int) -> dict[str, Any]:
        """Put a left-out clip into the rough cut at its shooting time."""
        return _set_added(session_id, clip_id, True)

    @router.delete("/sessions/{session_id}/added/{clip_id}")
    def take_out_again(session_id: int, clip_id: int) -> dict[str, Any]:
        return _set_added(session_id, clip_id, False)

    @router.post("/sessions/{session_id}/added/insert")
    async def insert_added(session_id: int) -> dict[str, Any]:
        """List where the clips added back go in the session's Final Cut Pro project, for the user to confirm."""
        target = _store().get_target(session_id)
        if target is None or not target.project:
            raise HTTPException(status_code=409, detail="No Final Cut Pro project chosen")
        return await _run(session_id, "insert_added")

    def _set_added(session_id: int, clip_id: int, on: bool) -> dict[str, Any]:
        try:
            return {"plan": _plan_dict(_unused().set_added(session_id, clip_id, on))}
        except CannotAdd as exc:
            raise HTTPException(status_code=exc.status, detail=str(exc)) from exc

    # ── Final Cut Pro ─────────────────────────────────────

    @router.put("/sessions/{session_id}/target")
    async def set_target(session_id: int, body: FcpTarget) -> dict[str, Any]:
        """Choose the library, event and (when there is one already) project this session works on."""
        store = _store()
        if store.get_session(session_id) is None:
            raise HTTPException(status_code=404, detail="Session not found")
        store.set_target(session_id, body)
        return body.model_dump(exclude={"known"})

    @router.post("/sessions/{session_id}/send")
    async def send_to_final_cut(session_id: int) -> dict[str, Any]:
        """Add the rough cut to the session's library as a new project, which the session then works on."""
        sent = await run_in_threadpool(_exported, lambda e: e.send(session_id))
        return {"project": sent.project, "effects": sent.effects, "notes": sent.notes, "lost": sent.lost}

    @router.post("/sessions/{session_id}/cuts/{number}/preview")
    async def preview_cut(session_id: int, number: int) -> dict[str, Any]:
        """A few seconds around one of the cuts waiting to be confirmed (counted from 0) → the file to play."""
        session = _store().get_session(session_id)
        edits = session.pending.edits if session is not None and session.pending is not None else []
        if not 0 <= number < len(edits):
            raise HTTPException(status_code=404, detail="No such cut")
        sides = edits[number].sides
        name = hashlib.sha1(repr(sides).encode()).hexdigest()[:16]
        out = Path(tempfile.gettempdir()) / "cutfinder-cuts" / f"{name}.mp4"
        if len(sides) != 2 or not all(Path(s.path).is_file() for s in sides):
            raise HTTPException(status_code=409, detail="The footage next to this cut is not available")
        if not out.is_file():
            try:
                await run_in_threadpool(render_join, sides, out)
            except RuntimeError as exc:
                raise HTTPException(status_code=500, detail=str(exc)) from exc
        return {"path": str(out)}

    return router


__all__: list[str] = []
