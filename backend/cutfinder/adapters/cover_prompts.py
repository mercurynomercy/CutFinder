"""Prompts for the cover generator (frame rating and titles)."""

from __future__ import annotations

SCORE_PROMPT_ZH = """你在为一支旅行/生活 Vlog 做拼贴风视频封面选图。下面按顺序给出 {n} 张画面。
请给每张打分（0-10）：
- scenic：适合做整张封面的背景（开阔的风景/场景远景，画面通透，没有大脸特写）
- subject：适合抠出来当封面主角（清晰的人物正面、表情生动、头顶完整、胸部以上、离镜头近；
  同行的几个人都在画面里、挨得近、每张脸都清楚完整时分数更高；任何一人闭眼、嘴巴大张或表情扭曲时不超过 4 分）
- highlight：适合做右侧的小拍立得（美食特写、有代表性的瞬间、细节清楚）
- x：画面主体的水平中心位置，0 是最左，1 是最右
- desc：不超过 15 字的画面描述
画面上如果有字幕、日期水印或大段文字，三项分数都给 0。

只输出 JSON，不要其他内容：
{{"frames": [{{"i": 1, "scenic": 0, "subject": 0, "highlight": 0, "x": 0.5, "desc": ""}}]}}"""

SCORE_PROMPT_EN = """You are picking stills for a collage-style thumbnail of a travel / lifestyle vlog. {n} frames follow in order.
Rate each one (0-10):
- scenic: works as the full background (wide, open scenery or place; no big face close-up)
- subject: works as the cut-out hero (sharp, person facing the camera, lively expression, head fully visible, chest-up, close;
  higher when the people travelling together are all in shot, close together, every face clear and whole; at most 4 if anyone has closed eyes, a gaping mouth or a distorted face)
- highlight: works as a small polaroid inset (food close-up, a representative moment, clear detail)
- x: horizontal centre of the main subject, 0 = left, 1 = right
- desc: description of at most 8 words
If a frame has subtitles, a date stamp or a lot of text, give 0 for all three.

Output JSON only:
{{"frames": [{{"i": 1, "scenic": 0, "subject": 0, "highlight": 0, "x": 0.5, "desc": ""}}]}}"""

TITLE_PROMPT_ZH = """下面是 {count} 张 Vlog 封面各自用的画面（时间、画面描述、该时刻前后的口播）。
请为每张封面各写一组标题，标题必须描述这张封面画面里真实呈现的内容，不要写画面里没有的事。
要求：
- title（主标题）：5-10 个汉字，口语化、有画面感，不标题党；概括该封面背景和小图共同的主题或地点
- subtitle（副标题）：三个亮点用 & 连接，格式“亮点A&亮点B&亮点C”，每个 2-6 个字；三个亮点按顺序分别取自该封面的小图1、小图2、小图3（不足三张就用背景和人物补足），不能出现该封面画面里没有的内容
- 不同封面的标题侧重点不同
{fixed}
只输出 JSON，按封面顺序给出 {count} 组，不要其他内容：
{{"titles": [{{"title": "", "subtitle": ""}}]}}

{scenes}"""

TITLE_PROMPT_EN = """Below are the {count} thumbnails of a vlog, each with the frames it uses (time, description, what was said around then).
Write one title pair per thumbnail. Each must describe what that thumbnail actually shows; never mention anything not in its frames.
Rules:
- title: 2-5 words, conversational and vivid, no clickbait; sums up the theme or place shared by its background and insets
- subtitle: three highlights joined with &, like "Highlight A&Highlight B&Highlight C"; take them from Inset1, Inset2 and Inset3 in that order (use the background and the person to fill in if fewer), nothing that is not in its frames
- different thumbnails take different angles
{fixed}
Output JSON only, {count} pairs in thumbnail order:
{{"titles": [{{"title": "", "subtitle": ""}}]}}

{scenes}"""

MATCH_PROMPT_ZH = """作者给 Vlog 封面定了标题：主标题「{title}」，副标题「{subtitle}」。
下面是候选画面（编号：描述）。挑出最能对应这个标题内容的画面，按贴合度从高到低最多 {limit} 个。
都不贴合就返回空列表。只输出 JSON：{{"frames": [编号]}}

{candidates}"""

MATCH_PROMPT_EN = """The author fixed the vlog cover's title as "{title}" and subtitle as "{subtitle}".
Candidate frames follow (number: description). Pick the ones that best match what the titles talk about, best first, at most {limit}.
Return an empty list if none fit. Output JSON only: {{"frames": [numbers]}}

{candidates}"""

# The half the user typed is fixed; the model writes the other in the same voice.
FIXED_TITLE_ZH = "- 主标题已由作者定为「{value}」，title 原样使用它，副标题要和它语气一致、互相呼应"
FIXED_SUBTITLE_ZH = "- 副标题已由作者定为「{value}」，subtitle 原样使用它，主标题要和它语气一致、互相呼应"
FIXED_TITLE_EN = '- The author fixed the title as "{value}": use it unchanged and write subtitles in the same voice'
FIXED_SUBTITLE_EN = '- The author fixed the subtitle as "{value}": use it unchanged and write titles in the same voice'

SPLIT_PROMPT = """下面的视频封面标题要排成两行。在每个标题里读起来最自然的停顿处插入一个 | ，
不能拆开词语、地名或专有名词，两行长度尽量接近。除了插入 | 之外一个字都不能改。
只输出 JSON，按原顺序：{{"titles": ["前半|后半"]}}

{titles}"""
