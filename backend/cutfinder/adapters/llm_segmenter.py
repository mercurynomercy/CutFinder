"""OpenAICueSegmenter — subtitle line-break selection via a local OpenAI-compatible server."""

from __future__ import annotations

import logging
import re

from ..config import AppConfig
from ..ports.speech import SegmenterUnavailable
from .text_prompts import SEGMENT_PROMPT_ZH
from ._reasoning import chat_limits, raise_if_effort_rejected

logger = logging.getLogger(__name__)

_REQUEST_TIMEOUT_S = 120.0


class OpenAICueSegmenter:
    """Ask the text model to insert ``|`` line breaks into a transcript window."""

    def __init__(self, config: AppConfig, model: str | None = None) -> None:
        self._config = config
        self._model = model or config.env.TEXT_MODEL.strip() or config.prefs.text_model

    def split(self, text: str) -> str | None:
        """Return *text* with ``|`` breaks, None on soft failure.

        Raises SegmenterUnavailable on connection error / timeout.
        """
        from openai import APIConnectionError, OpenAI

        client = OpenAI(
            base_url=self._config.env.OPENAI_BASE_URL,
            api_key=self._config.env.OPENAI_API_KEY,
            timeout=_REQUEST_TIMEOUT_S,
            max_retries=0,
        )
        # Thinking counts against max_tokens, so it must be off (or have room: a
        # chosen effort adds it). Qwen4 still thinks with enable_thinking=False and
        # cuts the reply short; its chat template also needs the effort "none".
        limits = chat_limits(self._config, max(512, 3 * len(text)))
        if "reasoning_effort" not in limits:
            limits["extra_body"]["chat_template_kwargs"]["reasoning_effort"] = "none"
        try:
            response = client.chat.completions.create(
                model=self._model,
                messages=[{"role": "user", "content": SEGMENT_PROMPT_ZH.format(text=text)}],
                temperature=0,
                **limits,
            )
        except APIConnectionError as exc:  # also covers APITimeoutError
            raise SegmenterUnavailable(str(exc)) from exc
        except Exception as exc:  # noqa: BLE001 - soft failure, caller falls back to rules
            raise_if_effort_rejected(exc, self._config)
            logger.warning("cue segmenter request failed: %s", exc)
            return None

        content = response.choices[0].message.content or ""
        content = re.sub(r"<think>.*?</think>", "", content, flags=re.DOTALL)
        content = re.sub(r"^.*?</think>", "", content, flags=re.DOTALL).strip()
        return content or None
