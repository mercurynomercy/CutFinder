"""Unit tests for the pure VAD-chunking + cue-assembly helpers of QwenTranscriber.

These cover the logic that turns Qwen3-ASR text + ForcedAligner timestamps into
subtitle cues, without loading any MLX model.
"""

from __future__ import annotations

from dataclasses import dataclass

from cutfinder.adapters.qwen_transcriber import (
    _display_width,
    _lang_name,
    assemble_cues,
    clean_cues,
    group_cues,
    merge_short_cues,
    merge_speech_into_chunks,
    reattach_punctuation,
)
from cutfinder.domain.models import Segment


@dataclass
class _Item:
    """Stand-in for an mlx-audio ForcedAlignItem."""

    text: str
    start_time: float
    end_time: float


# ── language mapping ──────────────────────────────────────────────

def test_lang_name_maps_known_codes() -> None:
    assert _lang_name("zh") == "Chinese"
    assert _lang_name("en") == "English"
    assert _lang_name("ZH") == "Chinese"


def test_lang_name_defaults_to_chinese() -> None:
    assert _lang_name(None) == "Chinese"
    assert _lang_name("fr") == "Chinese"


# ── VAD chunk merging ─────────────────────────────────────────────

def test_merge_combines_adjacent_spans_under_limit() -> None:
    spans = [(0.0, 5.0), (6.0, 10.0), (11.0, 14.0)]
    assert merge_speech_into_chunks(spans, max_chunk_s=60.0) == [(0.0, 14.0)]


def test_merge_breaks_when_limit_exceeded() -> None:
    spans = [(0.0, 40.0), (41.0, 70.0)]
    chunks = merge_speech_into_chunks(spans, max_chunk_s=60.0)
    # First span+second would span 0..70 > 60, so the second starts a new chunk.
    assert chunks == [(0.0, 40.0), (41.0, 70.0)]


def test_merge_splits_overlong_single_span() -> None:
    chunks = merge_speech_into_chunks([(0.0, 150.0)], max_chunk_s=60.0)
    assert chunks == [(0.0, 60.0), (60.0, 120.0), (120.0, 150.0)]


def test_merge_empty() -> None:
    assert merge_speech_into_chunks([], max_chunk_s=60.0) == []


# ── punctuation re-attachment ─────────────────────────────────────

def test_reattach_restores_trailing_punctuation() -> None:
    text = "你好，世界。"
    items = [
        _Item("你", 0.0, 0.1), _Item("好", 0.1, 0.2),
        _Item("世", 0.5, 0.6), _Item("界", 0.6, 0.7),
    ]
    timed = reattach_punctuation(text, items)
    # The comma trails 好; the full stop trails 界.
    assert "".join(t for t, _, _ in timed) == "你好，世界。"
    assert timed[1][0] == "好，"
    assert timed[3][0] == "界。"


def test_reattach_preserves_latin_spacing() -> None:
    text = "Easter Holiday"
    items = [_Item("Easter", 0.0, 0.5), _Item("Holiday", 0.6, 1.1)]
    timed = reattach_punctuation(text, items)
    assert "".join(t for t, _, _ in timed) == "Easter Holiday"


# ── cue grouping ──────────────────────────────────────────────────

def test_group_breaks_on_hard_punctuation() -> None:
    timed = [
        ("我", 0.0, 0.2), ("要", 0.2, 0.4), ("吃", 0.4, 0.6),
        ("饭", 0.6, 0.8), ("。", 0.8, 0.8),
        ("好", 1.0, 1.2), ("吧", 1.2, 1.4),
    ]
    cues = group_cues(timed, offset=0.0, max_chars=18, max_dur=6.0, gap_s=0.7)
    assert [c.text for c in cues] == ["我要吃饭。", "好吧"]


def test_group_offset_is_applied() -> None:
    timed = [("好", 0.0, 0.5), ("。", 0.5, 0.5)]
    cues = group_cues(timed, offset=100.0, max_chars=18, max_dur=6.0, gap_s=0.7)
    assert cues[0].start_s == 100.0
    assert cues[0].end_s == 100.5


def test_group_breaks_on_long_gap() -> None:
    timed = [("嗯", 0.0, 0.3), ("对", 5.0, 5.3)]
    cues = group_cues(timed, offset=0.0, max_chars=18, max_dur=6.0, gap_s=0.7)
    assert [c.text for c in cues] == ["嗯", "对"]


def test_group_breaks_on_max_chars() -> None:
    timed = [(c, i * 0.1, i * 0.1 + 0.1) for i, c in enumerate("一二三四")]
    cues = group_cues(timed, offset=0.0, max_chars=2, max_dur=6.0, gap_s=0.7)
    assert [c.text for c in cues] == ["一二", "三四"]


def test_display_width_counts_latin_as_half() -> None:
    assert _display_width("你好。") == 3.0
    assert _display_width("and I") == 2.5


def test_group_measures_english_by_display_width() -> None:
    # 21 Latin chars = width 10.5 < 18: one cue, not chopped at 18 characters.
    timed = [("You ", 0.0, 0.2), ("know ", 0.2, 0.4), ("the ", 0.4, 0.5), ("location ", 0.5, 0.9)]
    cues = group_cues(timed, offset=0.0, max_chars=18, max_dur=6.0, gap_s=0.7)
    assert [c.text for c in cues] == ["You know the location"]


# ── cue assembly across chunks ────────────────────────────────────

def test_assemble_merges_sentence_split_across_chunks() -> None:
    # Chunk B starts exactly where A ends (a hard VAD cut, no real silence):
    # the trailing 了 must NOT become its own one-character cue.
    chunk_a = [("躺", 9.0, 9.2), ("平", 9.2, 9.4)]
    chunk_b = [("了", 9.4, 9.6)]
    cues = assemble_cues([chunk_a, chunk_b], max_chars=18, max_dur=6.0, gap_s=0.7)
    assert [c.text for c in cues] == ["躺平了"]


def test_assemble_still_splits_on_real_silence_between_chunks() -> None:
    chunk_a = [("躺", 9.0, 9.2), ("平", 9.2, 9.4)]
    chunk_b = [("了", 11.0, 11.2)]  # 1.6s gap > gap_s — a genuine pause
    cues = assemble_cues([chunk_a, chunk_b], max_chars=18, max_dur=6.0, gap_s=0.7)
    assert [c.text for c in cues] == ["躺平", "了"]


def test_assemble_keeps_fallback_segments_standalone_and_ordered() -> None:
    fallback = Segment(start_s=1.0, end_s=2.0, text="对齐失败的整段")
    cues = assemble_cues(
        [
            [("你", 0.0, 0.2), ("好", 0.2, 0.4)],
            fallback,
            [("再", 3.0, 3.2), ("见", 3.2, 3.4)],
        ],
        max_chars=18, max_dur=6.0, gap_s=0.7,
    )
    assert [c.text for c in cues] == ["你好", "对齐失败的整段", "再见"]


# ── short cue merging ──────────────────────────────────────────────

def _seg(start: float, end: float, text: str) -> Segment:
    return Segment(start_s=start, end_s=end, text=text)


def _merge(cues: list[Segment]) -> list[Segment]:
    return merge_short_cues(
        cues, max_gap_s=1.0, short_max_chars=4, max_chars=18, max_dur=6.0,
    )


def test_short_cue_merges_backward_into_previous() -> None:
    cues = [_seg(0.0, 2.0, "马上我就能躺平"), _seg(2.1, 2.4, "了")]
    out = _merge(cues)
    assert [c.text for c in out] == ["马上我就能躺平了"]
    assert out[0].start_s == 0.0 and out[0].end_s == 2.4


def test_leading_short_cue_merges_forward() -> None:
    cues = [_seg(0.0, 0.3, "了"), _seg(0.4, 2.0, "又是先上菜")]
    out = _merge(cues)
    assert [c.text for c in out] == ["了又是先上菜"]
    assert out[0].start_s == 0.0 and out[0].end_s == 2.0


def test_run_of_short_cues_collapses_into_one() -> None:
    # The 好/嗯/就是/因/对 cluster: 2-3 char cues <1s apart fold into one line.
    cues = [
        _seg(0.0, 0.4, "好。"), _seg(0.7, 1.1, "嗯。"), _seg(1.5, 2.1, "就是。"),
        _seg(2.4, 2.7, "因。"), _seg(3.0, 3.3, "对。"),
    ]
    out = _merge(cues)
    assert [c.text for c in out] == ["好。嗯。就是。因。对。"]


def test_short_cue_kept_when_gap_exceeds_threshold() -> None:
    # A genuine standalone short after a real pause must survive untouched.
    cues = [_seg(0.0, 0.3, "嗯"), _seg(5.0, 5.3, "对")]
    out = _merge(cues)
    assert [c.text for c in out] == ["嗯", "对"]


def test_short_cue_not_merged_when_it_would_exceed_max_dur() -> None:
    cues = [_seg(0.0, 5.8, "一二三四五六"), _seg(5.9, 6.2, "了")]
    out = _merge(cues)
    assert [c.text for c in out] == ["一二三四五六", "了"]


def test_short_cue_not_merged_when_combined_exceeds_overflow_limit() -> None:
    # A short-cue merge may overflow max_chars (18) up to 1.5x = 27 (two lines):
    # 26 + 1 = 27 fits; 27 + 1 = 28 overflows, so it stays split.
    out = _merge([_seg(0.0, 2.0, "一" * 26), _seg(2.1, 2.4, "了")])
    assert [c.text for c in out] == ["一" * 26 + "了"]
    out2 = _merge([_seg(0.0, 2.0, "一" * 27), _seg(2.1, 2.4, "了")])
    assert [c.text for c in out2] == ["一" * 27, "了"]


def test_short_exclaim_folds_forward_into_abutting_long_line() -> None:
    # 好冷啊！ (0.32s) + a 17-char line = 20 > 18, but within the overflow limit.
    cues = [_seg(8.26, 8.58, "好冷啊！"), _seg(8.58, 11.78, "好冷，怪不得他们说不适合游泳，真的好")]
    out = _merge(cues)
    assert [c.text for c in out] == ["好冷啊！好冷，怪不得他们说不适合游泳，真的好"]


def test_unpunctuated_fragment_prefers_merging_forward() -> None:
    # "and I" was cut off at a pause mid-sentence: it belongs with what follows.
    cues = [
        _seg(613.76, 616.08, "You know the location of the secret base,"),
        _seg(616.16, 617.04, "and I"),
        _seg(617.84, 618.72, "will take it from you."),
    ]
    out = _merge(cues)
    assert [c.text for c in out] == [
        "You know the location of the secret base,",
        "and I will take it from you.",
    ]
    assert (out[1].start_s, out[1].end_s) == (616.16, 618.72)


def test_four_char_cjk_fragment_is_short() -> None:
    cues = [_seg(0.0, 1.4, "听起来就"), _seg(1.45, 3.0, "就非常的美味呢。")]
    out = _merge(cues)
    assert [c.text for c in out] == ["听起来就就非常的美味呢。"]


def test_sub_second_cue_is_short_even_when_wide() -> None:
    cues = [_seg(0.0, 3.0, "你在想什么？"), _seg(3.1, 3.5, "想什么？想什么？")]
    out = _merge(cues)
    assert [c.text for c in out] == ["你在想什么？想什么？想什么？"]


def test_merging_latin_cues_keeps_a_space_between_words() -> None:
    cues = [_seg(0.0, 0.2, "Hey,"), _seg(0.3, 1.5, "you're not authorized!")]
    out = _merge(cues)
    assert [c.text for c in out] == ["Hey, you're not authorized!"]


def test_merging_cjk_cues_adds_no_space() -> None:
    cues = [_seg(0.0, 0.5, "我们"), _seg(0.6, 1.5, "去吃brunch啦！")]
    out = _merge(cues)
    assert [c.text for c in out] == ["我们去吃brunch啦！"]


def test_two_long_cues_not_merged() -> None:
    # Neither side short → left as separate cues even when they abut.
    cues = [_seg(0.0, 2.0, "今天天气真的很好"), _seg(2.1, 4.0, "我们出去走走吧")]
    out = _merge(cues)
    assert [c.text for c in out] == ["今天天气真的很好", "我们出去走走吧"]


def test_short_cue_ignores_trailing_punctuation_in_char_count() -> None:
    cues = [_seg(0.0, 2.0, "躺平"), _seg(2.1, 2.3, "了。")]
    out = _merge(cues)
    assert [c.text for c in out] == ["躺平了。"]


# ── cue cleanup ───────────────────────────────────────────────────

def test_clean_folds_zero_duration_trailing_token_into_prev() -> None:
    # ForcedAligner artifact: the final 了。 gets a zero-width timestamp after a
    # gap, so group_cues orphans it into its own zero-duration cue. Its text must
    # fold onto the previous cue, not vanish (the "躺平了 不见了" regression).
    cues = [
        Segment(start_s=8.42, end_s=11.46, text="说，马上他能腾飞了，马上我就能躺平"),
        Segment(start_s=12.26, end_s=12.26, text="了。"),
        Segment(start_s=12.90, end_s=15.14, text="又是先上菜不上饭是吗？"),
    ]
    out = clean_cues(cues)
    assert [c.text for c in out] == [
        "说，马上他能腾飞了，马上我就能躺平了。",
        "又是先上菜不上饭是吗？",
    ]
    assert out[0].end_s == 11.46  # keep the previous cue's reliable timing


def test_clean_drops_zero_duration_and_dups() -> None:
    cues = [
        Segment(start_s=0.0, end_s=0.0, text="rep"),        # zero-duration
        Segment(start_s=1.0, end_s=2.0, text="hello"),
        Segment(start_s=2.0, end_s=3.0, text="hello"),      # consecutive dup
        Segment(start_s=3.0, end_s=4.0, text="  "),         # blank
        Segment(start_s=4.0, end_s=5.0, text="world"),
    ]
    out = clean_cues(cues)
    assert [c.text for c in out] == ["hello", "world"]


def test_clean_folds_zero_duration_latin_word_with_a_space() -> None:
    # The "thebook" / "pleasebe" regression: a folded English word must keep
    # the space the cue boundary stripped.
    cues = [
        Segment(start_s=0.0, end_s=2.0, text="Sir, we have put the"),
        Segment(start_s=2.0, end_s=2.0, text="book"),
    ]
    out = clean_cues(cues)
    assert [c.text for c in out] == ["Sir, we have put the book"]


def test_run_of_unpunctuated_fragments_all_merge_forward() -> None:
    cues = [_seg(0.0, 0.5, "我们"), _seg(0.6, 1.2, "现在"), _seg(1.3, 3.0, "准备去吃饭了。")]
    out = _merge(cues)
    assert [c.text for c in out] == ["我们现在准备去吃饭了。"]


def test_clean_fold_does_not_split_hyphenated_or_decimal_tokens() -> None:
    out = clean_cues([Segment(start_s=0.0, end_s=1.0, text="e-"), Segment(start_s=1.0, end_s=1.0, text="mail")])
    assert [c.text for c in out] == ["e-mail"]
    out = clean_cues([Segment(start_s=0.0, end_s=1.0, text="3."), Segment(start_s=1.0, end_s=1.0, text="5")])
    assert [c.text for c in out] == ["3.5"]


# ── transcribe: aligner timestamps stay inside their chunk ────────

def test_transcribe_clamps_aligner_overrun_into_its_chunk(tmp_path, monkeypatch) -> None:
    """A hallucinated chunk whose aligner timestamps run past the chunk's end
    must not produce cues that land after the next chunk's cues (out-of-order
    cues later became end<begin and broke Final Cut Pro's iTT import)."""
    import numpy as np

    from cutfinder.adapters import qwen_transcriber as qt

    video = tmp_path / "v.mp4"
    video.write_bytes(b"x")
    monkeypatch.setattr(qt, "_extract_audio", lambda p: np.zeros(qt._SR * 30, dtype=np.float32))

    texts = {10.0: "一个两个" + "三个" * 10, 20.0: "师傅好！拍照也亮堂。城堡全景。"}
    aligned = {
        # Chunk [0,10]: the aligner spreads the loop far beyond the 10 s chunk.
        10.0: [_Item("一个", 1.0, 2.0), _Item("两个", 12.0, 13.0), _Item("三个" * 10, 25.0, 26.0)],
        20.0: [_Item("师傅好", 0.5, 1.5), _Item("拍照也亮堂", 3.0, 5.0), _Item("城堡全景", 7.0, 9.0)],
    }

    class _Model:
        def generate(self, seg, text=None, **kw):
            dur = round(len(seg) / qt._SR, 3)
            if text is None:
                return _Item(texts[dur], 0, 0)
            return aligned[dur]

    t = qt.QwenTranscriber(asr_model="a", aligner_model="b", max_chunk_s=20.0)
    monkeypatch.setattr(t, "_load", lambda repo: _Model())
    monkeypatch.setattr(t, "_speech_spans", lambda audio: [(0.0, 10.0), (10.0, 30.0)])

    cues = t.transcribe(video).segments

    assert cues, "expected cues"
    for c in cues:
        assert c.end_s >= c.start_s
    starts = [c.start_s for c in cues]
    assert starts == sorted(starts)
    for a, b in zip(cues, cues[1:]):
        assert a.end_s <= b.start_s
    assert max(c.end_s for c in cues) <= 30.0


# ── repetition-loop hallucinations ────────────────────────────────

def test_drop_repetition_runs_removes_long_run_of_identical_tokens() -> None:
    """Over music, Qwen3-ASR looped into hundreds of "哦" (2024-07-24 japan, 27:04)."""
    from cutfinder.adapters.qwen_transcriber import drop_repetition_runs

    head = [("哇，", 0.0, 0.2), ("好", 0.2, 0.4), ("酷", 0.4, 0.6), ("啊！", 0.6, 0.8)]
    loop = [("哦", 1.0 + 0.1 * i, 1.1 + 0.1 * i) for i in range(40)]
    tail = [("我", 6.0, 6.2), ("说", 6.2, 6.4)]
    assert drop_repetition_runs(head + loop + tail) == head + tail


def test_drop_repetition_runs_ignores_punctuation_on_tokens() -> None:
    from cutfinder.adapters.qwen_transcriber import drop_repetition_runs

    loop = [("哦，" if i % 3 == 0 else "哦", float(i), i + 0.5) for i in range(12)]
    assert drop_repetition_runs(loop) == []


def test_drop_repetition_runs_keeps_short_natural_repeats() -> None:
    """Laughter and 对对对 are real speech and stay."""
    from cutfinder.adapters.qwen_transcriber import drop_repetition_runs

    timed = [("哈", 0.1 * i, 0.1 * i + 0.1) for i in range(6)] + [("对", 1.0, 1.1)] * 3
    assert drop_repetition_runs(timed) == timed


def test_drop_repetition_runs_removes_single_looped_token() -> None:
    from cutfinder.adapters.qwen_transcriber import drop_repetition_runs

    timed = [("一个", 0.0, 1.0), ("哦" * 36, 1.0, 1.2), ("三个" * 10, 2.0, 3.0), ("好", 3.0, 3.2)]
    assert drop_repetition_runs(timed) == [("一个", 0.0, 1.0), ("好", 3.0, 3.2)]


def test_drop_unaligned_removes_collapsed_pile() -> None:
    """Hallucinated lyrics the aligner can't place pile onto one timestamp
    (2024-07-24 japan, 33:44: 多么难得一见我永远都不会 all at 2024.66 s)."""
    from cutfinder.adapters.qwen_transcriber import drop_unaligned

    real = [("这", 1.0, 1.2), ("样", 1.2, 1.4), ("子。", 1.4, 1.6)]
    pile = [(c, 5.0, 5.0) for c in "多么难得一见我永远"]
    after = [("的", 5.3, 5.5)]
    assert drop_unaligned(real + pile + after, chunk_dur=10.0) == real + after


def test_drop_unaligned_keeps_small_zero_width_glitches() -> None:
    """2-5 collapsed tokens (打打 / 吗对 / 衣服) are real speech mis-timed."""
    from cutfinder.adapters.qwen_transcriber import drop_unaligned

    timed = [("打", 1.0, 1.0), ("打", 1.0, 1.0), ("call", 1.0, 1.5),
             ("哪", 2.0, 2.0), ("个", 2.0, 2.0), ("哪", 2.0, 2.0), ("个", 2.0, 2.0), ("哪", 2.0, 2.0)]
    assert drop_unaligned(timed, chunk_dur=10.0) == timed


def test_drop_unaligned_keeps_fast_but_natural_speech() -> None:
    from cutfinder.adapters.qwen_transcriber import drop_unaligned

    timed = [(c, 0.08 * i, 0.08 * i + 0.08) for i, c in enumerate("我们现在准备坐这个车")]
    assert drop_unaligned(timed, chunk_dur=10.0) == timed


def test_drop_unaligned_removes_tokens_past_chunk_end() -> None:
    """The aligner placed a 停 loop at 154 s inside a 118 s chunk."""
    from cutfinder.adapters.qwen_transcriber import drop_unaligned

    timed = [("喂", 1.0, 1.4), ("停", 154.0, 154.0), ("停", 154.0, 154.0), ("跨", 117.5, 119.0)]
    assert drop_unaligned(timed, chunk_dur=118.0) == [("喂", 1.0, 1.4), ("跨", 117.5, 119.0)]


def test_transcribe_drops_chunk_end_pile_from_cues(tmp_path, monkeypatch) -> None:
    import numpy as np

    from cutfinder.adapters import qwen_transcriber as qt

    video = tmp_path / "v.mp4"
    video.write_bytes(b"x")
    monkeypatch.setattr(qt, "_extract_audio", lambda p: np.zeros(qt._SR * 10, dtype=np.float32))
    real, pile = "就只能坐船这样子", "多么难得一见我永远都不会"

    class _Model:
        def generate(self, seg, text=None, **kw):
            if text is None:
                return _Item(real + pile, 0, 0)
            return [_Item(c, 0.2 * i, 0.2 * i + 0.2) for i, c in enumerate(real)] + [
                _Item(c, 9.9, 9.9) for c in pile
            ]

    t = qt.QwenTranscriber(asr_model="a", aligner_model="b")
    monkeypatch.setattr(t, "_load", lambda repo: _Model())
    monkeypatch.setattr(t, "_speech_spans", lambda audio: [(0.0, 10.0)])

    assert "".join(c.text for c in t.transcribe(video).segments) == real


def test_cap_token_durations_trims_stretched_token() -> None:
    """The aligner stretched 现 over 11.7 s (2024-07-24 japan, 25:46)."""
    from cutfinder.adapters.qwen_transcriber import cap_token_durations

    timed = [("Hello，", 0.0, 0.4), ("现", 0.5, 12.2), ("在", 12.2, 12.4)]
    assert cap_token_durations(timed, max_s=1.5) == [
        ("Hello，", 0.0, 0.4), ("现", 0.5, 2.0), ("在", 12.2, 12.4),
    ]


def test_carry_dangling_tails_moves_split_word_forward() -> None:
    """许愿。外 | 面超好看。 — the aligner's fake gap cut 外面 in half."""
    from cutfinder.adapters.qwen_transcriber import carry_dangling_tails

    cues = [_seg(0.0, 2.0, "许愿。外"), _seg(2.0, 6.0, "面超好看。")]
    assert carry_dangling_tails(cues) == [
        _seg(0.0, 2.0, "许愿。"), _seg(2.0, 6.0, "外面超好看。"),
    ]


def test_carry_dangling_tails_folds_lone_fragment_cue() -> None:
    from cutfinder.adapters.qwen_transcriber import carry_dangling_tails

    cues = [_seg(0.0, 1.0, "好多人！"), _seg(13.2, 13.4, "现"), _seg(28.2, 29.4, "在来去看手了。")]
    assert carry_dangling_tails(cues) == [
        _seg(0.0, 1.0, "好多人！"), _seg(28.2, 29.4, "现在来去看手了。"),
    ]


def test_carry_dangling_tails_after_comma_and_latin() -> None:
    from cutfinder.adapters.qwen_transcriber import carry_dangling_tails

    cues = [_seg(0.0, 2.0, "Hello，现"), _seg(2.0, 4.0, "在来去看手了。")]
    assert carry_dangling_tails(cues) == [
        _seg(0.0, 2.0, "Hello，"), _seg(2.0, 4.0, "现在来去看手了。"),
    ]


def test_carry_dangling_tails_leaves_real_lines_alone() -> None:
    from cutfinder.adapters.qwen_transcriber import carry_dangling_tails

    cues = [
        _seg(0.0, 3.0, "我们来到这边的"),  # long unpunctuated line: a real break
        _seg(5.0, 6.0, "绿发神社，"),
        _seg(7.0, 8.0, "好多人 Hello"),  # Latin word wider than 2 CJK chars
        _seg(9.0, 10.0, "最后一个外"),  # last cue: nowhere to carry
    ]
    assert carry_dangling_tails(cues) == cues


def test_transcribe_drops_repetition_loop_from_cues(tmp_path, monkeypatch) -> None:
    import numpy as np

    from cutfinder.adapters import qwen_transcriber as qt

    video = tmp_path / "v.mp4"
    video.write_bytes(b"x")
    monkeypatch.setattr(qt, "_extract_audio", lambda p: np.zeros(qt._SR * 10, dtype=np.float32))
    text = "好酷啊" + "哦" * 30 + "我说"

    class _Model:
        def generate(self, seg, text=None, **kw):
            if text is None:
                return _Item(_TEXT, 0, 0)
            return [_Item(c, 0.2 * i, 0.2 * i + 0.2) for i, c in enumerate(_TEXT)]

    _TEXT = text
    t = qt.QwenTranscriber(asr_model="a", aligner_model="b")
    monkeypatch.setattr(t, "_load", lambda repo: _Model())
    monkeypatch.setattr(t, "_speech_spans", lambda audio: [(0.0, 10.0)])

    cues = t.transcribe(video).segments
    assert "哦" not in "".join(c.text for c in cues)
    assert "好酷啊" in "".join(c.text for c in cues)


# ── transcribe: optional LLM segmenter (zh only) ──────────────────

class _FakeSegmenter:
    def __init__(self, reply=None):
        self.calls: list[str] = []
        self._reply = reply

    def split(self, text):
        self.calls.append(text)
        return self._reply


def _segmenter_transcriber(tmp_path, monkeypatch, segmenter):
    import numpy as np

    from cutfinder.adapters import qwen_transcriber as qt

    video = tmp_path / "v.mp4"
    video.write_bytes(b"x")
    monkeypatch.setattr(qt, "_extract_audio", lambda p: np.zeros(qt._SR * 10, dtype=np.float32))
    text = "今天天气很好我们去公园玩"

    class _Model:
        def generate(self, seg, text=None, **kw):
            if text is None:
                return _Item(_TEXT, 0, 0)
            return [_Item(c, 0.2 * i, 0.2 * i + 0.2) for i, c in enumerate(_TEXT)]

    _TEXT = text
    t = qt.QwenTranscriber(asr_model="a", aligner_model="b", segmenter=segmenter)
    monkeypatch.setattr(t, "_load", lambda repo: _Model())
    monkeypatch.setattr(t, "_speech_spans", lambda audio: [(0.0, 5.0)])
    return t, video


def test_transcribe_uses_segmenter_for_zh(tmp_path, monkeypatch) -> None:
    seg = _FakeSegmenter(reply="今天天气很好|我们去公园玩")
    t, video = _segmenter_transcriber(tmp_path, monkeypatch, seg)
    cues = t.transcribe(video, language="zh").segments
    assert seg.calls, "segmenter should be consulted for zh"
    assert [c.text for c in cues] == ["今天天气很好", "我们去公园玩"]


def test_transcribe_skips_segmenter_for_en(tmp_path, monkeypatch) -> None:
    seg = _FakeSegmenter(reply="今天天气很好|我们去公园玩")
    t, video = _segmenter_transcriber(tmp_path, monkeypatch, seg)
    t.transcribe(video, language="en")
    assert seg.calls == []


def test_transcribe_without_segmenter_unchanged(tmp_path, monkeypatch) -> None:
    t, video = _segmenter_transcriber(tmp_path, monkeypatch, None)
    baseline = t.transcribe(video, language="zh").segments
    t2, video2 = _segmenter_transcriber(tmp_path, monkeypatch, _FakeSegmenter(reply=None))
    assert [(c.start_s, c.end_s, c.text) for c in t2.transcribe(video2, language="zh").segments] == [
        (c.start_s, c.end_s, c.text) for c in baseline
    ]
