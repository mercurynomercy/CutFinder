"""Routes for the rough-cut director agent (§3.15).

Thin layer: validate → call the session store / worker → serialize. The
heavy lifting (tool loop, plan building, persistence) lives in the cutplan
service + director, reached via the worker queue.
"""

from __future__ import annotations

import json as _json
from collections.abc import Sequence
from datetime import datetime
from pathlib import Path
from typing import Any

from fastapi import Request, Response  # module-level: FastAPI resolves annotations via globalns
from fastapi.concurrency import run_in_threadpool

from cutfinder.cutplan.fcpxml import EffectClip


def _build_router(ctx: Any) -> Any:
    """Construct the rough-cut ``APIRouter`` reading adapters from *ctx*."""
    from fastapi import APIRouter, HTTPException

    from cutfinder.cutplan.format import to_shotlist_markdown
    from cutfinder.domain.models import ChatMessage, CutPlan, RoughCutRequest

    router = APIRouter(prefix="/api/cut", tags=["RoughCut"])

    def _store() -> Any:
        if getattr(ctx, "cut_store", None) is None:
            raise HTTPException(status_code=503, detail="Rough-cut sessions not available")
        return ctx.cut_store

    def _session_dict(s: Any) -> dict[str, Any]:
        pending = getattr(s, "pending", None)
        return {
            "id": s.id, "title": s.title, "status": s.status,
            "progress": getattr(s, "progress", ""),
            "day_index": getattr(s, "day_index", None),
            "day_total": getattr(s, "day_total", None),
            "pending": (
                {
                    "kind": pending.kind, "question": pending.question,
                    "options": list(pending.options),
                    "fields": [f.model_dump() for f in pending.fields],
                }
                if pending is not None else None
            ),
            "created_at": s.created_at, "updated_at": s.updated_at,
        }

    def _plan_dict(plan: CutPlan) -> dict[str, Any]:
        data = plan.model_dump()
        data["markdown"] = to_shotlist_markdown(plan)
        return data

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
            {"role": m.role, "content": m.content, "created_at": m.created_at, "queued": m.queued}
            for m in store.get_messages(session_id)
            if m.role in ("user", "assistant")
        ]
        plan = store.get_latest_plan(session_id)
        return {
            "session": _session_dict(session),
            "messages": messages,
            "plan": _plan_dict(plan) if plan is not None else None,
            "events": [e.model_dump() for e in store.get_events(session_id, after=events_after)],
        }

    @router.delete("/sessions/{session_id}")
    async def delete_session(session_id: int) -> dict[str, Any]:
        store = _store()
        if store.get_session(session_id) is None:
            raise HTTPException(status_code=404, detail="Session not found")
        store.delete_session(session_id)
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
        store.append_message(session_id, ChatMessage(role="user", content=body.text, queued=True))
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

    # ── Final Cut Pro export ─────────────────────────────────────

    @router.get("/sessions/{session_id}/fcpxml")
    async def get_fcpxml(session_id: int) -> Response:
        store = _store()
        session = store.get_session(session_id)
        if session is None:
            raise HTTPException(status_code=404, detail="Session not found")
        plan = store.get_latest_plan(session_id)
        if plan is None or not plan.shots:
            raise HTTPException(status_code=404, detail="No shot list to export yet")
        stamp = datetime.now().strftime("%Y-%m-%d %H.%M.%S")
        project = f"{session.title or '粗剪'} {stamp}"
        service = getattr(ctx, "effects", None)
        effects = service.for_export(session_id, plan)[0] if service is not None else []
        xml = await run_in_threadpool(_export_fcpxml, plan, project, effects)
        if service is not None and effects:
            await run_in_threadpool(service.mark_exported, effects)
        return Response(content=xml, media_type="application/xml")

    @router.get("/sessions/{session_id}/effects")
    async def get_effects(session_id: int) -> dict[str, Any]:
        """The effects the export carries, and notes about what it has to leave out."""
        store = _store()
        if store.get_session(session_id) is None:
            raise HTTPException(status_code=404, detail="Session not found")
        plan = store.get_latest_plan(session_id)
        service = getattr(ctx, "effects", None)
        if service is None or plan is None:
            return {"count": 0, "notes": [], "items": []}
        effects, notes = service.for_export(session_id, plan)
        return {"count": len(effects), "notes": notes, "items": service.applied(session_id, plan)}

    @router.delete("/sessions/{session_id}/effects/{key}")
    def delete_effect(session_id: int, key: str) -> dict[str, Any]:
        """Delete one effect; none is picked for that moment again."""
        session = _store().get_session(session_id)
        if session is None:
            raise HTTPException(status_code=404, detail="Session not found")
        if session.status == "running":
            raise HTTPException(status_code=409, detail="The rough cut is still being generated")
        service = getattr(ctx, "effects", None)
        if service is None:
            raise HTTPException(status_code=503, detail="Effects not available")
        try:
            service.remove(session_id, key)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="Effect not found") from exc
        return {"status": "ok", "key": key}

    return router


def _export_fcpxml(plan: Any, project_name: str, effects: Sequence[EffectClip] = ()) -> str:
    """Probe every file the plan and its *effects* reference (read-only) and render the FCPXML."""
    from fastapi import HTTPException

    from cutfinder.adapters.ffmpeg_probe import FfmpegProbe
    from cutfinder.adapters.pillow_image import image_size
    from cutfinder.cutplan.fcpxml import AudioInfo, MediaInfo, build_fcpxml, parse_audio_probe, parse_probe

    missing = sorted({
        s.clip_path or f"clip #{s.clip_id}"
        for s in plan.shots
        if not (s.clip_path and Path(s.clip_path).is_absolute() and Path(s.clip_path).is_file())
    })
    if missing:
        raise HTTPException(status_code=409, detail="找不到这些素材文件，未导出：\n" + "\n".join(missing))

    probe = FfmpegProbe()
    media: dict[str, MediaInfo] = {}
    for shot in plan.shots:
        path = shot.clip_path
        if path in media:
            continue
        try:
            if shot.roll == "photo":
                media[path] = MediaInfo(*image_size(Path(path)))
            else:
                media[path] = parse_probe(probe.probe_json(Path(path)))
        except Exception as exc:  # noqa: BLE001 — name the file that can't be read
            raise HTTPException(status_code=422, detail=f"无法读取素材信息：{path}（{exc}）") from exc
    sounds: dict[str, AudioInfo] = {}
    try:
        for effect in effects:
            path = effect.overlay
            media[path] = parse_probe(probe.probe_json(Path(path)))
            for path, _, _ in effect.sounds:
                if path not in sounds:
                    sounds[path] = parse_audio_probe(probe.probe_json(Path(path)))
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=422, detail=f"无法读取特效文件：{path}（{exc}）") from exc
    return build_fcpxml(plan, media, project_name, effects, sounds)


__all__: list[str] = []
