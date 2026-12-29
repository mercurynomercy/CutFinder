"""Static prompts, tool schemas, and the bilingual message catalog for the
CutDirector.

Kept out of ``director.py`` so that module stays control-flow only: the long
prompt文案 and the EN/ZH progress / agent strings live here, and the director
reaches them through :func:`message` (``self._t`` at the call site).
"""

from __future__ import annotations

from typing import Any

# The director prompt is chosen by video type: a common part plus one type part.
# {aspect}/{target}/{style} (and {description} for "other") are substituted per
# request. Shot *order* is appended to every day prompt (order_strict / order_free).

DIRECTOR_PROMPT_ZH = (
    "你是专业的视频初剪导演。基于已编目素材生成分镜表，精确到片段内 in/out。\n"
    "只使用素材清单里的 clip_id，不要编造。不必用上所有素材，剔除重复和废镜；\n"
    "素材不够时宁可短一些。in/out 不切断句子。\n"
    "用户在对话里提出的要求优先于下面的剪法。\n"
    "B-roll 的放法 placement：cover＝盖在口播上，紧跟在它盖住的那个 A-roll 镜头后面列出，cover_at_s 填开始盖的\n"
    "A-roll 片段内时间（按台词时间戳，选说到画面内容的那一刻）；standalone＝单独成段。\n"
    "cover 可以跨过相邻口播镜头的接缝，不计入总时长。\n"
    "画面比例 {aspect}。{target} 风格/节奏：{style}"
)

DIRECTOR_PROMPT_EN = (
    "You are a professional rough-cut editor. From the cataloged footage, produce a shot list with precise\n"
    "in/out points within each clip.\n"
    "Use only clip_ids from the catalog; never invent one. You do not need every clip: drop repeats and weak\n"
    "shots, and run short rather than pad when footage is thin. Never cut a sentence with an in or out point.\n"
    "What the user asks for in the conversation overrides the cutting style below.\n"
    "B-roll placement: cover = laid over the narration; list it right after the A-roll shot it covers and set\n"
    "cover_at_s to the time inside that A-roll clip where it starts (from the transcript timestamps, the moment\n"
    "the words reach what is shown). standalone = its own place in the timeline. A cover may run across the cut\n"
    "between neighbouring narration shots and adds nothing to the total duration.\n"
    "Aspect ratio: {aspect}. {target} Style/rhythm: {style}"
)

TYPE_PROMPTS_ZH = {
    "vlog": (
        "按拍摄时间讲一段经历，chapter 填拍摄日期。\n"
        "A-roll 是叙事主线：删口误、语气词和重复，多遍录制只留最好的一遍。\n"
        "同一场景的 B-roll 逐个决定放法：画面是在印证正在说的话，就盖在口播上（cover，口播声音继续）；\n"
        "画面或现场声自己在讲故事（进店、上菜、转场、一天的开头和收尾），就单独成段（standalone）。\n"
        "单个 2–5 秒，避开开头结尾的晃动。\n"
        "每天先交代在哪、做什么，结尾留一个收束镜头。\n"
        "某天没有解说时，用 B-roll 按场景变化串起来。"
    ),
    "talking": (
        "目标是把一件事讲清楚，只用说话的画面，chapter 填话题。\n"
        "保留开头引子和结尾总结。删口误、语气词、重来和重复。\n"
        "超时时整段删掉次要内容，不把论点剪碎。\n"
        "默认不用 B-roll，用户明确要求时才加；加时多用 cover 盖在口播上。"
    ),
    "other": (
        "视频类型：{description}。先按这个类型判断结构和节奏。\n"
        "有解说就以解说为主线，印证内容的 B-roll 盖在口播上（cover），自己讲故事的单独成段（standalone）；\n"
        "没有解说就按场景和动作组织画面，"
        "避免连续相似镜头。开头用最能说明主题的画面，结尾要有收束。\n"
        "chapter 填拍摄日期。"
    ),
}

TYPE_PROMPTS_EN = {
    "vlog": (
        "Tell the experience in shooting-time order; set chapter to the shooting date.\n"
        "A-roll is the narrative spine: drop flubs, filler and repeats; keep only the best of several takes.\n"
        "Decide per B-roll shot from the same scene: if the picture illustrates what is being said, lay it over the\n"
        "narration (cover; the voice carries on); if the picture or its own sound tells the story (entering a shop,\n"
        "food arriving, a transition, opening or closing the day), give it its own place (standalone).\n"
        "2-5s each, avoiding the shake at both ends.\n"
        "Open each day by showing where you are and what you are doing; end it on a closing shot.\n"
        "On a day with no narration, link B-roll by how the scene changes."
    ),
    "talking": (
        "The goal is to explain one thing clearly. Use speaking footage only; set chapter to the topic.\n"
        "Keep the opening hook and the closing summary. Drop flubs, filler, restarts and repeats.\n"
        "When over time, drop whole minor passages; do not chop an argument into pieces.\n"
        "Use no B-roll unless the user explicitly asks for it; then mostly lay it over the speech (cover)."
    ),
    "other": (
        "Video type: {description}. Decide structure and rhythm from this type first.\n"
        "With narration, let it lead: B-roll that illustrates the words covers them (cover), B-roll that tells its\n"
        "own story stands alone (standalone). Without narration, organize shots by scene and\n"
        "action, avoiding similar shots back to back. Open on the image that best shows the subject and end with\n"
        "a clear close. Set chapter to the shooting date."
    ),
}

# Critic (task 28 Part B): a single review pass over the already-assembled plan.
# It judges only *subjective* quality (rhythm, narrative flow, A/B-roll balance);
# the duration check stays deterministic in Python. It names shooting dates to
# redo, which the director re-runs through the same per-day merge mechanism.

CRITIC_SYSTEM_PROMPT_ZH = (
    "你是资深视频剪辑指导，负责审片。只评判主观质量：节奏松紧、叙事是否连贯、"
    "A-roll 解说主线与 B-roll 空镜的配比、空镜衔接是否缺位、"
    "盖在口播上（cover）与单独成段（standalone）选得是否合适。"
    "点名需要调整的【拍摄日期】并给出可执行建议；不要改时长（系统会另行校验）。"
    "只指出最关键的几处。"
)

CRITIC_SYSTEM_PROMPT_EN = (
    "You are a senior video editor reviewing an assembled rough cut. Judge only subjective quality:\n"
    "rhythm and pacing, narrative flow, A-roll / B-roll balance, whether coverage is missing, and whether each\n"
    "B-roll rightly covers the narration (cover) or stands alone (standalone).\n"
    "Name shooting dates that need adjustment and give actionable suggestions. Do not change durations.\n"
    "Flag only the most critical issues."
)

CRITIC_SYSTEM_PROMPT_TALKING_ZH = (
    "你是资深视频剪辑指导，负责审口播片。只评判主观质量：是否还有口误、语气词和重复、"
    "是否每处都留了最好的一遍、开头钩子和结尾是否保留、话题章节是否连贯。"
    "点名需要调整的【拍摄日期】并给出可执行建议；不要改时长（系统会另行校验）。"
    "只指出最关键的几处。"
)

CRITIC_SYSTEM_PROMPT_TALKING_EN = (
    "You are a senior video editor reviewing a talking-head rough cut. Judge only subjective quality:\n"
    "leftover flubs, filler or repeats, whether the best take was kept, whether the opening hook and the\n"
    "ending survived, and whether the topic chapters flow.\n"
    "Name shooting dates that need adjustment and give actionable suggestions. Do not change durations.\n"
    "Flag only the most critical issues."
)

CRITIC_SYSTEM_PROMPT_OTHER_ZH = (
    "你是资深视频剪辑指导，负责审片。只评判主观质量：结构和节奏是否符合视频类型、开头是否点题、"
    "有没有连续相似镜头、结尾是否收束。"
    "点名需要调整的【拍摄日期】并给出可执行建议；不要改时长（系统会另行校验）。"
    "只指出最关键的几处。"
)

CRITIC_SYSTEM_PROMPT_OTHER_EN = (
    "You are a senior video editor reviewing an assembled rough cut. Judge only subjective quality:\n"
    "whether structure and rhythm suit the video type, whether the opening shows the subject, similar shots\n"
    "back to back, and whether it ends with a clear close.\n"
    "Name shooting dates that need adjustment and give actionable suggestions. Do not change durations.\n"
    "Flag only the most critical issues."
)

# The critic also sees the type text the director worked from.
CRITIC_STYLE_HEADER = {"zh": "本片应遵循的剪法：\n", "en": "The cut is meant to follow this style:\n"}

# ── Tool schemas (OpenAI function-calling format) ────────────────

TOOLS: list[dict[str, Any]] = [
    {
        "type": "function",
        "function": {
            "name": "search_footage",
            "description": "Search the cataloged footage library for candidate clips in a date range.",
            "parameters": {
                "type": "object",
                "properties": {
                    "date_from": {"type": "string", "description": "ISO date YYYY-MM-DD (inclusive)"},
                    "date_to": {"type": "string", "description": "ISO date YYYY-MM-DD (inclusive)"},
                    "roll": {"type": "string", "enum": ["a", "b"], "description": "a = narrated A-roll, b = B-roll"},
                    "tags": {"type": "array", "items": {"type": "string"}},
                    "query": {"type": "string", "description": "Full-text query over summary/description/transcript"},
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_clip_detail",
            "description": "Get transcript segments (A-roll), existing keyframe cut points, and metadata for one clip.",
            "parameters": {
                "type": "object",
                "properties": {"clip_id": {"type": "integer"}},
                "required": ["clip_id"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "inspect_broll",
            "description": "Look at a B-roll clip's actual frames (vision model) when text metadata is not enough. Use sparingly.",
            "parameters": {
                "type": "object",
                "properties": {"clip_id": {"type": "integer"}},
                "required": ["clip_id"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "emit_plan",
            "description": "Finalize the rough cut as an ordered shot list. Each shot is a sub-clip in/out window.",
            "parameters": {
                "type": "object",
                "properties": {
                    "shots": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "properties": {
                                "clip_id": {"type": "integer"},
                                "roll": {"type": "string", "enum": ["a", "b"]},
                                "in_s": {"type": "number"},
                                "out_s": {"type": "number"},
                                "content": {"type": "string", "description": "台词 or 画面内容"},
                                "rationale": {"type": "string", "description": "用途·理由"},
                                "chapter": {"type": "string", "description": "section / chapter title"},
                                "placement": {
                                    "type": "string", "enum": ["cover", "standalone"],
                                    "description": "B-roll only: cover the preceding A-roll shot, or stand alone",
                                },
                                "cover_at_s": {
                                    "type": "number",
                                    "description": "cover only: time inside that A-roll clip where it starts",
                                },
                            },
                            "required": ["clip_id", "roll", "in_s", "out_s"],
                        },
                    },
                    "note": {
                        "type": "string",
                        "description": "optional: how this cut is built, in 3–5 sentences",
                    },
                    "todo": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": (
                            "optional: things the user must act on — missing shots, "
                            "things to confirm. One short sentence each; omit when there are none."
                        ),
                    },
                    "resolved": {
                        "type": "array",
                        "items": {"type": "integer"},
                        "description": "only when earlier reminders are listed: numbers of those this version settles",
                    },
                },
                "required": ["shots"],
            },
        },
    },
]

# ask_user (task 29/B2): only offered to the per-day agent loop, never to the
# legacy TOOLS list run() uses — a mid-loop pause/resume only exists for the
# per-day generate() path (see director.py's _day_tool_loop).
_ASK_USER_TOOL: dict[str, Any] = {
    "type": "function",
    "function": {
        "name": "ask_user",
        "description": (
            "Pause and ask the user a short clarifying question, when the footage "
            "itself presents a genuine ambiguity the catalog can't resolve on its "
            "own (e.g. two clips that could both be the narrative opener, or "
            "conflicting instructions). Use sparingly — most editorial choices "
            "should be made directly, not deferred to the user."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "question": {"type": "string"},
                "options": {
                    "type": "array", "items": {"type": "string"},
                    "description": "2-4 short choices the user can pick from",
                },
            },
            "required": ["question"],
        },
    },
}

# Tools a per-day worker may call (task 26). It does **not** get search_footage:
# the day's clips are already retrieved deterministically and fed in the prompt,
# so the worker's value-add is deep-diving transcript (get_clip_detail), looking
# at B-roll frames (inspect_broll), and finalizing (emit_plan) — not re-searching.
DAY_TOOLS: list[dict[str, Any]] = [
    t for t in TOOLS if t["function"]["name"] in ("get_clip_detail", "inspect_broll", "emit_plan")
] + [_ASK_USER_TOOL]


# ── bilingual message catalog ────────────────────────────────────
#
# key → (zh, en) template pair. Call :func:`message` (or ``self._t`` in the
# director). Entries that take format params interpolate via ``str.format``;
# entries whose text contains literal ``{ }`` braces (JSON examples) carry **no**
# params so ``.format`` is never run on them — keep that invariant when editing.

_MESSAGES: dict[str, tuple[str, str]] = {
    # progress — staged generate()
    "no_date": ("无日期", "No date"),
    "searching_footage": ("正在检索素材…", "Searching footage…"),
    "no_footage_in_range": (
        "没有在该日期范围找到已编目的素材。请写完整的年月日（例如「用 2016/08/31 的素材」）"
        "——只写 8/31 会按今年推断；也请确认素材已扫描入库。",
        "No cataloged footage in that date range. Give the full year-month-day "
        "(e.g. \"footage from 2016/08/31\") — a bare 8/31 is read as the current year — "
        "and check the footage has been scanned in.",
    ),
    "found_clips_days": (
        "找到 {n} 个片段、共 {days} 天，开始生成…",
        "Found {n} clips across {days} days, generating…",
    ),
    "generating_day": (
        "正在生成第 {idx}/{n} 天（{day}）· 本天 {clips} 个片段",
        "Generating day {idx}/{n} ({day}) · {clips} clips",
    ),
    "day_step": ("第 {idx}/{n} 天（{day}）· {detail}", "Day {idx}/{n} ({day}) · {detail}"),
    "inspected_carry": ("（带入 {n} 条已勘察画面）", "(with {n} inspected frames)"),
    "day_fallback": (
        "第 {idx}/{n} 天（{day}）· 改用快速生成{extra}…",
        "Day {idx}/{n} ({day}) · Falling back to fast generation{extra}…",
    ),
    "day_done": (
        "第 {idx}/{n} 天（{day}）完成 · 已选 {shots} 个镜头",
        "Day {idx}/{n} ({day}) done · {shots} shots selected",
    ),
    "day_failed": (
        "第 {idx}/{n} 天（{day}）生成失败：{reason}", "Day {idx}/{n} ({day}) failed: {reason}",
    ),
    "day_kept": (
        "第 {idx}/{n} 天（{day}）没有生成新结果，保留上一版",
        "Day {idx}/{n} ({day}) produced nothing new; kept the earlier version",
    ),
    "generation_failed": (
        "生成分镜表失败（模型未返回有效结果），请重试或把需求说得更具体。",
        "Shot list generation failed (no valid output). Retry or refine your request.",
    ),
    "no_clips_selected": (
        "模型没有选出可用片段，请重试或调整需求。",
        "No clips selected. Retry or adjust your request.",
    ),
    "shotlist_generated": ("已生成初剪分镜表。", "Rough-cut shot list generated."),
    "dates_skipped": (
        "（{dates} 这些日期生成失败，已在分镜表中标出，可以让我重新生成。）",
        " ({dates} failed and are marked in the shot list; ask me to redo them.)",
    ),
    # why a day failed / why the agent loop fell back
    "fail_empty": ("模型返回空回复", "the model sent an empty reply"),
    "fail_unparseable": ("模型回复无法解析", "the model's reply could not be parsed"),
    "fail_truncated": ("回复超出长度上限被截断", "the reply hit the length limit and was cut off"),
    "fail_error": ("请求出错：{error}", "request failed: {error}"),
    "fail_no_shots": ("没有可用的镜头", "no usable shots"),
    "fail_prose": ("模型只回复了文字", "the model only replied in prose"),
    "fail_rounds": ("超过工具调用轮数", "too many tool rounds"),
    "loop_fell_back": ("逐步生成失败：{reason}", "step-by-step generation failed: {reason}"),
    # critic pass
    "reviewing_cut": ("正在审片…", "Reviewing cut…"),
    "reviewing_again": ("没有得到可用的审片结果，再审一次…", "The review gave no usable result, asking again…"),
    "review_no_result": (
        "这次没有审成：没有得到可用的审片结果，初剪保持原样",
        "Not reviewed: no usable result came back; the cut stays as it was",
    ),
    "review_no_issues": ("审片通过，没有要改的地方", "Review passed, nothing to change"),
    "critic_issue": ("审片意见 · {day}：{issue} → {action}", "Review · {day}: {issue} → {action}"),
    "critic_redo_done": (
        "已按审片意见重做 {day} · 本天 {shots} 个镜头", "Redid {day} per review · {shots} shots",
    ),
    "critic_redo_failed": (
        "按审片意见重做 {day} 失败，保留原来的版本", "Redoing {day} per review failed; kept the earlier version",
    ),
    "redoing_per_critic": ("按审片意见重做 {day}…", "Redoing {day} per critic feedback…"),
    "critic_feedback": (
        "{user_text}\n\n{day} 已经剪好，下面是现在的分镜表：\n{shots}\n\n{remarks}\n"
        "只改审片意见提到的地方，其余镜头原样照抄：不删、不换素材、不改 in/out、不调顺序。"
        "意见里的 #数字 是上面分镜表的行号，不是 clip_id。给出改好后的完整分镜表。",
        "{user_text}\n\n{day} is already cut; this is its current shot list:\n{shots}\n\n"
        "{remarks}\n"
        "Change only what the feedback mentions and copy every other shot as it is: do not drop it, swap its clip, "
        "change its in/out or move it. A #number in the feedback is a row of the list above, not a clip_id. "
        "Return the complete revised shot list.",
    ),
    "critic_reminders": (
        "\n\n上一版留给用户的提醒（这里的 #数字 是 clip_id）：\n{todo}\n"
        '这些提醒会自动保留，不要在 todo 里重复写。只有这次改动真正解决了的，才把编号写进 "resolved"，例如 "resolved": [2]；'
        "没有解决或拿不准的不要写。",
        "\n\nReminders the last version left for the user (here a #number is a clip_id):\n{todo}\n"
        "They are kept automatically, so do not repeat them in todo. Only for those that this change really settles, "
        'put their numbers into "resolved", e.g. "resolved": [2]; leave out any that are open or uncertain.',
    ),
    "no_speech_in_range": (
        "该日期范围内没有口播（有台词）的素材。请换个日期范围，或改剪 vlog。",
        "No speaking footage in that date range. Try other dates, or cut a vlog instead.",
    ),
    # plan digest (critic review)
    "digest_header": (
        "以下是已拼好的初剪分镜表（按拍摄日期分章）。每行是：#行号 素材名 用到的起止秒数 类型 时长 内容。\n"
        "素材名相同只说明出自同一条素材。同一条素材里相连的两段是一个连续镜头，不算重复，不要因此删掉其中一段。",
        "Here is the assembled rough-cut shot list (organized by shooting date). Each line is: #row, clip name, "
        "seconds used, type, length, content.\n"
        "The same name only means the same clip. Two parts of a clip that follow on from each other are one continuous "
        "shot, not a repeat: never drop one of them for that.",
    ),
    "digest_footer": (
        "\n请审阅主观质量（节奏松紧、叙事是否连贯、A-roll 主线与 B-roll 空镜配比、"
        "空镜是否缺位），只输出 JSON："
        '{"revisions": [{"date": "YYYY-MM-DD", "issue": "问题", "action": "可执行的修改建议", '
        '"change": [要改的行号], "drop": [要删掉的行号], "add_speech": false}]}。'
        "提到镜头时写 #行号；只有点名的镜头会被修改，要整条删掉的写进 drop；"
        "确实缺一句口播、要从素材里补时 add_speech 才填 true。"
        "整体良好则 revisions 用空数组。",
        "\nReview subjective quality (rhythm, narrative flow, A-roll / B-roll balance, missing coverage).\n"
        "Output only JSON: "
        '{"revisions": [{"date": "YYYY-MM-DD", "issue": "issue", "action": "suggestion", '
        '"change": [rows to change], "drop": [rows to remove], "add_speech": false}]}.'
        " Name shots by #row; only the shots you name will be changed. Put a shot in drop only if it must go "
        "completely, and set add_speech to true only if a missing line of narration must be added. "
        "Use an empty array if overall fine.",
    ),
    "digest_footer_talking": (
        "\n请审阅主观质量（口误/语气词/重复是否删净、开头钩子和结尾是否保留、话题是否连贯），只输出 JSON："
        '{"revisions": [{"date": "YYYY-MM-DD", "issue": "问题", "action": "可执行的修改建议", '
        '"change": [要改的行号], "drop": [要删掉的行号], "add_speech": false}]}。'
        "提到镜头时写 #行号；只有点名的镜头会被修改，要整条删掉的写进 drop；"
        "确实缺一句口播、要从素材里补时 add_speech 才填 true。"
        "整体良好则 revisions 用空数组。",
        "\nReview subjective quality (leftover flubs / filler / repeats, opening hook and ending, topic flow).\n"
        "Output only JSON: "
        '{"revisions": [{"date": "YYYY-MM-DD", "issue": "issue", "action": "suggestion", '
        '"change": [rows to change], "drop": [rows to remove], "add_speech": false}]}.'
        " Name shots by #row; only the shots you name will be changed. Put a shot in drop only if it must go "
        "completely, and set add_speech to true only if a missing line of narration must be added. "
        "Use an empty array if overall fine.",
    ),
    "digest_footer_other": (
        "\n请审阅主观质量（结构和节奏、开头是否点题、有无连续相似镜头、结尾是否收束），只输出 JSON："
        '{"revisions": [{"date": "YYYY-MM-DD", "issue": "问题", "action": "可执行的修改建议", '
        '"change": [要改的行号], "drop": [要删掉的行号], "add_speech": false}]}。'
        "提到镜头时写 #行号；只有点名的镜头会被修改，要整条删掉的写进 drop；"
        "确实缺一句口播、要从素材里补时 add_speech 才填 true。"
        "整体良好则 revisions 用空数组。",
        "\nReview subjective quality (structure and rhythm, opening, similar shots back to back, closing).\n"
        "Output only JSON: "
        '{"revisions": [{"date": "YYYY-MM-DD", "issue": "issue", "action": "suggestion", '
        '"change": [rows to change], "drop": [rows to remove], "add_speech": false}]}.'
        " Name shots by #row; only the shots you name will be changed. Put a shot in drop only if it must go "
        "completely, and set add_speech to true only if a missing line of narration must be added. "
        "Use an empty array if overall fine.",
    ),
    "digest_day": ("【{day}】", "[{day}]"),
    "digest_same_take": ("（与 #{row} 是同一条素材里相连的一段）", "(carries straight on from #{row} in the same clip) "),
    "digest_cover": ("（盖在口播上，不计时长）", "(cover, adds no time) "),
    # per-day prompt building
    "day_budget": (
        "\n这一天的目标时长约 {lo:.1f}–{hi:.1f} 分钟。",
        "\nTarget duration for this day: ~{lo:.1f}–{hi:.1f} min.",
    ),
    "day_prompt_head": (
        "{user_text}\n\n本次只为【{day}】这一天生成分镜，chapter 一律填 \"{day}\"。{budget}\n\n"
        "该日期可用素材（只能用下列 clip_id）：\n{context}\n\n",
        "{user_text}\n\nGenerate shots only for {day}, chapter = \"{day}\".{budget}\n\n"
        "Available clips for this date (use only these clip_ids):\n{context}\n\n",
    ),
    "day_prompt_head_talking": (
        "{user_text}\n\n本次只处理【{day}】这一天的口播素材，chapter 填每段内容的话题小标题。{budget}\n\n"
        "该日期可用素材（只能用下列 clip_id）：\n{context}\n\n",
        "{user_text}\n\nCut only the speaking footage from {day}; set chapter to each passage's topic title."
        "{budget}\n\nAvailable clips for this date (use only these clip_ids):\n{context}\n\n",
    ),
    "day_prompt_agent_tail": (
        "上面清单里 A-roll 只给了摘要，标 [有台词] 的片段**完整台词分段要用 "
        "get_clip_detail(clip_id) 获取**，再据此把 in/out 落在 segment 边界上。"
        "请**只通过工具推进**：用 get_clip_detail 读取你想用的 A-roll 台词、"
        "必要时用 inspect_broll 现场看 B-roll 画面（尽量少用），"
        "**最后必须调用 emit_plan 工具**给出这一天的最终分镜表，不要用纯文字回答。"
        "emit_plan 的 note 用 3–5 句写这一天的结构，不用列没用上的素材（定稿后会逐条写理由）；todo 每条一句，只写需要用户动手或确认的事"
        "（缺的镜头、要确认的地方），没有就省略。note 和 todo 里提到素材一律写 #clip_id，例如 #12。"
        "如果这一天的素材存在你无法从目录信息判断的真正歧义（而不是你自己该做的创作判断），"
        "可以调用 ask_user 工具向用户提问，但请谨慎使用。",
        "The list above gives only summaries for A-roll. For clips marked [has transcript],\n"
        "**use get_clip_detail(clip_id) to fetch full transcripts**, then set in/out at segment boundaries.\n"
        "**Use tools only**: get_clip_detail for A-roll transcripts, inspect_broll to check B-roll frames (sparingly),\n"
        "and **finally call emit_plan** to submit today's shot list. Do not reply in plain text. "
        "In emit_plan, note covers the day's structure in 3-5 sentences, without listing unused clips (each gets a reason later); todo lists, one sentence "
        "each, only what the user must do or confirm (missing shots, open questions) "
        "and is omitted when there is nothing. In both, name a clip as #clip_id, e.g. #12. "
        "If the day's footage presents a genuine ambiguity you can't resolve from the catalog "
        "(not a creative judgment call you should make yourself), you may call ask_user to ask — "
        "use it sparingly.",
    ),
    "day_prompt_json_tail": (
        "请只输出 JSON，格式：\n"
        '{"note": "可选：这一天怎么剪的", "todo": ["可选：需要用户处理的事"], '
        '"shots": [{"clip_id": 整数, "roll": "a"或"b", '
        '"in_s": 数字, "out_s": 数字, "content": "台词或画面", "rationale": "用途理由", '
        '"placement": "cover"或"standalone"（仅 B-roll）, "cover_at_s": 数字（仅 cover）}]}'
        "\nnote 用 3–5 句写结构，不用列没用上的素材（定稿后会逐条写理由）；todo 每条一句，只写需要用户动手或确认的事"
        "（缺的镜头、要确认的地方），没有就省略。note 和 todo 里提到素材一律写 #clip_id，例如 #12。",
        'Output only JSON, format:\n'
        '{"note": "optional: how this day is cut", "todo": ["optional: something the user must act on"], '
        '"shots": [{"clip_id": int, "roll": "a" or "b",'
        '"in_s": number, "out_s": number, "content": "text or visual", "rationale": "reason", '
        '"placement": "cover" or "standalone" (B-roll only), "cover_at_s": number (cover only)}]}'
        "\nnote: the structure in 3-5 sentences, without listing unused clips (each gets a reason later). todo: one sentence each, only what the user must "
        "do or confirm (missing shots, open questions); omit when there are none. In both, name a clip as #clip_id, e.g. #12.",
    ),
    "day_prompt_json_tail_talking": (
        "请只输出 JSON，格式：\n"
        '{"note": "可选：这一天怎么剪的", "todo": ["可选：需要用户处理的事"], '
        '"shots": [{"clip_id": 整数, "roll": "a", "chapter": "话题小标题", '
        '"in_s": 数字, "out_s": 数字, "content": "台词", "rationale": "用途理由"}]}'
        '\n用户要求加 B-roll 时，它的 roll 填 "b"，并加 "placement"（cover/standalone）和 "cover_at_s"。'
        "\nnote 用 3–5 句写结构，不用列没用上的素材（定稿后会逐条写理由）；todo 每条一句，只写需要用户动手或确认的事"
        "（缺的镜头、要确认的地方），没有就省略。note 和 todo 里提到素材一律写 #clip_id，例如 #12。",
        'Output only JSON, format:\n'
        '{"note": "optional: how this day is cut", "todo": ["optional: something the user must act on"], '
        '"shots": [{"clip_id": int, "roll": "a", "chapter": "topic title",'
        '"in_s": number, "out_s": number, "content": "text", "rationale": "reason"}]}'
        '\nIf the user asked for B-roll, give it roll "b" plus "placement" (cover/standalone) and "cover_at_s".'
        "\nnote: the structure in 3-5 sentences, without listing unused clips (each gets a reason later). todo: one sentence each, only what the user must "
        "do or confirm (missing shots, open questions); omit when there are none. In both, name a clip as #clip_id, e.g. #12.",
    ),
    # shot order (from the request), appended to every day prompt
    "order_strict": (
        "\n【顺序·严格按拍摄时间】（此条优先于其他关于顺序的说明）A-roll（口播）必须严格按拍摄时间先后排列："
        "先拍的口播一定在前，后拍的不能提前（不要把后面的台词挪到开头做钩子）；同一条 A-roll 拆成多个镜头时按 in 点先后。"
        "每段 A-roll 后紧跟与之同场景/同时间段的 B-roll（cover 或 standalone）；没有解说时 B-roll 也按拍摄时间排。素材清单已按拍摄时间排好。\n",
        "\n[Order: strict shooting time] (overrides any other ordering guidance) A-roll (narration) must follow "
        "capture time exactly: earlier narration always comes first, never move a later line up front as a hook; "
        "multiple shots from one A-roll clip go in in-point order. Follow each A-roll with B-roll from the same "
        "scene/time; with no narration, B-roll follows capture time too. The clip list is already sorted by capture time.\n",
    ),
    "order_strict_talking": (
        "\n【顺序·严格按拍摄时间】（此条优先于其他关于顺序的说明）口播必须按拍摄时间先后排列，不要把后面的台词挪到前面；"
        "同一条素材拆成多个镜头时按 in 点先后。\n",
        "\n[Order: strict shooting time] (overrides any other ordering guidance) Keep speech in capture-time "
        "order; never move a later line earlier. Multiple shots from one clip go in in-point order.\n",
    ),
    "order_free": (
        "\n【顺序·可打乱拍摄时间】（此条优先于其他关于顺序的说明）不必拘泥拍摄时间：可以按叙事/主题重新组织这一天的镜头，"
        "例如用最抓人的一句台词或画面开场、把同一话题的口播放在一起。但叙事要连贯，B-roll 仍要配合正在讲的内容。\n",
        "\n[Order: free] (overrides any other ordering guidance) You need not follow capture time: reorganize the "
        "day's shots by narrative/theme, e.g. open with the most gripping line or shot, group narration on the same "
        "topic. Keep the story coherent and keep B-roll matched to what is being said.\n",
    ),
    # context catalog
    "no_capture_time": ("无拍摄时间", "no capture time"),
    "has_transcript_mark": (" [有台词]", " [has transcript]"),
    # system / staged prompt fragments
    "target_duration": ("目标时长 {span} 分钟。", "Target duration: {span} min."),
    "description_fallback": ("（用户未说明）", "(not specified)"),
    "style_fallback": ("（自行把握）", "(at your discretion)"),
    # pre-flight card (§3.15 B1): every missing parameter at once
    "preflight_question": (
        "开始之前请确认：{missing}。点选项或直接打字回答都可以。",
        "Before I start, please confirm: {missing}. Pick options or just type.",
    ),
    "preflight_date_hint": (
        "日期只写月和日会按今年推断。",
        "A bare month/day is read as the current year.",
    ),
    "field_date": ("素材日期", "footage dates"),
    "field_duration": ("目标时长", "target length"),
    "field_type": ("视频类型", "video type"),
    "date_opt_latest": ("最近一次拍摄 {day}（{n} 个片段）", "Most recent shoot {day} ({n} clips)"),
    "date_opt_week": ("最近 7 天（{n} 个片段）", "Last 7 days ({n} clips)"),
    "date_opt_day": ("{day}（{n} 个片段）", "{day} ({n} clips)"),
    "date_range_value": ("{df} 到 {dt}", "{df} to {dt}"),
    "duration_opt": ("{n} 分钟", "{n} minutes"),
    "duration_opt_unlimited": ("时长不限", "Unlimited length"),
    "type_opt_vlog": ("vlog", "vlog"),
    "type_opt_talking": ("口播", "Talking head"),
    "type_opt_other": ("其他", "Other"),
    "type_other_value": ("类型：其他", "Type: other"),
    "type_other_template": ("类型：其他（{}）", "Type: other ({})"),
    "type_other_hint": ("描述一下，例如：产品开箱", "Describe it, e.g. product unboxing"),
    "duration_template": ("时长：{}", "Length: {}"),
    "duration_hint": ("或自己填，例如：2 分钟、90 秒", "Or type it, e.g. 2 minutes, 90 seconds"),
    "field_order": ("镜头顺序（在每一天内）", "shot order (within each day)"),
    "order_opt_strict": ("顺序：按拍摄时间", "Order: shooting time"),
    "order_opt_topic": ("顺序：按话题重排", "Order: by topic"),
    "order_label_strict": ("按拍摄时间", "Shooting time"),
    "order_label_topic": ("按话题(内容)重排", "Reorder by topic"),
    "understanding_request": ("正在理解需求…", "Reading your request…"),
    "queued_dropped": (
        "应用重启了，排队中的消息没有处理，需要的话请重新发送。",
        "The app restarted before the queued message was processed. Send it again if you still need it.",
    ),
    # effects (after the shot list)
    "effects_picking": ("正在找适合加特效的瞬间…", "Looking for moments that deserve an effect…"),
    "effects_rendering": ("正在制作特效 {n}/{total}…", "Making effect {n} of {total}…"),
    "effects_done": ("特效：共 {n} 处", "Effects: {n} in the cut"),
    "effects_failed": ("特效没有加上，分镜表不受影响：{reason}", "No effects were added; the shot list is unaffected: {reason}"),
    "effects_lost": ("{n} 处特效的叠加层文件不见了，已跳过；再发一条消息会重新生成。",
                     "{n} effects were left out because their overlay files are gone. Send another message to make them again."),
    "effects_no_sound": ("这台 Mac 上没有这些 Final Cut Pro 自带音效，已跳过：{names}",
                         "Left out sounds that Final Cut Pro has not installed on this Mac: {names}"),
    # Final Cut Pro
    "fcp_missing": ("没有找到 Final Cut Pro 13 自带的 fcptool。需要安装 Final Cut Pro 13 或更新版本。",
                    "Final Cut Pro's fcptool was not found. Final Cut Pro 13 or later is required."),
    "fcp_no_library": ("这不是 Final Cut Pro 资源库：{path}", "Not a Final Cut Pro library: {path}"),
    "fcp_unreadable": ("读不了资源库“{name}”：{reason}", "Could not read the library “{name}”: {reason}"),
    "fcp_not_sent": ("没有送进资源库“{name}”：{reason}", "Could not add the project to “{name}”: {reason}"),
    "fcp_no_answer": ("Final Cut Pro 没有导入“{project}”。请切到 Final Cut Pro 看看有没有提示窗口，处理后再试一次。",
                      "Final Cut Pro did not import “{project}”. Look for a dialog in Final Cut Pro, then try again."),
    "unused_reasons": ("正在写 {day} 没用上的 {n} 条素材的理由…", "Writing why {n} clips of {day} were left out…"),
    "unused_silent": ("几乎没说话。", "Hardly anything is said."),
    "unused_no_words": ("没有识别到台词。", "No words were recognised."),
    "unused_failed": ("理由没有写完，可以再点一次“补写理由”。原因：{reason}",
                      "The reasons are not complete; you can choose “Write the reasons” again. Why: {reason}"),
    "fcp_sending": ("正在发送到 Final Cut Pro…", "Sending it to Final Cut Pro…"),
    "fcp_sent": ("粗剪已送进 Final Cut Pro：事件“{event}”里的新项目“{project}”，双击它打开。",
                 "The rough cut is in Final Cut Pro: the new project “{project}” in the event “{event}”. Double-click it to open."),
    "fcp_lost": ("Final Cut Pro 导入后这些内容少了或移了位，请检查：{names}", "Final Cut Pro left these out or moved them, please check: {names}"),
    # the assistant
    "assist_reading": ("正在读取 Final Cut Pro 里的最新版本…", "Reading the latest version from Final Cut Pro…"),
    "assist_looking": ("正在看 {start}–{end} 的画面和台词…", "Looking at the picture and lines from {start} to {end}…"),
    "assist_making": ("正在制作特效：{name}…", "Making the effect: {name}…"),
    "assist_help": (
        "现在我能加、换、去掉特效和音效，也能按时间或第几段来删、剪短、切开、挪动画面；按内容找地方剪、换素材、改字幕和调色还不行，项目没有改动。\n"
        "可以这样说：“1:30–1:46 加个特效”“换一个”“1:30 加星星和乌云”“去掉 2:10 特效的花字”“2:10 加一个适合的音效”“删掉 2:10 到 2:15”“第 3 段结尾剪掉 2 秒”“把第 5 段挪到最前面”。"
        "想从头再剪，就说“重新生成粗剪”加上你的要求。",
        "For now I can add, replace and remove effects and sounds, leave out parts of them, and delete, shorten, split or move footage by time or clip number. "
        "I can't yet find what to cut by content, swap footage, or change captions and colour. Nothing was changed.\n"
        "Try “add an effect at 1:30–1:46”, “another one”, “add stars and rain at 1:30”, “remove the caption of the effect at 2:10”, “add a fitting sound at 2:10”, “delete 2:10 to 2:15”, “take 2 seconds off the end of clip 3” or "
        "“move clip 5 to the beginning”. "
        "To start over, say “regenerate the rough cut” and what you want."),
    "remembered": ("记住了：{text}\n可以在“记忆”里查看、修改或删除。", "Remembered: {text}\nSee, change or delete it under Memory."),
    "remember_what": ("要记住什么？请把内容一起写上，比如“记住：我不喜欢震屏”。",
                      "What should I remember? Write it in the message, for example “Remember: I don't like the screen shake”."),
    "habits_used": ("按你的习惯：{list}", "Following your habits: {list}"),
    "assist_with_picture": ("（附了图片，图里是想要的特效）", "(a picture of the wanted effect is attached)"),
    "assist_picture": ("正在看你发的图…", "Looking at your picture…"),
    "assist_picture_close": ("图里是：{seen}。最接近的现有特效是“{name}”。", "The picture shows: {seen}. The closest effect is “{name}”."),
    "assist_picture_differs": ("和图里不同的地方：{what}。", " The difference: {what}."),
    "assist_picture_none": (
        "图里是：{seen}。特效库里没有接近的，所以项目没有改动。\n全新的特效要另外写渲染代码、画原创素材，我在这里做不出来。"
        "震动、推近这类动态效果从截图里看不出来，请直接说名字；也可以说“1:30–1:46 加个特效”，让我从现有的里选。",
        "The picture shows: {seen}. Nothing in the library comes close, so nothing was changed.\n"
        "A new effect needs its own drawing code and original artwork, which I can't make here. "
        "Movement such as a shake or a zoom does not show in a still: name it instead. Or say “add an effect at 1:30–1:46”: I'll choose from what there is."),
    "picture_no_project": (
        "图片只能用来给 Final Cut Pro 项目找特效，粗剪还不会参考图片，所以这条消息没有执行。请先在右边选好项目，或者去掉图片再发一次。",
        "Pictures can only be used to find an effect for a Final Cut Pro project; a rough cut does not use them, so nothing was "
        "done. Choose a project on the right, or send the message without the picture."),
    "assist_ask_range": ("想改哪一段？请告诉我时间，比如 1:30–1:46。", "Which part? Tell me the time, for example 1:30–1:46."),
    "assist_ask_which": ("这里有 {n} 个特效：\n{list}\n要改哪一个？告诉我它的时间或名字就行。",
                         "There are {n} effects here:\n{list}\nWhich one do you mean? Its time or name is enough."),
    "assist_ask_version": ("“{newer}”在上次修改之后又改过。这次要在哪个版本上改？",
                           "“{newer}” was changed after the assistant's last version. Which version should I work on?"),
    "assist_gone": ("事件“{event}”里找不到项目“{project}”。请在右边重新选择项目。",
                    "The project “{project}” is not in the event “{event}”. Choose the project again on the right."),
    "assist_no_last": ("还没有可以换的特效。先说要加在哪一段，比如“1:30–1:46 加个特效”。",
                       "There is no effect to swap yet. Say where to add one first, for example “add an effect at 1:30–1:46”."),
    "assist_last_gone": ("刚才加的特效已经不在“{project}”里了。告诉我时间，我重新加一个。",
                         "The last effect is no longer in “{project}”. Tell me the time and I will add a new one."),
    "assist_none_there": ("{start}–{end} 没有 CutFinder 加的特效，项目没有改动。你自己加的标题和效果我不会动。",
                          "CutFinder has no effect between {start} and {end}; nothing was changed. "
                          "I leave your own titles and effects alone."),
    "assist_past_end": ("项目只有 {end} 长，没有这一段。", "The project is only {end} long."),
    "assist_no_place": ("{start}–{end} 放不下特效，项目没有改动：{why}。", "No effect fits between {start} and {end}; nothing was changed: {why}."),
    "assist_no_fit": ("“{name}”在 {start}–{end} 做不出来，项目没有改动。{needs}可以换一段，或者让我自己挑一个。",
                      "“{name}” does not work between {start} and {end}; nothing was changed. {needs}"
                      "Try another part, or let me choose."),
    "assist_needs": ("它需要：{needs}。", "It needs: {needs}. "),
    "assist_none_left": ("{start}–{end} 能用的特效都试过了，项目没有改动。可以点名要一个，或者换一段。",
                         "Every effect that works between {start} and {end} was tried; nothing was changed. "
                         "Name one, or choose another part."),
    "assist_added": ("加了：{list}", "Added: {list}"),
    "assist_removed": ("去掉了：{list}", "Removed: {list}"),
    "assist_left_out": ("没加上“{name}”：{why}。", "“{name}” was not added: {why}."),
    "assist_none_added": ("都没加上，项目没有改动。\n{list}", "None of them was added; nothing was changed.\n{list}"),
    "assist_fewer": ("只放得下 {n} 个。", "Only {n} fitted."),
    "assist_done": ("新版本：“{project}”（事件“{event}”），双击它打开。原来的“{old}”没有动。",
                    "New version: “{project}” in the event “{event}”. Double-click it to open. “{old}” is unchanged."),
    "assist_zoom_kept": ("“{name}”的推镜你改过，所以留着没动。", "You changed the zoom of “{name}”, so it stayed."),
    "assist_switched_off": ("“{name}”在特效库里关掉了，项目没有改动。打开后再说一次。",
                            "“{name}” is switched off in the effects library; nothing was changed. Switch it on and ask again."),
    # changing an effect
    "assist_changed": ("改了：{list}\n没提到的都没动。", "Changed: {list}\nEverything else about it is as it was."),
    "part_caption": ("花字", "caption"),
    "change_leave_out": ("去掉{name}", "remove {name}"),
    "change_words": ("花字改成“{text}”", "change the caption to “{text}”"),
    "change_colour": ("换颜色", "change the colour"),
    "change_behind": ("把{name}放到人物后面", "put {name} behind the person"),
    "change_it": ("它", "it"),
    "change_nothing_left": ("去掉以后什么也不剩", "nothing would be left of it"),
    "change_cannot": ("“{name}”现在还做不到：{what}。项目没有改动，也没有生成新版本。",
                      "I can't do this to “{name}” yet: {what}. Nothing was changed and no new version was made."),
    "change_what": ("没看出要改“{name}”的哪里，项目没有改动。", "I'm not sure what to change about “{name}”, so nothing was changed."),
    "change_options": ("它能这样改：", "What I can do:"),
    "change_options_words": ("它能这样改（想换花字就直接说“花字改成……”）：", "What I can do (to reword the caption, say “change the caption to …”):"),
    "change_options_colour": ("它能这样改（想换字就直接说“花字改成……”，想换颜色就说“改成粉色”）：",
                              "What I can do (say “change the caption to …” for other words, “make it pink” for another colour):"),
    "assist_no_colour": ("现在只有“花字”能选颜色，这次用的是特效自己的颜色。", "Only “花字” (a plain caption) can have another colour so far; this effect has its own."),
    "change_swap": ("换成别的特效", "Swap it for another effect"),
    "change_remove": ("整个去掉", "Remove the whole effect"),
    "change_unknown": ("“{name}”的制作记录找不到了，没法只改一部分，项目没有改动。可以把它去掉再加一个。",
                       "The record of how “{name}” was made is gone, so a part of it can't be changed. Nothing was changed; you can remove it and add a new one."),
    "change_old": ("“{name}”是以前做的，整个是一个视频，没法只改一部分，项目没有改动。可以把它去掉再加一次，新加的就能分开改。",
                   "“{name}” was made before effects had layers: it is a single video, so a part of it can't be changed. "
                   "Nothing was changed; remove it and add it again, and the new one can be."),
    "change_no_footage": ("“{name}”下面的素材用不了（文件不在，或者是变速、复合片段），没法重画，项目没有改动。",
                          "The footage under “{name}” can't be used (it is offline, retimed or a compound clip), so it can't be drawn again. Nothing was changed."),
    "change_not_here": ("“{name}”在这段画面上做不到：{what}（画面里认不出人，或者字太长）。项目没有改动。",
                        "This does not work for “{name}” in this shot: {what} (no person could be made out, or the words are too long). Nothing was changed."),
    # cutting
    "cut_checking": ("正在核对剪口处的台词…", "Checking what is said at the cuts…"),
    "cut_ask_where": ("想剪哪里？告诉我时间或第几段，比如“删掉 2:10 到 2:15”“第 3 段结尾剪掉 2 秒”。",
                      "Where should I cut? Tell me the time or the clip, for example “delete 2:10 to 2:15” or “take 2 seconds off the end of clip 3”."),
    "cut_no_clip": ("时间线上只有 {n} 段，没有第 {clip} 段。项目没有改动。", "The timeline has only {n} clips, there is no clip {clip}. Nothing was changed."),
    "cut_too_much": ("第 {clip} 段只有 {dur} 秒，剪不了这么多。要整段删掉就说“删掉第 {clip} 段”。项目没有改动。",
                     "Clip {clip} is only {dur} s long, that is too much. To take it out, say “delete clip {clip}”. Nothing was changed."),
    "cut_longer": ("片段暂时只能剪短，还不能放长，项目没有改动。可以在 Final Cut Pro 里拖它的边。",
                   "Clips can only be made shorter for now, not longer. Nothing was changed; drag its edge in Final Cut Pro."),
    "cut_no_move": ("要挪到的地方就在这一段里面或旁边，不用挪。项目没有改动。", "That is where it already is. Nothing was changed."),
    "cut_nothing": ("这样剪什么也不会变，或者会把整条都删掉，所以没有动项目。", "That would change nothing, or delete everything, so nothing was changed."),
    "cut_audition": ("{at} 是一个试演片段，切不开。请先在 Final Cut Pro 里定下试演，再告诉我。项目没有改动。",
                     "There is an audition at {at}, which can't be cut. Finalise it in Final Cut Pro first. Nothing was changed."),
    "cut_ramp": ("{at} 的片段速度有变化（变速曲线），从中间切开会乱。请从它的头尾剪，或者在 Final Cut Pro 里手动剪。项目没有改动。",
                 "The clip at {at} changes speed, so a cut inside it would go wrong. Cut at its ends, or by hand in Final Cut Pro. Nothing was changed."),
    "cut_storyline": ("{at} 上面连着一条次级故事情节，剪口会穿过它，我还处理不了。项目没有改动。",
                      "A connected storyline at {at} would be cut through, which I can't do yet. Nothing was changed."),
    "cut_delete": ("删掉 {start}–{end}（{dur} 秒）", "Delete {start}–{end} ({dur} s)"),
    "cut_delete_gap": ("删掉 {start}–{end}（{dur} 秒），留空，后面不往前移", "Delete {start}–{end} ({dur} s) and leave a gap"),
    "cut_split": ("在 {start} 切开，不删内容", "Split at {start}, nothing is deleted"),
    "cut_insert": ("在 {start} 插入字卡“{name}”（{dur} 秒），后面的往后移", "Put the card “{name}” in at {start} ({dur} s); what follows moves back"),
    "cut_insert_footage": ("在 {start} 插入 {name}（{dur} 秒），后面的往后移",
                           "Put {name} in at {start} ({dur} s); what follows moves back"),
    "insert_version": ("“{newer}”比“{project}”改得更晚。要插进“{newer}”，请先在右边选它；还是要插进“{project}”，就再点一次。",
                       "“{newer}” was changed later than “{project}”. Choose it on the right to insert there, or press the button again to use “{project}”."),
    "insert_none": ("加回的素材都已经在“{project}”里了。", "Everything you added back is already in “{project}”."),
    "insert_no_place": ("找不到该放哪里，没有列进来：{list}。当天的其他镜头都不在“{project}”里。",
                        "Left out because there is no place to go by: {list}. No other shot of that day is in “{project}”."),
    "insert_missing": ("找不到素材文件：{list}", "These files are missing: {list}"),
    "cut_move": ("把 {start}–{end}（{dur} 秒）挪到{to}", "Move {start}–{end} ({dur} s) to {to}"),
    "cut_there_start": ("最前面", "the very beginning"),
    "cut_there_end": ("最后面", "the very end"),
    "cut_there_at": ("现在 {to} 的位置", "what is now {to}"),
    "cut_half": ("剪口 {at} 在一句话中间：“{text}”", "The cut at {at} is in the middle of a sentence: “{text}”"),
    "cut_changed": ("“{project}”刚才又改过，所以按最新的样子重新列了一遍，请再确认。",
                    "“{project}” was changed in the meantime, so here is the list again for how it is now. Please confirm it."),
    "cut_plan": ("准备改 {n} 处，时长 {before} → {after}。确认后才会动手。", "{n} changes, {before} → {after} long. Nothing happens until you confirm."),
    "cut_effects": ("压在剪口上的特效整组去掉：{list}", "Effects on a cut go completely: {list}"),
    "cut_sounds": ("压在剪口上的音效去掉：{list}", "Sounds on a cut go: {list}"),
    "cut_gone": ("跟着去掉：{list}", "Goes with it: {list}"),
    "cut_shortened": ("变短：{list}", "Gets shorter: {list}"),
    "cut_transitions": ("剪口上的 {n} 个转场去掉", "{n} transitions at the cuts go"),
    "cut_music": ("音乐不断开，早一点结束", "The music plays through and ends earlier"),
    "cut_titles": ("{n} 个字幕或标题", "{n} captions or titles"),
    "cut_clips": ("{n} 个连接在上面或下面的片段", "{n} connected clips"),
    "cut_apply": ("应用", "Apply"),
    "cut_cancel": ("取消", "Cancel"),
    "cut_cancelled": ("好，没有改动。", "All right, nothing was changed."),
    "cut_done": ("剪好了：\n{list}", "Done:\n{list}"),
    "cut_ask_readd": ("被剪口碰到的已经去掉：{list}。要在新位置重新加上吗？", "What a cut ran into is gone: {list}. Add it again at its new place?"),
    "cut_readd": ("重新加上", "Add them again"),
    "cut_leave": ("不用", "No"),
    "cut_left": ("好，不加。", "All right, they stay out."),
    "cut_readd_failed": ("“{name}”在新位置做不出来，没有加。", "“{name}” does not work at its new place, so it was left out."),
    "cut_readd_none": ("这些在新位置都加不上，项目没有改动：{list}", "None of these works at its new place, nothing was changed: {list}"),
    "why_compound": ("这里是复合片段、多机位或同步片段", "it is a compound, multicam or synchronised clip"),
    "why_retimed": ("这里变过速", "its speed was changed"),
    "why_no_video": ("这里是照片、空隙或停用的片段", "it is a still, a gap or a disabled clip"),
    "why_hidden": ("主画面被上面的片段盖住了", "another clip covers the main picture"),
    "why_taken": ("已经有特效了，想换就说“换掉它”", "it already has an effect; say “replace it” to swap it"),
    "why_same": ("那里已经有“{name}”了", "“{name}” is already there"),
    "why_alone": ("“{name}”会移动画面或把人放大，和别的特效叠在一起会对不准脸",
                  "“{name}” moves the picture or enlarges the person, so another effect at the same time would miss the face"),
    "why_words": ("“{name}”已经有花字，两行字会叠在一起；可以先去掉它的花字",
                  "“{name}” already has a caption and the words would overlap; take that caption out first"),
    "why_not_here": ("这里做不出来", "it does not work here"),
    "why_transition": ("这里是转场", "there is a transition"),
    "why_short": ("露出来的画面太短", "too little of the picture is visible"),
    "why_offline": ("素材文件不在：{names}", "the footage is offline: {names}"),
    "need_face": ("看得清的正脸", "a clearly visible face"),
    "need_person_mask": ("画面里有人", "a person in the picture"),
    "need_headroom": ("头顶有空位", "room above the head"),
    "need_short_caption": ("1–4 个字的花字", "a caption of 1–4 characters"),
    "need_caption_room": ("不挡脸就能放下字的画面", "room for the words clear of the face"),
    "need_scene": ("相关的 B-roll", "related B-roll"),
    "need_sdr": ("没调过色的 SDR 画面", "SDR footage without colour changes"),
    "need_frame": ("没有缩放、移动或裁剪过的画面", "a picture that was not scaled, moved or cropped"),
    "effect_preview_no_clips": ("预览要用你自己的素材来做，素材库里还没有可用的视频。",
                                "Previews are made from your own footage, and this library has no usable video yet."),
    "effect_preview_no_fit": ("试了 {n} 条素材，画面都不符合这个特效的限制，暂时做不了预览。",
                              "No preview yet: none of the clips tried ({n}) meets this effect's limits."),
    "effect_preview_failed": ("制作预览时出错：{reason}", "Making the preview failed: {reason}"),
    # sounds on the timeline
    "sound_label": ("音效“{name}”", "sound “{name}”"),
    "sound_reaction": ("反应画面“{name}”", "reaction “{name}”"),
    "sound_card": ("字卡“{name}”", "card “{name}”"),
    "sound_only_now": ("只留声音", "sound only"),
    "sound_pictured_now": ("带上画面", "with its picture"),
    "sound_no_picture": ("“{name}”没有画面，项目没有改动。", "“{name}” has no picture; nothing was changed."),
    "card_alone": ("字卡会让片子变长，要先列出来给你确认，请和别的音效分开说。项目没有改动。",
                   "A card makes the video longer, so I list it for you to confirm first. Please ask for it apart from other sounds. Nothing was changed."),
    "card_ask_what": ("没看懂要怎么改，清单还是原来的。可以说“放到第 3 段前面”“换一个”“小声一点”“取消”。",
                      "I didn't get what to change; the list is as before. You can say “before clip 3”, “another one”, “quieter” or “cancel”."),
    "card_shift": ("字卡在两段之间，不能单独早一点晚一点，项目没有改动。可以去掉再插到别处，比如“第 3 段前面插一个{name}”。",
                   "The card sits between two clips and can't start earlier or later; nothing was changed. Remove it and put it in elsewhere, for example “{name} before clip 3”."),
    "sound_ask_what": ("想怎么改音效？比如“1:32 加个鸭子叫”“1:32 的音效换成偷袭”“去掉 1:32 的音效”。",
                       "What should I do with the sound? For example “add a duck quack at 1:32” or “remove the sound at 1:32”."),
    "sound_ask_where": ("想加在哪里？告诉我时间，比如 1:32，或者哪句话，比如“说‘好吃’的时候”。",
                        "Where should it go? Tell me the time, for example 1:32, or what is being said, for example “when she says ‘tasty’”."),
    "sound_ask_which": ("要改哪一个音效？告诉我它的时间或名字：\n{list}", "Which sound do you mean? Its time or name is enough:\n{list}"),
    "sound_said_often": ("“{words}”说了不止一次：{list}。要对准哪一次？告诉我时间。", "“{words}” is said more than once: {list}. Which one? Tell me the time."),
    "sound_not_said": ("没有找到说“{words}”的地方，项目没有改动。可以直接告诉我时间。", "I can't find where “{words}” is said; nothing was changed. You can tell me the time instead."),
    "sound_none_yet": ("音效库还是空的，项目没有改动。先在「音效库」里加几个。", "The sound library is empty; nothing was changed. Add some sounds there first."),
    "sound_none_placed": ("时间线上还没有音效库里的音效，项目没有改动。特效自带的声音和你自己放的声音我不会动。",
                          "There is no sound from the library on the timeline; nothing was changed. I leave the effects' sounds and your own alone."),
    "sound_none_there": ("{at} 附近没有音效库里的音效，项目没有改动。特效自带的声音和你自己放的声音我不会动。",
                         "There is no sound from the library around {at}; nothing was changed. I leave the effects' sounds and your own alone."),
    "sound_switched_off": ("“{name}”在音效库里关掉了，项目没有改动。打开后再说一次。",
                           "“{name}” is switched off in the sound library; nothing was changed. Switch it on and ask again."),
    "sound_no_idea": ("没有挑出合适的音效，项目没有改动。可以直接说名字。", "I found no sound that fits; nothing was changed. You can name one."),
    "sound_last_gone": ("刚才加的音效已经不在“{project}”里了。告诉我时间，我重新加一个。",
                        "The last sound is no longer in “{project}”. Tell me the time and I will add a new one."),
    "sound_adjust_what": ("音效现在能调大小声、早一点晚一点，或者换掉、去掉；别的还不行，项目没有改动。",
                          "A sound can be made louder, quieter, earlier or later, swapped or removed. Nothing else yet; nothing was changed."),
    "sound_louder": ("大声 {db} 分贝", "{db} dB louder"),
    "sound_quieter": ("小声 {db} 分贝", "{db} dB quieter"),
    "sound_later": ("晚 {s} 秒", "{s} s later"),
    "sound_earlier": ("早 {s} 秒", "{s} s earlier"),
    "effect_sound_set": ("好，以后“{effect}”都用“{name}”的声音，代替它自带的音效。已有的项目没有动。",
                         "From now on “{effect}” plays “{name}” instead of its own sounds. Existing projects are unchanged."),
    "effect_sound_reset": ("好，“{effect}”以后用回它自带的音效。已有的项目没有动。",
                           "From now on “{effect}” plays its own sounds again. Existing projects are unchanged."),
    "effect_sound_there": ("这个项目里有 {n} 个“{effect}”：{list}。也换吗？只想换其中一个就说时间。",
                           "This project has {n} of “{effect}”: {list}. Change them too? Say a time for just one."),
    "effect_sound_all": ("都换", "Change them"),
    "effect_sound_leave": ("不用", "No"),
    "effect_sound_left": ("好，项目里的不动。", "All right, the project stays as it is."),
    "effect_sound_which": ("好几个特效的名字都对得上：{list}。要换哪一个？请说全名。", "Several effects match: {list}. Which one? Please say its full name."),
    "effect_sound_unknown": ("音效库里没有找到这个声音，没有改动。说它在音效库里的名字就行。", "I can't find that sound in the sound library; nothing was changed. Use its name there."),
    "effect_sound_now": ("声音换成“{name}”", "now plays “{name}”"),
    "effect_sound_own": ("用回自带的音效", "plays its own sounds again"),
    # sound library
    "sound_no_audio": ("这个文件里没有声音。", "This file has no sound."),
    "sound_silent": ("这个文件从头到尾都是静音。", "This file is silent from start to end."),
    "sound_too_long": ("太长了（{n} 秒，最多 {limit} 秒）。如果里面连着好几个声音，请用「导入合集」。",
                       "Too long ({n} s, the limit is {limit} s). If it holds several sounds, use “Import a collection”."),
    "sound_known": ("音效库里已经有同一段声音：{name}", "The library already has this sound: {name}"),
    "sound_unreadable": ("读不了这个文件。", "This file cannot be read."),
    "sound_collection_too_long": ("合集太长了，最多 {limit} 分钟。", "The collection is too long; the limit is {limit} minutes."),
    "sound_unnamed": ("声音 {n}", "Sound {n}"),
    "sound_in_use": ("Final Cut Pro 项目用过这个音效，删掉会让项目里的它离线。不想再用可以把它关掉。",
                     "A Final Cut Pro project uses this sound and would lose it. Switch it off instead."),
    # agent loop (per-day)
    "accepted_text_shotlist": (
        "助手直接给出文字分镜，已采纳",
        "The assistant gave a text shot list directly — accepted",
    ),
    "director_replied_text": (
        "助手未用工具、直接回了文字：{reply}",
        "The assistant replied in text without tools: {reply}",
    ),
    "nudge_use_tools_prose": (
        "不要用纯文字回复。请**用工具**推进：用 get_clip_detail(clip_id) "
        "查看标了 [有台词] 的 A-roll 片段台词，或直接调用 emit_plan 工具"
        "提交这一天的分镜表（shots 放在工具参数里）。",
        "Do not reply in plain text. **Use tools**: call get_clip_detail(clip_id) "
        "to read transcripts for A-roll clips marked [has transcript], or call emit_plan directly"
        "to submit today's shot list (shots in tool arguments).",
    ),
    "director_thinking": ("助手思路：{reasoning}", "Assistant thinking: {reasoning}"),
    "tool_already_called": (
        "（你已用相同参数调用过该工具，结果同上；请改用已有信息，或直接调用 emit_plan。）",
        "You already called this tool with the same arguments — use what you have, "
        "or call emit_plan directly.",
    ),
    "detail_label_transcript": ("台词", "transcript"),
    "detail_label_visual": ("画面信息", "visual info"),
    "checking_clip": ("查看片段 {label} 的{what}", "Checking {label} {what}"),
    "inspecting_clip": ("查看片段 {label} 的画面", "Inspecting frames for {label}"),
    "nudge_emit_now_day": (
        "你已了解足够。现在**必须**调用 emit_plan 给出这一天的最终分镜表，不要再查看素材。",
        "You have enough context. **Call emit_plan now** to finalize today's shot list."
        " Do not inspect more clips.",
    ),
    "day_ask_user_fallback": (
        "需要你补充一些信息才能继续。",
        "Needs more information from you to continue.",
    ),
    "inspected_findings_header": (
        "导演已现场勘察过以下 B-roll 画面，请优先据此判断其用途（而非仅凭标签）：\n",
        "Director has already inspected the following B-roll frames — use these descriptions first instead of relying only on tags:\n",
    ),
    # autonomous run() loop
    "nudge_emit_now_run": (
        "你已检索足够。现在**必须**调用 emit_plan 给出最终分镜表，"
        "用目前掌握的素材尽力而为，不要再检索。",
        "You have searched enough. **Call emit_plan now** to finalize the shot list, "
        "doing your best with what you have. Do not search further.",
    ),
    "nudge_no_footage_run": (
        "多次检索未找到素材。请直接用文字回复用户：该日期范围内没有"
        "已编目的素材，提示其确认素材已扫描入库或调整日期范围。",
        "No results from multiple searches. Reply directly to the user: no cataloged footage "
        "in this date range; suggest they scan and add clips or adjust the range.",
    ),
    "returned_draft": ("（已返回当前分镜草稿。）", "(Returned current shot list draft.)"),
    "no_footage_round_cap": (
        "没有在该日期范围找到已编目的素材。请写完整的年月日（例如「用 2016/08/31 的素材」）"
        "——只写 8/31 会按今年推断；也请确认素材已扫描入库。",
        "No cataloged footage found in this date range. Give the full year-month-day "
        "(e.g. \"footage from 2016/08/31\") — a bare 8/31 is read as the current year — "
        "and confirm the clips are scanned and added.",
    ),
    "generation_failed_round_cap": (
        "尝试多次仍未能生成分镜表（本地模型的工具调用可能不稳定）。"
        "请重试，或把需求说得更具体一些。",
        "Multiple attempts still failed to produce a shot list — local model tool calls may be unstable. "
        "Retry or provide more specific requirements.",
    ),
    "run_sys_daterange": (
        "素材日期范围 {df} 到 {dt}。",
        "Footage range: {df} to {dt}. ",
    ),
    "run_system_prompt": (
        "你是专业的视频初剪导演。基于已编目的素材库，为用户生成一份精确到片段内 in/out 的"
        "文字分镜表，供其照搬到剪辑软件。\n"
        "结构：以 A-roll（有解说）的句子作为叙事主线，再配 B-roll：画面印证解说就盖在口播上（placement=cover，"
        "紧跟那个 A-roll 镜头列出，cover_at_s 填该片段内开始时间，不计时长），画面自己讲故事就单独成段（standalone）。\n"
        "A-roll 选段以 transcript（台词内容）为主要依据，in/out 落在 segment 边界上，不要依赖已有关键帧切点。\n"
        "工具：search_footage 检索素材，get_clip_detail 取 transcript 分段（A-roll 的"
        " in/out 应落在 segment 边界上），inspect_broll 仅在文本元数据不足时现场看 B-roll 画面（尽量少用、"
        "可批量），最后用 emit_plan 给出最终分镜表。\n"
        "不要自己计算总时长，系统会校验。只使用素材库里真实存在的 clip。\n"
        "画面比例 {aspect}。{target}{date_range}\n",
        "You are a professional rough-cut editor. From the cataloged footage, produce an ordered\n"
        "shot list with precise in/out points for the user to load into their editing software.\n"
        "Structure: A-roll (with narration) forms the narrative spine. B-roll that illustrates the words covers them\n"
        "(placement=cover, listed right after that A-roll shot, cover_at_s = start time inside that clip, adds no\n"
        "duration); B-roll that tells its own story stands alone (placement=standalone).\n"
        "Base A-roll cuts on transcript content; set in/out at segment boundaries, not existing keyframes.\n"
        "Tools: search_footage to find clips, get_clip_detail for transcript segments,\n"
        "inspect_broll only when text metadata is insufficient (sparingly, batchable),\n"
        "finally emit_plan to submit the shot list.\n"
        "Do not compute total duration yourself — the system checks it. Use only real clips from the catalog.\n"
        "Aspect ratio: {aspect}. {target}{date_range}",
    ),
}


def message(key: str, lang: str, /, **kw: Any) -> str:
    """Return the *lang* ("zh"/"en") message for *key*, formatted with *kw*.

    Non-"en" languages get the Chinese text (the director's default). Entries
    with literal ``{ }`` braces must be called without kwargs so ``.format`` is
    skipped and the braces survive verbatim.
    """
    zh, en = _MESSAGES[key]
    template = en if lang == "en" else zh
    return template.format(**kw) if kw else template
