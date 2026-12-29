"""FastAPI application factory and dependency-injection assembly.

The active library can be (re)bound at runtime via ``POST /api/library`` — so
instead of capturing adapters in route closures, all routers read them from a
mutable :class:`LibraryContext`. The chosen library is persisted so it survives
a restart.

When no library is bound, catalog/analysis routes return 503 and the settings
route returns 404; the library-setup route (``/api/library``) is always
available.
"""

from __future__ import annotations

import logging
import os
from pathlib import Path
from typing import TYPE_CHECKING, Any, Optional, Union

from cutfinder.adapters.assistant_memory import AssistantMemory

if TYPE_CHECKING:
    from fastapi import FastAPI

logger = logging.getLogger(__name__)

# Logs per-clip pipeline steps so the UI log viewer shows processing progress.
_progress_logger = logging.getLogger("cutfinder.pipeline.progress")


def _log_progress_event(evt: Any) -> None:
    """Orchestrator ``progress_callback`` that logs each pipeline step.

    ``evt`` is a ``ProgressEvent`` (step / ok / detail).  Detail is only
    attached for the informative steps (VAD classification, copy destination)
    and for failures, to keep the log readable.
    """
    step = getattr(evt, "step", "") or "?"
    detail = getattr(evt, "detail", None)
    if getattr(evt, "ok", True):
        extra = f" — {detail}" if detail and step in ("vad", "copy", "keyframes") else ""
        _progress_logger.info("  · %s%s", step, extra)
    else:
        _progress_logger.warning("  · %s failed%s", step, f" — {detail}" if detail else "")


# Where the chosen library path is persisted (so it survives a restart).
_ACTIVE_LIBRARY_FILE = Path.home() / ".cutfinder" / "active_library"


class LibraryContext:
    """Mutable holder for the adapters bound to the active library.

    Routers read these attributes per request, so rebinding the library at
    runtime takes effect immediately without re-mounting routes.
    """

    def __init__(self) -> None:
        self.library_path: Optional[str] = None
        self.repository: Any = None
        self.orchestrator: Any = None
        self.worker_queue: Any = None
        self.cut_store: Any = None  # rough-cut director sessions (§3.15)
        self.effects: Any = None  # comic effects of the rough cuts
        self.unused: Any = None  # the narration the rough cuts left out
        self.sounds: Any = None  # the user's own sounds
        self.fcp: Any = None  # reads Final Cut Pro libraries
        # What the user asked the assistant to remember; the same for every library.
        self.memory: Any = AssistantMemory(
            Path.home() / "Library" / "Application Support" / "CutFinder" / "assistant-memory.json")

    @property
    def thumbnail_root(self) -> Optional[str]:
        return self.library_path


def _persist_library(library_path: str) -> None:
    """Remember *library_path* as the active library across restarts."""
    try:
        _ACTIVE_LIBRARY_FILE.parent.mkdir(parents=True, exist_ok=True)
        _ACTIVE_LIBRARY_FILE.write_text(library_path, encoding="utf-8")
    except OSError as exc:  # non-fatal — runtime binding still works
        logger.warning("Could not persist active library: %s", exc)


def _load_persisted_library() -> Optional[str]:
    """Return the persisted active library path, if any."""
    try:
        if _ACTIVE_LIBRARY_FILE.is_file():
            text = _ACTIVE_LIBRARY_FILE.read_text(encoding="utf-8").strip()
            return text or None
    except OSError:
        pass
    return None


def _build_into(ctx: LibraryContext, library_path: Union[str, Path]) -> None:
    """Build the repository + orchestrator + worker for *library_path* into ctx.

    Synchronous: the worker queue is created but not started (the caller starts
    it — either the FastAPI startup event or :func:`rebind_library`).
    """
    # GC-safety: cancel any still-running worker from a previous bind / reload.
    # Uses close() (sync, non-draining) because we are already inside a request
    # context where stop() has been awaited — this is the final cleanup guard.
    if ctx.worker_queue is not None:
        ctx.worker_queue.close()

    lib_dir = Path(str(library_path)).resolve()
    cutfinder_dir = lib_dir / ".cutfinder"
    cutfinder_dir.mkdir(parents=True, exist_ok=True)

    from cutfinder.config import (
        AppConfig,
        Prefs,
        load_config,
        resolve_env,
        save_prefs,
    )

    # Config — bootstrap default prefs on first run (load_config requires a
    # persisted library_path pref; default it to this directory). OpenAI-compatible
    # server creds may still be unset here — the user fills them in via the Settings UI.
    try:
        config = load_config(lib_dir)
    except ValueError as exc:
        if "library_path" in str(exc):
            config = AppConfig(env=resolve_env(), prefs=Prefs(library_path=str(lib_dir)))
            save_prefs(config.prefs, lib_dir)
        else:
            raise

    prefs = config.prefs

    from cutfinder.adapters.ffmpeg_media import (
        FfmpegFrameExtractor,
        FfmpegFrameSampler,
        FfmpegThumbnailMaker,
    )
    from cutfinder.adapters.openai_cover import OpenAICoverModel
    from cutfinder.adapters.pillow_cover import PillowCoverRenderer
    from cutfinder.adapters.vision_helper import SwiftVisionAnalyzer
    from cutfinder.pipeline.cover_generator import CoverGenerator
    from cutfinder.adapters.pillow_image import PillowImageProbe, PillowThumbnailMaker
    from cutfinder.adapters.demucs_separator import DemucsSeparator
    from cutfinder.adapters.ffmpeg_probe import FfmpegProbe
    from cutfinder.adapters.fs_library import FsLibraryWriter
    from cutfinder.adapters.mlx_whisper import MlxWhisperTranscriber
    from cutfinder.adapters.openai_text import OpenAITextSummarizer
    from cutfinder.adapters.openai_vision import OpenAIVisionTagger
    from cutfinder.adapters.silero_vad import SileroSpeechDetector
    from cutfinder.adapters.sqlite_repo import SqliteRepository, open_catalog
    from cutfinder.pipeline.orchestrator import Orchestrator
    from cutfinder.pipeline.subtitle_exporter import SubtitleExporter
    from cutfinder.pipeline.worker import WorkerQueue

    db_path = cutfinder_dir / "catalog.sqlite"
    conn = open_catalog(db_path)
    repository = SqliteRepository(conn)

    # The worker queue is in-memory: any job left running/queued when the app
    # last stopped can't resume on its own. Mark them 'paused' so the UI shows
    # a real state (resumable) instead of a phantom "scanning…" that never ends.
    n_paused = repository.reset_interrupted_jobs()
    if n_paused:
        logger.info("Marked %d interrupted job(s) as paused at bind", n_paused)

    # The model is downloaded into <repo>/models/whisper/ on first use and
    # loaded offline thereafter (see MlxWhisperTranscriber._resolve_model_path).
    whisper_model = prefs.whisper_model

    # One shared Demucs separator (lazy-loads the model, so construction is
    # cheap). Subtitle export always separates; the A-roll pipeline only when
    # the vocal_separation pref is on.
    vocal_separator = DemucsSeparator()

    # Speech engine: "whisper" (mlx-whisper) or "qwen" (local Qwen3-ASR +
    # ForcedAligner). The choice governs all A-roll speech work — catalog
    # transcription, keyframe reasoning (via the stored transcript), and
    # subtitle export — so build one factory and reuse it for both consumers.
    use_qwen = prefs.transcription_engine == "qwen"

    def _make_transcriber(separator: Any | None, *, segment: bool = True) -> Any:
        if use_qwen:
            from cutfinder.adapters.llm_segmenter import OpenAICueSegmenter
            from cutfinder.adapters.qwen_transcriber import QwenTranscriber

            return QwenTranscriber(
                asr_model=prefs.qwen_asr_model,
                aligner_model=prefs.qwen_aligner_model,
                language=prefs.output_language,
                separator=separator,
                vad_threshold=prefs.vad_threshold,
                max_chunk_s=prefs.qwen_max_chunk_s,
                segmenter=(
                    OpenAICueSegmenter(config)
                    if segment and config.env.OPENAI_BASE_URL.strip()
                    else None
                ),
            )
        return MlxWhisperTranscriber(model=whisper_model, separator=separator)

    orchestrator = Orchestrator(
        probe=FfmpegProbe(),
        thumbnail_maker=FfmpegThumbnailMaker(),
        frame_extractor=FfmpegFrameExtractor(default_count=prefs.broll_frame_count),
        speech_detector=SileroSpeechDetector(threshold=prefs.vad_threshold),
        transcriber=_make_transcriber(
            vocal_separator if prefs.vocal_separation else None
        ),
        summarizer=OpenAITextSummarizer(config),
        vision_tagger=OpenAIVisionTagger(config),
        repository=repository,
        library_writer=FsLibraryWriter(config),
        num_frames=prefs.broll_frame_count,
        thumbnail_dir=cutfinder_dir / "thumbnails",
        keyframe_dir=cutfinder_dir / "keyframes",
        keyframe_count=prefs.keyframe_count,
        image_probe=PillowImageProbe(),
        image_thumbnail_maker=PillowThumbnailMaker(),
        photo_extensions={e.lower() for e in prefs.photo_extensions},
    )

    # Surface each per-clip pipeline step (probe/thumbnail/vad/analysis/copy)
    # into the log buffer so the UI's log viewer shows processing progress, not
    # just the HTTP calls to the OpenAI-compatible server.
    orchestrator.progress_callback = _log_progress_event

    # Standalone subtitle export: re-transcribes a chosen video on its own
    # timeline (never reuses a stored transcript).
    subtitle_exporter = SubtitleExporter(
        probe=FfmpegProbe(),
        transcriber=_make_transcriber(vocal_separator),
    )

    # Collage cover generator: independent of the catalog; only needs plain
    # transcript text, so no vocal separation or subtitle line-breaking.
    cover_cache = Path.home() / "Library" / "Caches" / "CutFinder"
    cover_generator = CoverGenerator(
        sampler=FfmpegFrameSampler(),
        analyzer=SwiftVisionAnalyzer(cover_cache / "bin"),
        model=OpenAICoverModel(config),
        renderer=PillowCoverRenderer(),
        transcriber=_make_transcriber(None, segment=False),
        cache_dir=cover_cache / "covers",
        language=prefs.output_language,
        ui_language=prefs.ui_language,
    )

    # Rough-cut director agent (§3.15): conversation store + tool-loop service.
    # Shares the catalog connection; reads the catalog read-only via the
    # retriever, and may live-inspect B-roll frames via the vision model.
    from cutfinder.adapters.broll_inspector import CatalogBrollInspector
    from cutfinder.adapters.effect_renderer import FfmpegEffectRenderer
    from cutfinder.adapters.fcp_library import FcpTool
    from cutfinder.adapters.openai_agent import OpenAIAgentClient
    from cutfinder.adapters.footage_lines import CatalogFootageLines
    from cutfinder.adapters.openai_assist import LLMAssistModel
    from cutfinder.adapters.openai_effects import LLMEffectPicker
    from cutfinder.adapters.sqlite_cutplan import SqliteCutSessionStore
    from cutfinder.adapters.sqlite_footage import CatalogFootageRetriever
    from cutfinder.cutplan.director import CutDirector
    from cutfinder.cutplan.prompts import message as cut_message
    from cutfinder.adapters.sound_cutter import FfmpegSoundCutter
    from cutfinder.effects.library import EffectLibrary
    from cutfinder.pipeline.assist_service import AssistService
    from cutfinder.pipeline.cut_export import CutExporter
    from cutfinder.pipeline.cutplan_service import CutPlanService
    from cutfinder.pipeline.effects_service import EffectsService
    from cutfinder.pipeline.sound_service import SoundService
    from cutfinder.pipeline.unused_service import UnusedService
    from cutfinder.sounds.library import SoundLibrary

    cut_store = SqliteCutSessionStore(conn)
    # Clear any rough-cut sessions left 'running' by a process that died mid-turn
    # so the UI doesn't spin on a turn that can no longer make progress.
    n_cut_paused = cut_store.reset_interrupted_sessions(
        note=cut_message("queued_dropped", prefs.ui_language),
    )
    if n_cut_paused:
        logger.info("Reset %d interrupted cut session(s) at bind", n_cut_paused)
    cut_retriever = CatalogFootageRetriever(repository)
    cut_director = CutDirector(
        OpenAIAgentClient(config),
        cut_retriever,
        CatalogBrollInspector(
            repository,
            FfmpegFrameExtractor(default_count=prefs.broll_frame_count),
            OpenAIVisionTagger(config, reply_tokens=prefs.cut_max_output_tokens),
            num_frames=prefs.broll_frame_count,
        ),
        mode=prefs.cut_director_mode,
        max_tool_rounds=prefs.cut_max_tool_rounds,
        vision_budget=prefs.cut_vision_budget,
        critic_enabled=prefs.cut_critic_enabled,
        lean_token_budget=prefs.cut_lean_token_budget,
        staged_token_budget=prefs.cut_staged_token_budget,
        ui_language=prefs.ui_language,
        habits=ctx.memory.lines,
    )
    # Comic effects: definitions live with the app, renders next to the footage.
    sound_library = SoundLibrary(Path.home() / "Library" / "Application Support" / "CutFinder" / "sounds")
    effects = EffectsService(
        cut_store,
        cut_retriever,
        EffectLibrary(Path.home() / "Library" / "Application Support" / "CutFinder" / "effects"),
        LLMEffectPicker(
            OpenAIAgentClient(config),
            OpenAIAgentClient(config, model=config.env.VISION_MODEL.strip() or prefs.vision_model),
            prefs.ui_language,
            ctx.memory.lines,
        ),
        FfmpegEffectRenderer(SwiftVisionAnalyzer(cover_cache / "bin")),
        lib_dir,
        enabled=prefs.cut_effects_enabled,
        ui_language=prefs.ui_language,
        habits=ctx.memory.lines,
        own_sounds=sound_library,
    )
    sounds = SoundService(
        sound_library,
        FfmpegSoundCutter(SwiftVisionAnalyzer(cover_cache / "bin")), ui_language=prefs.ui_language)
    fcp = FcpTool(prefs.ui_language)
    unused = UnusedService(cut_store, cut_retriever, prefs.ui_language, OpenAIAgentClient(config))
    cutplan_service = CutPlanService(
        cut_store, cut_director, retriever=cut_retriever, llm=OpenAIAgentClient(config),
        ui_language=prefs.ui_language, effects=effects, exporter=CutExporter(cut_store, effects, fcp),
        memory=ctx.memory, unused=unused,
        assist=AssistService(
            cut_store, fcp, effects,
            LLMAssistModel(
                OpenAIAgentClient(config),
                OpenAIAgentClient(config, model=config.env.VISION_MODEL.strip() or prefs.vision_model),
                prefs.ui_language,
                ctx.memory.lines,
            ),
            CatalogFootageLines(repository, _make_transcriber(None, segment=False),
                                SileroSpeechDetector(threshold=prefs.vad_threshold)),
            sound_library,
            ui_language=prefs.ui_language,
        ),
    )

    # When the work queue drains, unload the in-process models (whisper +
    # demucs) so they stop occupying RAM while idle. They reload lazily on
    # the next job. (Models served by the OpenAI-compatible server are managed by it.)
    def _release_idle_models() -> None:
        if use_qwen:
            from cutfinder.adapters.qwen_transcriber import QwenTranscriber

            QwenTranscriber.unload_cache()
        else:
            MlxWhisperTranscriber.unload_cache()
        vocal_separator.unload()

    worker_queue = WorkerQueue(
        orchestrator=orchestrator, repository=repository,
        keyframe_auto=prefs.keyframe_auto,
        subtitle_exporter=subtitle_exporter,
        cutplan_service=cutplan_service,
        cover_generator=cover_generator,
        on_idle=_release_idle_models,
    )

    ctx.library_path = str(lib_dir)
    ctx.repository = repository
    ctx.orchestrator = orchestrator
    ctx.worker_queue = worker_queue
    ctx.cut_store = cut_store
    ctx.effects = effects
    ctx.unused = unused
    ctx.sounds = sounds
    ctx.fcp = fcp
    ctx.prefs = config.prefs  # per-library prefs (incl. ui_language) for route access


async def rebind_library(ctx: LibraryContext, library_path: Union[str, Path]) -> None:
    """Rebind the active library at runtime: stop old worker, build, start new."""
    old_worker = ctx.worker_queue
    if old_worker is not None:
        # Time-box the graceful stop: if the worker is blocked on a long /
        # hung job (e.g. a cutplan turn against the OpenAI-compatible server), draining it could take forever
        # and would hang the settings-save PUT that triggered this rebind. Fall
        # back to a cancel so the rebind always completes.
        import asyncio as _asyncio

        try:
            await _asyncio.wait_for(old_worker.stop(), timeout=5.0)
        except _asyncio.TimeoutError:
            logger.warning("Worker stop timed out on rebind; cancelling it")
            old_worker.close()
        except Exception as exc:  # noqa: BLE001 — best-effort teardown
            logger.warning("Error stopping previous worker on rebind: %s", exc)
            old_worker.close()

    _build_into(ctx, library_path)
    await ctx.worker_queue.start()
    if ctx.library_path:
        _persist_library(ctx.library_path)


def create_app(
    library_path: Optional[Union[str, Path]] = None,
) -> "FastAPI":
    """Build and return the FastAPI application with all routers mounted.

    The initial library comes from (in order) the ``library_path`` argument, the
    ``CUTFINDER_LIBRARY`` env var, or the persisted active-library file. When
    none is found the app starts with no library bound (set one via the UI →
    ``POST /api/library``).
    """
    from fastapi import FastAPI

    app = FastAPI(title="CutFinder", version="0.1.0")
    ctx = LibraryContext()
    app.state.library_context = ctx

    # Capture backend logs into an in-memory ring buffer so the UI can show them
    # (GET /api/logs) without the user tailing the terminal.
    from cutfinder.logbuffer import install_log_buffer
    install_log_buffer()

    initial = (
        str(library_path).strip()
        if library_path is not None and str(library_path).strip()
        else (os.environ.get("CUTFINDER_LIBRARY") or _load_persisted_library())
    )
    if initial:
        # Never let a bad/persisted library crash startup — fall back to "no
        # library bound" and let the user re-bind via POST /api/library.
        try:
            _build_into(ctx, initial)
        except Exception as exc:  # noqa: BLE001
            logger.warning("Could not bind initial library %r: %s", initial, exc)

    # ── Routers ─────────────────────────────────────────────────────
    from cutfinder.api.cut_routes import _build_router as cut_router
    from cutfinder.api.effect_routes import _build_router as effect_router
    from cutfinder.api.sound_routes import _build_router as sound_router
    from cutfinder.api.fcp_routes import _build_router as fcp_router
    from cutfinder.api.library_routes import _build_router as library_router
    from cutfinder.api.memory_routes import _build_router as memory_router
    from cutfinder.api.routes import _build_router as main_router
    from cutfinder.api.settings_routes import _build_router as settings_router
    from cutfinder.config import (
        load_config,
        save_global_prefs,
        save_global_settings,
        save_prefs,
    )

    async def _reload_current_library() -> None:
        """Rebuild adapters for the active library so saved settings apply live."""
        if ctx.library_path:
            await rebind_library(ctx, ctx.library_path)

    app.include_router(main_router(ctx))
    app.include_router(memory_router(ctx))
    app.include_router(
        settings_router(
            load_config,
            save_prefs,
            lambda: ctx.library_path,
            save_global_settings,
            save_global_prefs,
            _reload_current_library,
        )
    )
    app.include_router(library_router(ctx, rebind_library))
    app.include_router(cut_router(ctx))
    app.include_router(effect_router(ctx))
    app.include_router(sound_router(ctx))
    app.include_router(fcp_router(ctx))

    # ── Startup / shutdown — start/stop the worker queue ────────────
    @app.on_event("startup")
    async def _startup() -> None:
        logger.info("_startup event fired, worker_queue=%s", ctx.worker_queue is not None)
        # Sweep any B-roll frame temp dirs left behind by a previous crash/kill.
        from cutfinder.adapters.ffmpeg_media import purge_stale_frame_dirs
        n = purge_stale_frame_dirs()
        if n:
            logger.info("Purged %d stale frame temp dir(s) at startup", n)
        if ctx.worker_queue is not None:
            await ctx.worker_queue.start()

    @app.on_event("shutdown")
    async def _shutdown() -> None:
        if ctx.worker_queue is not None:
            await ctx.worker_queue.stop()

    return app


# ── Module-level ASGI app for `uvicorn cutfinder.api.app:app` ────────
app = create_app(os.environ.get("CUTFINDER_LIBRARY") or None)


# ── Public exports ──────────────────────────────────────────────────

__all__: list[str] = ["app", "create_app", "rebind_library", "LibraryContext"]
