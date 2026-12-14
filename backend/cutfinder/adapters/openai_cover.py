"""OpenAICoverModel — frame rating and title writing via the OpenAI-compatible server."""

from __future__ import annotations

import base64
import io
import logging
from pathlib import Path
from typing import Any

from PIL import Image

from ..config import AppConfig
from ..domain.models import CoverTitle, FrameScore
from ..ports.cover import CoverModel, Progress
from ._jsonparse import parse_json_object
from .cover_prompts import (
    FIXED_SUBTITLE_EN,
    FIXED_SUBTITLE_ZH,
    FIXED_TITLE_EN,
    FIXED_TITLE_ZH,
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
_MAX_MATERIAL_CHARS = 9000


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

    def _complete(self, model: str, content: Any, temperature: float) -> dict[str, Any] | None:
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
                max_tokens=_MAX_TOKENS,
                temperature=temperature,
                extra_body={"chat_template_kwargs": {"enable_thinking": False}},
            )
        except APIConnectionError as e:
            raise RuntimeError(f"connection to the OpenAI-compatible server failed: {e}") from e
        except Exception as e:  # noqa: BLE001 — retried by the caller
            logger.warning("Cover model request failed: %s", e)
            return None
        return parse_json_object(response.choices[0].message.content)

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

    def write_titles(self, material: str, title: str, subtitle: str, count: int) -> list[CoverTitle]:
        en = self._config.prefs.output_language == "en"
        fixed = []
        if title:
            fixed.append((FIXED_TITLE_EN if en else FIXED_TITLE_ZH).format(value=title))
        if subtitle:
            fixed.append((FIXED_SUBTITLE_EN if en else FIXED_SUBTITLE_ZH).format(value=subtitle))
        prompt = (TITLE_PROMPT_EN if en else TITLE_PROMPT_ZH).format(
            count=count, fixed="\n".join(fixed), material=material[:_MAX_MATERIAL_CHARS],
        )
        for _ in range(_ATTEMPTS):
            data = self._complete(self._text_model, prompt, 0.7)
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
                return titles[:count]
        raise RuntimeError("title writer returned no valid result after retries")
