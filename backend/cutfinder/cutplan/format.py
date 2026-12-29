"""Pure shot-list rendering — CutPlan → human-readable Markdown.

No I/O: deterministic and easy to golden-test. Groups shots by chapter,
renders one table per chapter, and appends a duration roll-up that flags
when the total misses the requested target window.
"""

from __future__ import annotations

from itertools import groupby

from ..domain.models import CutPlan, FailedDay, Shot

# Output language is Chinese by default (matches the project), but the static
# labels are kept terse so the table stays readable in any editor.
_HEADER = "| 序号 | 日期 | 入–出 | 时长 | 类型 | 文件 | 缩略图 | 内容/台词 | 用途·理由 |"
_DIVIDER = "|---|---|---|---|---|---|---|---|---|"

_ROLL_LABEL = {"a": "A-roll", "b": "B-roll"}


def format_timecode(seconds: float) -> str:
    """Format *seconds* as ``HH:MM:SS.mmm`` (clamped at 0)."""
    s = max(0.0, float(seconds))
    millis = int(round(s * 1000))
    hours, millis = divmod(millis, 3_600_000)
    minutes, millis = divmod(millis, 60_000)
    secs, millis = divmod(millis, 1000)
    return f"{hours:02d}:{minutes:02d}:{secs:02d}.{millis:03d}"


def format_duration(seconds: float) -> str:
    """Format a duration as ``M:SS`` (or ``H:MM:SS`` past an hour)."""
    s = int(round(max(0.0, float(seconds))))
    hours, s = divmod(s, 3600)
    minutes, secs = divmod(s, 60)
    if hours:
        return f"{hours}:{minutes:02d}:{secs:02d}"
    return f"{minutes}:{secs:02d}"


def _escape(text: str) -> str:
    """Escape pipes/newlines so a cell can't break the Markdown table."""
    return text.replace("|", "\\|").replace("\n", " ").strip()


def _shot_row(index: int, shot: Shot, host: int = 0) -> str:
    span = max(0.0, shot.out_s - shot.in_s)
    tc = f"{format_timecode(shot.in_s)} – {format_timecode(shot.out_s)}"
    roll = _ROLL_LABEL.get(shot.roll, shot.roll or "")
    if shot.placement == "cover" and shot.cover_at_s is not None:
        roll += f"（盖在第 {host} 行上，自 {format_timecode(shot.cover_at_s)}）"
    thumb = f"![]({shot.thumb_ref})" if shot.thumb_ref else ""
    return (
        f"| {index} | {_escape(shot.clip_date)} | {tc} | {format_duration(span)} | {roll} "
        f"| {_escape(shot.clip_label)} | {thumb} "
        f"| {_escape(shot.content)} | {_escape(shot.rationale)} |"
    )


def _ordered_chapters(plan: CutPlan) -> list[str]:
    """Chapters in plan order, falling back to first-seen order in shots."""
    if plan.chapters:
        return list(plan.chapters)
    seen: list[str] = []
    for shot in plan.shots:
        ch = shot.chapter or ""
        if ch not in seen:
            seen.append(ch)
    return seen or [""]


def _chapter_groups(plan: CutPlan) -> list[tuple[str, list[Shot]]]:
    """(chapter, shots) pairs in display order.

    口播 chapters are topics, so a title can legitimately come back later;
    grouping consecutive runs keeps the spoken order. Date chapters are unique.
    """
    if plan.video_type == "talking":
        return [(ch, list(run)) for ch, run in groupby(plan.shots, key=lambda s: s.chapter or "")]
    return [
        (chapter, [s for s in plan.shots if (s.chapter or "") == (chapter or "")])
        for chapter in _ordered_chapters(plan)
    ]


def _failed_section(day: FailedDay) -> list[str]:
    return [f"## {day.date}", "", f"**生成失败**：{day.reason}", ""]


def to_shotlist_markdown(plan: CutPlan) -> str:
    """Render *plan* as a chapter-grouped Markdown shot list with a footer."""
    lines: list[str] = []

    index = 1
    host = 0  # row of the last shot on the primary storyline
    failed = sorted(plan.failed_days, key=lambda f: f.date)
    for chapter, shots in _chapter_groups(plan):
        if not shots:
            continue
        while failed and failed[0].date < shots[0].clip_date:
            lines += _failed_section(failed.pop(0))
        lines.append(f"## {chapter}" if chapter else "## 未分章")
        lines.append("")
        lines.append(_HEADER)
        lines.append(_DIVIDER)
        for shot in shots:
            if shot.placement != "cover":
                host = index
            lines.append(_shot_row(index, shot, host))
            index += 1
        lines.append("")

    for day in failed:
        lines += _failed_section(day)

    # Duration roll-up footer.
    total = format_duration(plan.total_s)
    if plan.target_min_s is not None and plan.target_max_s is not None:
        target = f"{format_duration(plan.target_min_s)}–{format_duration(plan.target_max_s)}"
        if plan.within_target:
            lines.append(f"**总时长：{total}**（目标 {target} ✓）")
        else:
            lines.append(f"**总时长：{total}**（目标 {target} ⚠️ 未命中目标时长）")
    else:
        lines.append(f"**总时长：{total}**")

    if plan.note:
        lines.append("")
        lines.append(plan.note)

    todo = [(n.date, t) for n in plan.day_notes for t in n.todo]
    if todo:
        lines += ["", "## 需要你处理", ""]
        lines += [f"- {date}：{t}" for date, t in todo]
    notes = [n for n in plan.day_notes if n.text]
    if notes:
        lines += ["", "## 导演笔记"]
        for n in notes:
            lines += ["", f"**{n.date}**", "", n.text]

    return "\n".join(lines).rstrip() + "\n"
