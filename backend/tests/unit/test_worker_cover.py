"""Cover jobs in the worker queue and their API routes."""

from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from cutfinder.domain.models import CoverItem, CoverRequest, CoverResult
from cutfinder.pipeline.worker import WorkerQueue
from tests.fakes import FakeCatalogRepository


class _Generator:
    def __init__(self, result: CoverResult | None) -> None:
        self._result = result

    def generate(self, req: CoverRequest, on_progress: Any = None) -> CoverResult:
        on_progress(0.4, "vision")
        if self._result is None:
            raise RuntimeError("boom")
        return self._result


async def _run(queue: WorkerQueue, repo: FakeCatalogRepository) -> int:
    await queue.start()
    job_id = await queue.enqueue_cover(CoverRequest(video_path="v.mp4"))
    while (job := repo.get_job(job_id)) is None or job.status not in ("done", "failed"):
        await asyncio.sleep(0.02)
    await queue.stop()
    return job_id


@pytest.mark.asyncio
async def test_cover_job_completes_and_stores_result() -> None:
    repo = FakeCatalogRepository()
    result = CoverResult(source_height=1080)
    queue = WorkerQueue(repository=repo, cover_generator=_Generator(result))

    job_id = await _run(queue, repo)

    job = repo.get_job(job_id)
    assert job is not None and (job.kind, job.status, job.done) == ("cover", "done", 100)
    assert queue.get_cover_result(job_id) == result
    assert queue.get_job_stage(job_id) is None


@pytest.mark.asyncio
async def test_cover_job_failure_is_recorded() -> None:
    repo = FakeCatalogRepository()
    queue = WorkerQueue(repository=repo, cover_generator=_Generator(None))

    job_id = await _run(queue, repo)

    job = repo.get_job(job_id)
    assert job is not None and job.status == "failed" and job.error == "boom"
    assert repo.get_failed_items(job_id) == []


def test_cover_routes(tmp_path: Path) -> None:
    from cutfinder.api.routes import _build_router

    cached = tmp_path / "c.jpg"
    cached.write_bytes(b"x")
    item = CoverItem(index=0, title="看海", preview_path=str(cached), files={"1280x720.jpg": str(cached)})
    queued: list[CoverRequest] = []

    async def enqueue_cover(req: CoverRequest) -> int:
        queued.append(req)
        return 4

    queue = SimpleNamespace(
        enqueue_cover=enqueue_cover, get_cover_result=lambda _: CoverResult(covers=[item], source_height=1080),
    )
    app = FastAPI()
    app.include_router(_build_router(SimpleNamespace(worker_queue=queue, repository=None, library_path=None)))
    client = TestClient(app)

    assert client.post("/api/covers", json={"video_path": str(cached), "count": 11}).status_code == 422
    assert client.post("/api/covers", json={"video_path": str(tmp_path / "missing")}).status_code == 422
    assert client.post("/api/covers", json={"video_path": str(cached)}).json() == {"job_id": 4}
    assert queued[0].count == 3

    out = tmp_path / "out"
    out.mkdir()
    resp = client.post("/api/covers/4/export", json={"out_dir": str(out)})
    assert resp.json() == {"files": [str(out / "封面-看海-1280x720.jpg")]}
