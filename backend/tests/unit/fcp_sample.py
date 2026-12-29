"""A small Final Cut Pro project as an export looks after someone edited CutFinder's rough cut in it.

29.97 fps sequence. Timeline (frames of 1001/30000 s):
  0-300     a.mp4 from frame 30 on (start timecode 100 s), carrying at 90: effect KEY1 (zoom) + sounds, a user title
  300-600   b.mp4, 50 fps, colour graded, with a cover over 360-450
  600-700   compound clip
  700-800   b.mp4 at double speed
  800-860   gap
  860-1000  a.mp4, scaled by the user
"""

from __future__ import annotations

import xml.etree.ElementTree as ET
from fractions import Fraction
from pathlib import Path

from cutfinder.cutplan.fcp_timeline import EffectRecord, Timeline, open_project

F = Fraction(1001, 30000)
KEY1, KEY2 = "0123456789abcdef", "fedcba9876543210"
# Frame 120 of a.mp4 is timeline frame 90.
RECORD = EffectRecord("punch-in", "突然推镜+花字", "太硬了", at_s=float(120 * F), dur_s=1.6,
                      keys=((0.0, 1.0, 0.0, 0.0), (.2, 1.6, 0.0, 8.0), (1.6, 1.0, 0.0, 0.0)),
                      sounds=frozenset({"Impact Knock", "Impact Hit"}))


def t(value: Fraction) -> str:
    return f"{value.numerator}/{value.denominator}s"


def zoom(first: Fraction) -> str:
    rows = "".join(f'<keyframe time="{t(first + n * F)}" value="{{{i}}}" curve="linear"/>' for i, n in enumerate((0, 6, 47)))
    return (f'<adjust-transform><param name="position"><keyframeAnimation>{rows.format("0 0", "0 8", "0 0")}'
            f'</keyframeAnimation><param name="Speed" key="104"/></param><param name="scale"><keyframeAnimation>'
            f'{rows.format("1 1", "1.6 1.6", "1 1")}</keyframeAnimation></param></adjust-transform>')


A0 = Fraction(100)                   # a.mp4's start timecode
HIT = A0 + 120 * F                   # the effect, in a.mp4's own time
SOUNDS = "file:///Library/Audio/Apple%20Loops/Apple/Final%20Cut%20Pro%20Sound%20Effects/Impacts%20%26%20Crashes"

XML = f"""<fcpxml version="1.15"><resources>
<format id="r1" name="FFVideoFormat1080p2997" frameDuration="1001/30000s" width="1920" height="1080"/>
<format id="r2" name="FFVideoFormat1080p50" frameDuration="100/5000s" width="1920" height="1080"/>
<asset id="r3" name="a" start="100s" duration="{t(3000 * F)}" hasVideo="1" format="r1" hasAudio="1">
  <media-rep kind="original-media" src="file:///v/%E7%B4%A0%E6%9D%90/a.mp4"/></asset>
<asset id="r4" name="b" start="0s" duration="60s" hasVideo="1" format="r2" hasAudio="1">
  <media-rep kind="original-media" src="file:///v/b.mp4"/></asset>
<asset id="r5" name="{KEY1}" start="0s" duration="{t(48 * F)}" hasVideo="1" format="r1">
  <media-rep kind="original-media" src="file:///lib/2026-01-01/effects/a/overlays/{KEY1}.mov"/></asset>
<asset id="r6" name="Impact Knock" start="0s" duration="1s" hasAudio="1">
  <media-rep kind="original-media" src="{SOUNDS}/Impact%20Knock.caf"/></asset>
<asset id="r7" name="Laugh" start="0s" duration="1s" hasAudio="1">
  <media-rep kind="original-media" src="{SOUNDS}/Laugh.caf"/></asset>
<effect id="r8" name="Color Correction" uid="FFColorCorrectionEffect"/>
<effect id="r9" name="Basic Title" uid=".../Basic Title.moti"/>
<media id="r10" name="复合"><sequence format="r1" duration="{t(100 * F)}"><spine/></sequence></media>
</resources><library><event name="事件"><project name="项目" uid="X" modDate="2026-01-02 09:00:00 +1100">
<sequence format="r1" duration="{t(1000 * F)}" tcStart="0s" tcFormat="DF"><spine>
<asset-clip ref="r3" name="a" offset="0s" start="{t(A0 + 30 * F)}" duration="{t(300 * F)}" tcFormat="DF">
  {zoom(HIT)}
  <title ref="r9" lane="3" name="我的标题" offset="{t(HIT)}" duration="{t(60 * F)}"/>
  <asset-clip ref="r6" lane="-1" name="Impact Knock" offset="{t(HIT)}" duration="{t(20 * F)}" audioRole="effects"/>
  <asset-clip ref="r5" lane="2" name="{KEY1}" offset="{t(HIT)}" duration="{t(47 * F)}"/>
  <asset-clip ref="r7" lane="-2" name="Laugh" offset="{t(HIT + 2 * F)}" duration="{t(20 * F)}"/>
  <marker start="{t(HIT)}" duration="{t(F)}" value="我的标记"/>
</asset-clip>
<asset-clip ref="r4" name="b" offset="{t(300 * F)}" start="10s" duration="{t(300 * F)}" format="r2" tcFormat="NDF">
  <conform-rate scaleEnabled="0" srcFrameRate="50"/>
  <asset-clip ref="r3" lane="1" name="盖住" offset="{t(10 + 60 * F)}" duration="{t(90 * F)}"/>
  <filter-video ref="r8" name="Color Correction"><param name="Color Global" key="2000" value="0.27 0.7"/></filter-video>
</asset-clip>
<ref-clip ref="r10" name="复合" offset="{t(600 * F)}" duration="{t(100 * F)}"/>
<asset-clip ref="r4" name="快" offset="{t(700 * F)}" duration="{t(100 * F)}" format="r2"><timeMap/></asset-clip>
<gap name="Gap" offset="{t(800 * F)}" start="0s" duration="{t(60 * F)}"/>
<asset-clip ref="r3" name="a" offset="{t(860 * F)}" start="{t(A0 + 1000 * F)}" duration="{t(140 * F)}" tcFormat="DF">
  <adjust-transform scale="1.3 1.3"/>
</asset-clip>
</spine></sequence></project>
<project name="别的" modDate="2026-01-01 09:00:00 +1100"><sequence format="r1"><spine/></sequence></project>
</event></library></fcpxml>"""


def record_of(path: Path, key: str) -> EffectRecord:
    return RECORD if key == KEY1 else EffectRecord()


def sample(xml: str = XML) -> Timeline:
    timeline = open_project(ET.fromstring(xml), "事件", "项目")
    assert timeline is not None
    return timeline


def layered(xml: str = XML, layers: tuple[str, ...] = ("eyes", "stars", "words")) -> str:
    """The project with its effect as several videos, one on top of the other, that share the sound."""
    asset = xml[xml.index('<asset id="r5"'):xml.index('<asset id="r6"')]
    clip = next(line for line in xml.splitlines() if 'ref="r5"' in line)
    assets = "".join(asset.replace('"r5"', f'"r5{n}"').replace(f"{KEY1}.mov", f"{KEY1}-{layer}.mov")
                     for n, layer in enumerate(layers))
    clips = "\n".join(clip.replace('"r5"', f'"r5{n}"').replace('lane="2"', f'lane="{4 + n}"').replace(
        f'name="{KEY1}"', f'name="{layer}"') for n, layer in enumerate(layers))
    return xml.replace(asset, assets).replace(clip, clips)
