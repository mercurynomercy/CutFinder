"""OpenAICoverModel — frame rating and title writing via the OpenAI-compatible server."""

from __future__ import annotations

import base64
import io
import logging
from pathlib import Path
from typing import Any

from PIL import Image

from ..config import AppConfig
from ..domain.models import CoverScene, CoverTitle, FrameNote, FrameScore
from ..ports.cover import CoverModel, Progress
from ._jsonparse import parse_json_object
from .cover_prompts import (
    FIXED_SUBTITLE_EN,
    FIXED_SUBTITLE_ZH,
    FIXED_TITLE_EN,
    FIXED_TITLE_ZH,
    MATCH_PROMPT_EN,
    MATCH_PROMPT_ZH,
    SCORE_PROMPT_EN,
    SCORE_PROMPT_ZH,
    TITLE_PROMPT_EN,
    TITLE_PROMPT_ZH,
)

logger = logging.getLogger(__name__)

_REQUEST_TIMEOUT_S = 300.0
_BATCH = 4
_FRAME_WIDTH = 768
_ATTEMPTS = 3
# Reasoning models spend tokens before the JSON; keep the budget generous.
_MAX_TOKENS = 2500
_MATCH_LIMIT = 8


def _data_uri(path: Path) -> str:
    with Image.open(path) as im:
        small = im.convert("RGB")
    small.thumbnail((_FRAME_WIDTH, _FRAME_WIDTH))
    buf = io.BytesIO()
    small.save(buf, "JPEG", quality=80)
    return "data:image/jpeg;base64," + base64.b64encode(buf.getvalue()).decode("ascii")


def _number(value: Any, default: float = 0.0) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


class OpenAICoverModel(CoverModel):
    """Vision model rates frames; text model writes titles."""

    def __init__(self, config: AppConfig) -> None:
        self._config = config
        self._vision_model = config.env.VISION_MODEL.strip() or config.prefs.vision_model
        self._text_model = config.env.TEXT_MODEL.strip() or config.prefs.text_model

    def _complete(
        self, model: str, content: Any, temperature: float, max_tokens: int = _MAX_TOKENS,
    ) -> dict[str, Any] | None:
        """One chat completion parsed as a JSON object; ``None`` if unusable."""
        from openai import APIConnectionError, OpenAI

        client = OpenAI(
            base_url=self._config.env.OPENAI_BASE_URL,
            api_key=self._config.env.OPENAI_API_KEY,
            timeout=_REQUEST_TIMEOUT_S,
        )
        try:
            response = client.chat.completions.create(
                model=model,
                messages=[{"role": "user", "content": content}],
                max_tokens=max_tokens,
                temperature=temperature,
                extra_body={"chat_template_kwargs": {"enable_thinking": False}},
            )
        except APIConnectionError as e:
            raise RuntimeError(f"connection to the OpenAI-compatible server failed: {e}") from e
        except Exception as e:  # noqa: BLE001 — retried by the caller
            logger.warning("Cover model request failed: %s", e)
            return None
        choice = response.choices[0]
        data = parse_json_object(choice.message.content)
        if data is None:
            logger.warning(
                "Cover model reply was not usable JSON (finish_reason=%s, max_tokens=%d): %.200r",
                choice.finish_reason, max_tokens, choice.message.content,
            )
        return data

    def score_frames(
        self, frames: list[tuple[int, Path]], *, progress: Progress | None = None,
    ) -> list[FrameScore]:
        template = SCORE_PROMPT_EN if self._config.prefs.output_language == "en" else SCORE_PROMPT_ZH
        scores: list[FrameScore] = []
        for start in range(0, len(frames), _BATCH):
            batch = frames[start:start + _BATCH]
            content: list[dict[str, Any]] = [{"type": "text", "text": template.format(n=len(batch))}]
            for n, (_, path) in enumerate(batch, start=1):
                content.append({"type": "text", "text": f"#{n}"})
                content.append({"type": "image_url", "image_url": {"url": _data_uri(path)}})
            for _ in range(_ATTEMPTS):
                data = self._complete(self._vision_model, content, 0.2)
                rows = data.get("frames") if data else None
                if isinstance(rows, list):
                    scores.extend(self._parse_scores(rows, batch))
                    break
            else:
                logger.warning("Cover: gave up on frame batch at %d", start)
            if progress is not None:
                progress(min(1.0, (start + _BATCH) / len(frames)))
        return scores

    @staticmethod
    def _parse_scores(rows: list[Any], batch: list[tuple[int, Path]]) -> list[FrameScore]:
        out: dict[int, FrameScore] = {}
        for row in rows:
            if not isinstance(row, dict):
                continue
            n = int(_number(row.get("i")))
            if not 1 <= n <= len(batch):
                continue
            out[n] = FrameScore(
                frame=batch[n - 1][0],
                scenic=_number(row.get("scenic")),
                subject=_number(row.get("subject")),
                highlight=_number(row.get("highlight")),
                focus_x=min(1.0, max(0.0, _number(row.get("x"), 0.5))),
                desc=str(row.get("desc") or ""),
            )
        return list(out.values())

    @staticmethod
    def _describe(label: str, note: FrameNote) -> str:
        minutes, seconds = divmod(int(note.time_s), 60)
        line = f"{label} [{minutes}:{seconds:02d}] {note.desc or '-'}"
        return f"{line} | {note.speech}" if note.speech else line

    def _scene_text(self, n: int, scene: CoverScene, en: bool) -> str:
        names = ("Background", "Person", "Inset") if en else ("背景", "人物", "小图")
        lines = [f"Thumbnail {n}:" if en else f"封面 {n}：", "  " + self._describe(names[0], scene.background)]
        if scene.cutout is not None:
            lines.append("  " + self._describe(names[1], scene.cutout))
        lines += ["  " + self._describe(f"{names[2]}{k}", note) for k, note in enumerate(scene.insets, start=1)]
        return "\n".join(lines)

    def write_titles(
        self, scenes: list[CoverScene], title: str, subtitle: str, *, tokens_per_cover: int = 2000,
    ) -> list[CoverTitle]:
        en = self._config.prefs.output_language == "en"
        fixed = []
        if title:
            fixed.append((FIXED_TITLE_EN if en else FIXED_TITLE_ZH).format(value=title))
        if subtitle:
            fixed.append((FIXED_SUBTITLE_EN if en else FIXED_SUBTITLE_ZH).format(value=subtitle))
        prompt = (TITLE_PROMPT_EN if en else TITLE_PROMPT_ZH).format(
            count=len(scenes),
            fixed="\n".join(fixed),
            scenes="\n\n".join(self._scene_text(n, s, en) for n, s in enumerate(scenes, start=1)),
        )
        for _ in range(_ATTEMPTS):
            data = self._complete(
                self._text_model, prompt, 0.7, _MAX_TOKENS + tokens_per_cover * len(scenes),
            )
            rows = data.get("titles") if data else None
            if not isinstance(rows, list):
                continue
            titles = []
            for row in rows:
                if not isinstance(row, dict):
                    continue
                # What the user typed always wins over the model's echo of it.
                main = title or str(row.get("title") or "").strip()
                sub = subtitle or str(row.get("subtitle") or "").strip()
                if main and sub:
                    titles.append(CoverTitle(title=main, subtitle=sub))
            if titles:
                # Rows come back in thumbnail order; a short answer is cycled to cover them all.
                return [titles[n % len(titles)] for n in range(len(scenes))]
        raise RuntimeError("title writer returned no valid result after retries")

    def match_frames(self, title: str, subtitle: str, candidates: list[tuple[int, str]]) -> list[int]:
        """Best-effort: any failure just means "no preference"."""
        en = self._config.prefs.output_language == "en"
        prompt = (MATCH_PROMPT_EN if en else MATCH_PROMPT_ZH).format(
            title=title, subtitle=subtitle, limit=_MATCH_LIMIT,
            candidates="\n".join(f"{frame}: {desc}" for frame, desc in candidates),
        )
        try:
            data = self._complete(self._text_model, prompt, 0.0)
        except RuntimeError as e:
            logger.warning("Cover: could not match frames to the typed titles: %s", e)
            return []
        rows = data.get("frames") if data else None
        known = {frame for frame, _ in candidates}
        if not isinstance(rows, list):
            return []
        return [n for row in rows if (n := int(_number(row, -1))) in known][:_MATCH_LIMIT]
