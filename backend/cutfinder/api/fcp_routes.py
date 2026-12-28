"""Routes for looking into Final Cut Pro libraries."""

from __future__ import annotations

import tempfile
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any

from pydantic import BaseModel

from cutfinder.cutplan.fcp_timeline import list_events, list_projects
from cutfinder.ports.fcp import FcpError


class LibraryRequest(BaseModel):
    library: str


def _build_router(ctx: Any) -> Any:
    """Construct the Final Cut Pro ``APIRouter`` reading the adapter from *ctx*."""
    from fastapi import APIRouter, HTTPException

    router = APIRouter(prefix="/api/fcp", tags=["FinalCut"])

    @router.post("/projects")
    def projects(body: LibraryRequest) -> dict[str, Any]:
        """The events and projects of a library, which may be open in Final Cut Pro."""
        if getattr(ctx, "fcp", None) is None:
            raise HTTPException(status_code=503, detail="Final Cut Pro access not available")
        with tempfile.TemporaryDirectory(prefix="cutfinder-fcp-") as tmp:
            try:
                root = ET.parse(ctx.fcp.export(Path(body.library).expanduser(), Path(tmp))).getroot()
            except FcpError as exc:
                raise HTTPException(status_code=409, detail=str(exc)) from exc
        return {
            "events": list_events(root),
            "projects": [{"event": p.event, "name": p.name, "modified": p.modified} for p in list_projects(root)],
        }

    return router


__all__: list[str] = []
