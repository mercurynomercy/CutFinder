"""QwenTranscriber — Chinese / zh-en subtitle transcription via Qwen3-ASR + ForcedAligner.

A drop-in :class:`~cutfinder.ports.speech.Transcriber` that replaces mlx-whisper
when the speech engine is set to ``"qwen"``. Whisper transcribes Chinese poorly
and (for subtitles) its segment timing drifts; the Qwen pair fixes both:

* **Qwen3-ASR** produces accurate Chinese / code-switching text — but no usable
  timestamps (the whole clip comes back as one span).
* **Qwen3-ForcedAligner** takes that text + the audio and returns real
  per-character / per-word timestamps.

Because the aligner's timestamp range caps at ~400 s, and to scale to arbitrarily
long video, the audio is first split with **Silero VAD** into speech spans which
are merged into ``max_chunk_s`` chunks. Each chunk is transcribed and aligned
independently, then its timestamps are offset back onto the clip timeline; the
aligned tokens from *all* chunks are grouped into subtitle cues on one timeline,
so a sentence split across a chunk boundary stays a single cue. No whisper, no
character-diff alignment — so the cues stay accurate to the end of a long clip.

Both models are MLX repos downloaded into ``<repo>/models/qwen/`` on first use and
loaded offline thereafter (mirroring :class:`MlxWhisperTranscriber`). Loaded
models are cached process-globally so the orchestrator and the subtitle exporter
share one copy; :meth:`QwenTranscriber.unload_cache` frees them when idle.
"""

from __future__ import annotations

import logging
import struct
import subprocess
import unicodedata
from pathlib import Path
from typing import Any, Callable

import numpy as np

from ..config import models_root
from ..domain.models import Segment, Transcript
from ..ports.speech import CueSegmenter, Transcriber, VocalSeparator

logger = logging.getLogger(__name__)

_SR = 16000  # Qwen3-ASR / aligner / Silero native sample rate
# Separation occupies [0, W] of overall progress; transcription [W, 1].
_SEPARATION_WEIGHT = 0.4
# Progress fraction where the LLM line-break pass starts (when it runs).
_SEGMENT_START = 0.9

# Map the app's short language codes to the aligner's language *names*.
_LANG_NAMES = {"zh": "Chinese", "en": "English", "ja": "Japanese", "ko": "Korean"}

# Cue assembly: sentence-final marks force a cue break; the rest is bounded by
# length / duration / silence gaps so cues stay readable.
_HARD_PUNCT = "。！？!?…"
# A merge that involves a short cue may overflow max_chars by this factor (the
# result wraps onto a second line) rather than leave an unreadable fragment.
_MERGE_OVERFLOW = 1.5

# Loaded models, keyed by resolved local path (shared across instances).
_MODEL_CACHE: dict[str, Any] = {}


def _lang_name(code: str | None) -> str:
    """Return the aligner language name for a short code (default Chinese)."""
    return _LANG_NAMES.get((code or "zh").lower(), "Chinese")


def _safe(cb: Callable[..., None] | None, value: float, stage: str | None = None) -> None:
    """Invoke *cb* with *value* (and *stage* when given), swallowing any error."""
    if cb is None:
        return
    try:
        if stage is None:
            cb(value)
        else:
            cb(value, stage)
    except Exception:  # noqa: BLE001 — UI callback errors must not stop transcription
        pass


# ── audio extraction ──────────────────────────────────────────────

def _extract_audio(path: Path) -> np.ndarray | None:
    """Extract the first audio stream as float32 mono [-1, 1] at 16 kHz.

    Returns ``None`` if ffmpeg fails or the file has no audio stream.
    """
    result = subprocess.run(  # noqa: S603 — ffmpeg is a trusted local tool
        [
            "ffmpeg", "-y", "-i", str(path),
            "-map", "0:a:0", "-acodec", "pcm_s16le",
            "-ar", str(_SR), "-ac", "1", "-f", "data", "-",
        ],
        capture_output=True,
        check=False,
        stdin=subprocess.DEVNULL,
    )
    if result.returncode != 0 or not result.stdout:
        return None
    raw = result.stdout
    n = len(raw) // 2
    if n == 0:
        return None
    samples = struct.unpack(f"<{n}h", raw[: n * 2])
    return np.array(samples, dtype=np.float32) / 32768.0


# ── VAD chunking ──────────────────────────────────────────────────

def merge_speech_into_chunks(
    spans: list[tuple[float, float]], max_chunk_s: float,
) -> list[tuple[float, float]]:
    """Merge VAD speech *spans* (seconds) into chunks no longer than *max_chunk_s*.

    Adjacent speech spans accumulate into one chunk until adding the next would
    exceed *max_chunk_s* (measured from the chunk start); a single span longer
    than *max_chunk_s* is split into back-to-back pieces. Returns ``(start, end)``
    chunk windows on the original timeline.
    """
    chunks: list[tuple[float, float]] = []
    cs: float | None = None
    ce: float = 0.0
    for a, b in spans:
        if cs is None:
            cs, ce = a, b
        elif b - cs <= max_chunk_s:
            ce = b
        else:
            chunks.append((cs, ce))
            cs, ce = a, b
        while ce - cs > max_chunk_s:
            chunks.append((cs, cs + max_chunk_s))
            cs = cs + max_chunk_s
    if cs is not None:
        chunks.append((cs, ce))
    return chunks


# ── cue assembly ──────────────────────────────────────────────────

def reattach_punctuation(
    text: str, items: list[Any],
) -> list[tuple[str, float, float]]:
    """Re-attach punctuation/spacing from *text* onto the aligned *items*.

    The forced aligner strips punctuation, returning bare tokens with timestamps
    (``item.text`` / ``item.start_time`` / ``item.end_time``). Walking the
    original ASR *text* in parallel restores the marks: characters between two
    tokens trail the earlier token, so cues keep their commas and full stops.
    Returns ``(token_text, start_s, end_s)`` triples in order.
    """
    out: list[list[Any]] = []
    pos = 0
    for it in items:
        tok = it.text
        idx = text.find(tok, pos)
        if idx == -1:
            out.append([tok, it.start_time, it.end_time])
            continue
        lead = text[pos:idx]
        if lead and out:
            out[-1][0] += lead  # trailing punctuation/space hugs previous token
        piece = (lead + tok) if (lead and not out) else tok
        out.append([piece, it.start_time, it.end_time])
        pos = idx + len(tok)
    if pos < len(text) and out:
        out[-1][0] += text[pos:]
    return [(t, s, e) for t, s, e in out]


def _core(text: str) -> str:
    """*text* without whitespace, punctuation or symbols."""
    return "".join(
        ch for ch in text
        if not ch.isspace() and unicodedata.category(ch)[0] not in ("P", "S")
    )


def _is_looped(core: str, min_run: int) -> bool:
    """Whether *core* is one 1-2 char unit repeated at least *min_run* times."""
    return any(
        len(core) >= unit * min_run and core == core[:unit] * (len(core) // unit)
        for unit in (1, 2)
    )


def drop_repetition_runs(
    timed: list[tuple[str, float, float]], min_run: int = 10,
) -> list[tuple[str, float, float]]:
    """Drop ASR repetition-loop hallucinations from aligned *timed* tokens.

    Over music or noise Qwen3-ASR can loop on one syllable (``哦哦哦…`` hundreds
    of times). A run of at least *min_run* consecutive tokens with the same text
    (punctuation ignored), or a single token that is itself such a loop, is
    removed. Shorter repeats (laughter, ``对对对``) are real speech and stay.
    """
    out: list[tuple[str, float, float]] = []
    i, n = 0, len(timed)
    while i < n:
        core = _core(timed[i][0])
        j = i + 1
        while j < n and core and _core(timed[j][0]) == core:
            j += 1
        if not (core and (j - i >= min_run or _is_looped(core * (j - i), min_run))):
            out.extend(timed[i:j])
        i = j
    return out


def drop_unaligned(
    timed: list[tuple[str, float, float]],
    chunk_dur: float,
    *,
    min_run: int = 6,
    max_tok_s: float = 0.03,
) -> list[tuple[str, float, float]]:
    """Drop tokens the ForcedAligner could not place in the chunk's audio.

    *timed* carries chunk-relative times. Text the aligner can't find in the
    audio — in practice ASR hallucinations over music (song lyrics, loops) —
    comes back either past the chunk's end or piled onto one instant. Tokens
    starting at or after *chunk_dur* are removed, as is any run of at least
    *min_run* consecutive tokens averaging under *max_tok_s* seconds each
    (natural Chinese runs ~0.2 s per character). Smaller collapses (``打打``,
    ``衣服``) are mis-timed real speech and stay.
    """
    kept = [t for t in timed if t[1] < chunk_dur]
    out: list[tuple[str, float, float]] = []
    i, n = 0, len(kept)
    while i < n:
        j = i + 1
        while j < n and kept[j][2] - kept[i][1] <= max_tok_s * (j - i + 1):
            j += 1
        if j - i >= min_run:
            i = j
            continue
        out.append(kept[i])
        i += 1
    return out


def cap_token_durations(
    timed: list[tuple[str, float, float]], max_s: float = 1.5,
) -> list[tuple[str, float, float]]:
    """Trim any token lasting over *max_s* seconds to ``start + max_s``.

    The aligner sometimes stretches one token across a long silence (``现``
    spanning 11.7 s); a cue can't be split inside a token, so without this the
    stretched token would hold its cue on screen for the whole silence.
    """
    return [(t, s, min(e, s + max_s)) for t, s, e in timed]


def group_cues(
    timed: list[tuple[str, float, float]],
    *,
    offset: float,
    max_chars: int,
    max_dur: float,
    gap_s: float,
) -> list[Segment]:
    """Group reconstructed *timed* tokens into subtitle cues (offset to timeline).

    A cue is flushed when it ends on sentence punctuation, reaches *max_chars*
    display width (see :func:`_display_width`),
    spans *max_dur* seconds, or the silence before the next token exceeds
    *gap_s*. Empty / whitespace tokens never start a cue.
    """
    cues: list[Segment] = []
    cur = ""
    cs: float | None = None
    ce = 0.0
    n = len(timed)
    for i, (txt, s, e) in enumerate(timed):
        if cs is None:
            cs = s
        cur += txt
        ce = e
        stripped = cur.strip()
        next_gap = (timed[i + 1][1] - e) if i + 1 < n else 99.0
        hard = any(c in _HARD_PUNCT for c in txt)
        flush = (
            hard
            or _display_width(stripped) >= max_chars
            or next_gap > gap_s
            or (ce - cs) >= max_dur
        )
        if flush and stripped:
            cues.append(Segment(start_s=cs + offset, end_s=ce + offset, text=stripped))
            cur, cs, ce = "", None, 0.0
    if cur.strip() and cs is not None:
        cues.append(Segment(start_s=cs + offset, end_s=ce + offset, text=cur.strip()))
    return cues


def assemble_cues(
    chunk_results: list[list[tuple[str, float, float]] | Segment],
    *,
    max_chars: int,
    max_dur: float,
    gap_s: float,
) -> list[Segment]:
    """Group per-chunk aligned tokens into cues on one shared timeline.

    Each entry is either a chunk's ``(token, start, end)`` triples — already
    offset onto the absolute clip timeline — or a pre-built fallback ``Segment``
    (a chunk the aligner couldn't time). Aligned tokens from adjacent chunks are
    grouped *together*, so a sentence split across a VAD chunk boundary
    (e.g. ``躺平`` | ``了``) stays one cue when no real silence separates them; a
    genuine gap still breaks per :func:`group_cues`. Fallback segments flush the
    pending tokens and stand alone, preserving order.
    """
    cues: list[Segment] = []
    pending: list[tuple[str, float, float]] = []

    def _flush() -> None:
        if pending:
            cues.extend(group_cues(
                pending, offset=0.0,
                max_chars=max_chars, max_dur=max_dur, gap_s=gap_s,
            ))
            pending.clear()

    for r in chunk_results:
        if isinstance(r, Segment):
            _flush()
            cues.append(r)
        else:
            pending.extend(r)
    _flush()
    return cues


def _is_wide(ch: str) -> bool:
    """Whether *ch* is a full-width (CJK) character."""
    return unicodedata.east_asian_width(ch) in ("W", "F")


def _display_width(text: str) -> float:
    """On-screen width of *text* in CJK-character units.

    A CJK / full-width character counts 1; Latin letters, digits, spaces and
    half-width punctuation count 0.5 — so ``max_chars=18`` means 18 Chinese
    characters or ~36 English letters on one line.
    """
    return sum(1.0 if _is_wide(ch) else 0.5 for ch in text)


def _content_width(text: str) -> float:
    """Display width of *text*, ignoring spaces and punctuation."""
    return _display_width(_core(text))


def _join(a: str, b: str) -> str:
    """Concatenate two cue texts, restoring the word space Latin text needs.

    Cue text is stripped, so joining ``"Hey,"`` and ``"you're"`` must put the
    space back; CJK text (or a CJK side of the boundary) joins without one, as
    does a word the aligner split mid-token (``e-`` + ``mail``, ``3.`` + ``5``).
    """
    if not (a and b) or _is_wide(a[-1]) or a[-1].isspace():
        return a + b
    if not b[0].isalnum() or _is_wide(b[0]) or a[-1] in "-'’/":
        return a + b
    if a[-1] in ".," and b[0].isdigit() and len(a) > 1 and a[-2].isdigit():
        return a + b
    return f"{a} {b}"


def merge_short_cues(
    cues: list[Segment],
    *,
    max_gap_s: float,
    short_max_chars: int,
    max_chars: int,
    max_dur: float,
    short_max_dur: float = 1.0,
) -> list[Segment]:
    """Merge short cues into an adjacent cue when they abut in time.

    The aligner over-splits continuous speech into tiny cues — a stranded
    character (了 / 的 / 吧 …), a fragment cut off at a mid-sentence pause
    (``听起来就`` / ``and I``), or a line that flashes by too fast to read. A cue
    is "short" when its visible width (ignoring punctuation, see
    :func:`_display_width`) is at most *short_max_chars*, or it lasts under
    *short_max_dur* seconds. A short cue folds into a neighbour within
    *max_gap_s* when the combined cue stays within *max_dur* and its visible
    width within ``max_chars * _MERGE_OVERFLOW`` (a wrapped second line beats an
    unreadable fragment). A short cue not ending in punctuation is the start of
    the next sentence, so it merges forward when it can, else backward; others
    merge backward first. Cues separated by a real pause are untouched.
    """
    def _short(c: Segment) -> bool:
        return (
            _content_width(c.text) <= short_max_chars
            or c.end_s - c.start_s < short_max_dur
        )

    def _can_merge(a: Segment, b: Segment) -> bool:
        return (
            b.start_s - a.end_s <= max_gap_s
            and (_short(a) or _short(b))
            and _content_width(a.text) + _content_width(b.text)
            <= max_chars * _MERGE_OVERFLOW
            and b.end_s - a.start_s <= max_dur
        )

    def _prefers_forward(c: Segment, nxt: Segment | None) -> bool:
        text = c.text.rstrip()
        return (
            nxt is not None
            and _short(c)
            and bool(text)
            and unicodedata.category(text[-1])[0] not in ("P", "S")
            and _can_merge(c, nxt)
        )

    out: list[Segment] = []
    waiting = False  # out[-1] deferred merging so it could join this cue
    for i, c in enumerate(cues):
        nxt = cues[i + 1] if i + 1 < len(cues) else None
        forward = _prefers_forward(c, nxt)
        if out and _can_merge(out[-1], c) and (waiting or not forward):
            prev = out.pop()
            c = Segment(start_s=prev.start_s, end_s=c.end_s, text=_join(prev.text, c.text))
            forward = _prefers_forward(c, nxt)
        out.append(c)
        waiting = forward
    return out


def _is_mark(ch: str) -> bool:
    """Whether *ch* is whitespace, punctuation or a symbol."""
    return ch.isspace() or unicodedata.category(ch)[0] in ("P", "S")


def carry_dangling_tails(cues: list[Segment], max_tail: float = 2.0) -> list[Segment]:
    """Move a short unpunctuated cue ending onto the start of the next cue.

    Qwen3-ASR punctuates its text, so a cue that ends without punctuation is a
    sentence that continues. When only a fragment of at most *max_tail* display
    width follows the cue's last punctuation (``许愿。外`` | ``面超好看。``), the
    break fell inside a word — typically at a fake gap the aligner put between
    two characters — so the fragment joins the next cue (``外面超好看。``). A cue
    left empty is dropped. The last cue has nowhere to carry and is kept.
    """
    out: list[Segment] = []
    carry = ""
    for i, c in enumerate(cues):
        text = _join(carry, c.text) if carry else c.text
        carry = ""
        stripped = text.rstrip()
        if i + 1 < len(cues) and stripped and not _is_mark(stripped[-1]):
            k = len(stripped)
            while k > 0 and not _is_mark(stripped[k - 1]):
                k -= 1
            tail = stripped[k:]
            if _display_width(tail) <= max_tail:
                carry, text = tail, stripped[:k].rstrip()
        if text:
            out.append(Segment(start_s=c.start_s, end_s=c.end_s, text=text))
    return out


def clean_cues(cues: list[Segment], *, dedup_overlap_only: bool = False) -> list[Segment]:
    """Drop empty cues and collapse consecutive duplicates.

    A near-zero-duration cue is a ForcedAligner timestamp artifact — typically a
    trailing token like ``了。`` the aligner placed at a zero-width point, which a
    preceding silence gap then orphaned into its own cue. Rather than discard it
    (silently dropping characters from the subtitle), fold its text onto the
    previous cue so the sentence stays whole; its unreliable timing is ignored.
    A zero-duration cue with no predecessor is still dropped.

    With *dedup_overlap_only* a duplicate is collapsed only when it overlaps the
    previous cue in time (an ASR repetition artifact); a back-to-back repeat is
    real speech the LLM chose to split (``对对对，|对对对，``) and is kept.
    """
    out: list[Segment] = []
    for c in cues:
        if not c.text.strip():
            continue
        if c.end_s - c.start_s < 0.08:
            if out:
                prev = out[-1]
                out[-1] = Segment(
                    start_s=prev.start_s, end_s=prev.end_s, text=_join(prev.text, c.text),
                )
            continue
        if out and out[-1].text == c.text and (
            not dedup_overlap_only or c.start_s < out[-1].end_s
        ):
            continue
        out.append(c)
    return out


# ── QwenTranscriber ───────────────────────────────────────────────

class QwenTranscriber(Transcriber):
    """Transcribe + force-align a video's speech with the local Qwen3 models.

    Parameters
    ----------
    asr_model / aligner_model:
        MLX repo ids (or local dirs) for Qwen3-ASR and Qwen3-ForcedAligner.
    language:
        Default short language code (``"zh"``/``"en"``); overridable per call.
    separator:
        Optional vocal separator (strip BGM before transcription).
    vad_threshold:
        Silero VAD speech probability threshold for chunking.
    max_chunk_s:
        Max seconds of audio per ASR/aligner call (VAD-merged).
    """

    def __init__(
        self,
        asr_model: str,
        aligner_model: str,
        language: str = "zh",
        separator: VocalSeparator | None = None,
        vad_threshold: float = 0.35,
        max_chunk_s: float = 60.0,
        cue_max_chars: int = 18,
        cue_max_dur: float = 6.0,
        cue_gap_s: float = 0.7,
        cue_merge_gap_s: float = 1.5,
        cue_merge_short_max: int = 4,
        cue_merge_short_dur: float = 1.0,
        segmenter: CueSegmenter | None = None,
    ) -> None:
        self._asr_model = asr_model
        self._aligner_model = aligner_model
        self._language = language
        self._separator = separator
        self._vad_threshold = vad_threshold
        self._max_chunk_s = max_chunk_s
        self._cue_max_chars = cue_max_chars
        self._cue_max_dur = cue_max_dur
        self._cue_gap_s = cue_gap_s
        self._cue_merge_gap_s = cue_merge_gap_s
        self._cue_merge_short_max = cue_merge_short_max
        self._cue_merge_short_dur = cue_merge_short_dur
        self._segmenter = segmenter
        self._vad: Any = None  # lazily-loaded Silero VAD model

    # ── model loading / unloading ────────────────────────────────

    @staticmethod
    def _resolve_model_path(repo: str) -> str:
        """Return a local model dir for *repo*, downloading from HF if missing.

        A local directory is used as-is; an HF repo id is materialised under
        ``<repo>/models/qwen/<basename>`` on first use, then loaded offline.
        """
        candidate = Path(repo)
        if candidate.is_dir():
            return str(candidate)
        local = models_root() / "qwen" / repo.split("/")[-1]
        if not local.is_dir():
            from huggingface_hub import snapshot_download

            local.parent.mkdir(parents=True, exist_ok=True)
            snapshot_download(repo, local_dir=str(local))
        return str(local)

    @staticmethod
    def _repo_ready(repo: str) -> bool:
        """Whether *repo* is already on disk (local dir, or materialised)."""
        candidate = Path(repo)
        if candidate.is_dir():
            return True
        return (models_root() / "qwen" / repo.split("/")[-1]).is_dir()

    def is_model_ready(self) -> bool:
        """Whether both Qwen models are on disk (no download needed).

        Cheap directory check so callers can warn before the first
        transcription triggers a multi-GB download of the ASR + aligner repos.
        """
        return self._repo_ready(self._asr_model) and self._repo_ready(self._aligner_model)

    def _load(self, repo: str) -> Any:
        """Load (and process-globally cache) an MLX STT model for *repo*."""
        path = self._resolve_model_path(repo)
        model = _MODEL_CACHE.get(path)
        if model is None:
            from mlx_audio.stt.utils import load_model

            logger.info("Loading Qwen MLX model %s", repo)
            model = load_model(path)
            _MODEL_CACHE[path] = model
        return model

    @staticmethod
    def unload_cache() -> None:
        """Release the process-global Qwen models and MLX buffer cache.

        Safe to call when nothing is loaded (no-op). Mirrors
        :meth:`MlxWhisperTranscriber.unload_cache` so the idle hook can free
        unified memory between jobs.
        """
        if _MODEL_CACHE:
            logger.info("Unloading %d Qwen MLX model(s) from memory", len(_MODEL_CACHE))
        _MODEL_CACHE.clear()
        try:
            import mlx.core as mx

            mx.clear_cache()
        except Exception:  # noqa: BLE001 — best-effort cleanup, never raise
            logger.debug("Qwen unload skipped", exc_info=True)

    # ── VAD ──────────────────────────────────────────────────────

    def _speech_spans(self, audio: np.ndarray) -> list[tuple[float, float]]:
        """Return Silero VAD speech spans ``(start_s, end_s)`` for *audio*."""
        import silero_vad  # noqa: E402
        import torch  # noqa: E402

        if self._vad is None:
            self._vad = silero_vad.load_silero_vad(onnx=True, opset_version=16)

        ts = silero_vad.get_speech_timestamps(
            torch.from_numpy(audio),
            self._vad,
            threshold=self._vad_threshold,
            sampling_rate=_SR,
            return_seconds=True,
        )
        return [(float(t["start"]), float(t["end"])) for t in ts]

    # ── main entry point ─────────────────────────────────────────

    def transcribe(
        self,
        path: Path,
        *,
        language: str | None = None,
        progress: Callable[[float], None] | None = None,
    ) -> Transcript:
        """Transcribe + align *path* into a :class:`Transcript` of cue segments.

        Returns an empty transcript when the clip has no audio or no detected
        speech. Raises ``FileNotFoundError`` if *path* is not a file.
        """
        if not path.is_file():
            raise FileNotFoundError(f"Not a video file: {path}")

        lang_code = language or self._language
        lang = _lang_name(lang_code)
        w = _SEPARATION_WEIGHT if self._separator is not None else 0.0

        # Audio: optionally isolate vocals, else raw 16 kHz mono.
        audio: np.ndarray | None = None
        if self._separator is not None:
            try:
                audio = self._separator.isolate(
                    path,
                    progress=(lambda f: _safe(progress, f * w)) if progress else None,
                )
            except Exception as exc:  # noqa: BLE001 — degrade to raw audio
                logger.warning("Vocal separation failed for %s, using raw audio: %s", path, exc)
                audio = None
        if audio is None:
            audio = _extract_audio(path)
        if audio is None or audio.size == 0:
            return Transcript(full_text="", segments=[])

        spans = self._speech_spans(audio)
        chunks = merge_speech_into_chunks(spans, self._max_chunk_s)
        if not chunks:
            _safe(progress, 1.0)
            return Transcript(full_text="", segments=[])

        use_llm = self._segmenter is not None and (lang_code or "zh").lower().startswith("zh")
        # Transcription fills [w, end]; the LLM pass, when it runs, fills the rest.
        end = _SEGMENT_START if use_llm else 1.0

        asr = self._load(self._asr_model)
        aligner = self._load(self._aligner_model)

        results: list[list[tuple[str, float, float]] | Segment] = []
        full_parts: list[str] = []
        total = len(chunks)
        for ci, (a, b) in enumerate(chunks):
            seg = audio[int(a * _SR): int(b * _SR)]
            # Cap output length to the chunk duration so an ASR repetition loop
            # cannot run to max_tokens; the penalty further discourages loops.
            cap = int((b - a) * 12) + 32
            result = asr.generate(
                seg, language=lang, repetition_penalty=1.1, max_tokens=cap,
            )
            text = (getattr(result, "text", "") or "").strip()
            if text:
                full_parts.append(text)
                items = list(aligner.generate(seg, text=text, language=lang))
                if items:
                    timed = cap_token_durations(drop_unaligned(
                        drop_repetition_runs(reattach_punctuation(text, items)), b - a,
                    ))
                    # Offset onto the clip timeline and defer grouping: cues are
                    # assembled across all chunks below, so a sentence straddling
                    # this boundary isn't cut into a stray one-character cue.
                    # Clamp into [a, b]: on a hallucinated loop the aligner can
                    # spread tokens past the chunk end, which would land them
                    # after the next chunk's cues (out-of-order, end < begin).
                    results.append([
                        (t, min(s + a, b), min(e + a, b)) for t, s, e in timed
                    ])
                else:
                    # Alignment yielded nothing — fall back to a single chunk cue.
                    results.append(Segment(start_s=a, end_s=b, text=text))
            _safe(progress, w + (end - w) * (ci + 1) / total)

        if use_llm:
            _safe(progress, _SEGMENT_START, "segment")  # flag the stage before the first call
            # Lazy import: llm_cues imports from this module.
            from .llm_cues import llm_assemble_cues

            cues = llm_assemble_cues(
                results,
                self._segmenter,
                max_chars=self._cue_max_chars,
                max_dur=self._cue_max_dur,
                gap_s=self._cue_gap_s,
                merge_gap_s=self._cue_merge_gap_s,
                merge_short_max=self._cue_merge_short_max,
                merge_short_dur=self._cue_merge_short_dur,
                progress=lambda f: _safe(
                    progress, _SEGMENT_START + (1 - _SEGMENT_START) * f, "segment",
                ),
            )
            return Transcript(full_text="".join(full_parts), segments=carry_dangling_tails(cues))

        all_cues = assemble_cues(
            results,
            max_chars=self._cue_max_chars,
            max_dur=self._cue_max_dur,
            gap_s=self._cue_gap_s,
        )
        cues = merge_short_cues(
            clean_cues(all_cues),
            max_gap_s=self._cue_merge_gap_s,
            short_max_chars=self._cue_merge_short_max,
            short_max_dur=self._cue_merge_short_dur,
            max_chars=self._cue_max_chars,
            max_dur=self._cue_max_dur,
        )
        return Transcript(full_text="".join(full_parts), segments=carry_dangling_tails(cues))
