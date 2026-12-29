"""CutExporter — a session's rough cut as FCPXML, or straight into a Final Cut Pro library."""

from __future__ import annotations

import tempfile
import xml.etree.ElementTree as ET
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from fractions import Fraction
from pathlib import Path

from ..adapters.ffmpeg_probe import FfmpegProbe
from ..adapters.pillow_image import image_size
from ..cutplan.fcp_edit import lost
from ..cutplan.fcp_timeline import open_project
from ..cutplan.fcpxml import AudioInfo, EffectClip, MediaInfo, build_fcpxml, parse_audio_probe, parse_probe
from ..domain.models import CutPlan
from ..ports.cutplan import CutSessionStore
from ..ports.fcp import FcpError, FinalCut
from .effects_service import EffectsService


class ExportError(RuntimeError):
    """Nothing was exported; worded for the user, with the HTTP status it answers."""

    def __init__(self, status: int, detail: str) -> None:
        super().__init__(detail)
        self.status = status


@dataclass(frozen=True)
class SentCut:
    project: str
    effects: int
    notes: list[str]                 # what was left out before sending
    lost: list[str]                  # what Final Cut Pro did not take over


class CutExporter:
    def __init__(self, store: CutSessionStore, effects: EffectsService | None, fcp: FinalCut | None) -> None:
        self._store = store
        self._effects = effects
        self._fcp = fcp

    def send(self, session_id: int) -> SentCut:
        """Add the rough cut to the session's library as a new project and work on that from now on."""
        target = self._store.get_target(session_id)
        if target is None or not target.event:
            raise ExportError(409, "还没有选择 Final Cut Pro 资源库和事件。")
        if self._fcp is None:
            raise ExportError(503, "Final Cut Pro access not available")
        xml, effects, notes = self._build(session_id, target.event)
        document = ET.fromstring(xml.split("<!DOCTYPE fcpxml>\n", 1)[1])
        project = document.find("event/project")
        assert project is not None
        name = project.get("name", "")
        with tempfile.TemporaryDirectory(prefix="cutfinder-fcp-") as tmp:
            try:
                arrived = open_project(self._fcp.send(document, Path(target.library), Path(tmp)), target.event, name)
            except FcpError as exc:
                raise ExportError(409, str(exc)) from exc
        self._store.set_target(session_id, target.model_copy(update={"project": name}))
        sent = open_project(document, target.event, name)
        # Final Cut Pro moves connected clips by up to a frame when it first reads a cut.
        missing = lost(sent, arrived, Fraction(1)) if sent is not None and arrived is not None else []
        return SentCut(name, len(effects), notes, missing)

    def _build(self, session_id: int, event: str) -> tuple[str, list[EffectClip], list[str]]:
        session = self._store.get_session(session_id)
        if session is None:
            raise ExportError(404, "Session not found")
        plan = self._store.get_latest_plan(session_id)
        if plan is None or not plan.shots:
            raise ExportError(404, "No shot list to export yet")
        project = f"{session.title or '粗剪'} {datetime.now():%Y-%m-%d %H.%M.%S}"
        effects, notes = self._effects.for_export(session_id, plan) if self._effects is not None else ([], [])
        xml = render(plan, project, effects, event)
        if self._effects is not None and effects:
            self._effects.mark_exported(effects)
        return xml, effects, notes


def render(plan: CutPlan, project_name: str, effects: Sequence[EffectClip] = (), event: str = "CutFinder") -> str:
    """Probe every file the plan and its *effects* reference (read-only) and render the FCPXML."""
    missing = sorted({
        s.clip_path or s.clip_label or f"clip {s.clip_id}"
        for s in plan.shots
        if not (s.clip_path and Path(s.clip_path).is_absolute() and Path(s.clip_path).is_file())
    })
    if missing:
        raise ExportError(409, "找不到这些素材文件，未导出：\n" + "\n".join(missing))

    probe = FfmpegProbe()
    media: dict[str, MediaInfo] = {}
    for shot in plan.shots:
        path = shot.clip_path or ""
        if path in media:
            continue
        try:
            if shot.roll == "photo":
                media[path] = MediaInfo(*image_size(Path(path)))
            else:
                media[path] = parse_probe(probe.probe_json(Path(path)))
        except Exception as exc:  # noqa: BLE001 — name the file that can't be read
            raise ExportError(422, f"无法读取素材信息：{path}（{exc}）") from exc
    sounds: dict[str, AudioInfo] = {}
    try:
        for effect in effects:
            for path, _ in effect.layers:
                media[path] = parse_probe(probe.probe_json(Path(path)))
            for path, _, _ in effect.sounds:
                if path not in sounds:
                    sounds[path] = parse_audio_probe(probe.probe_json(Path(path)))
    except Exception as exc:  # noqa: BLE001
        raise ExportError(422, f"无法读取特效文件：{path}（{exc}）") from exc
    return build_fcpxml(plan, media, project_name, effects, sounds, event)
