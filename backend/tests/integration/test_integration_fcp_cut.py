"""A cut project through the real ``fcptool``, in a library of its own: everything must arrive in its place."""

from __future__ import annotations

import subprocess
import xml.etree.ElementTree as ET
from fractions import Fraction
from pathlib import Path

import pytest

from cutfinder.adapters.fcp_library import FCPTOOL, FcpTool
from cutfinder.cutplan.fcp_cut import Delete, Edit, Move, Split, cut
from cutfinder.cutplan.fcp_edit import as_new_project, lost
from cutfinder.cutplan.fcp_timeline import EffectRecord, open_project

pytestmark = [pytest.mark.integration, pytest.mark.skipif(not FCPTOOL.is_file(), reason="needs Final Cut Pro 13")]
F = Fraction(1001, 30000)


def t(frames: int) -> str:
    return f"{frames * F.numerator}/{F.denominator}s"


@pytest.fixture(scope="module")
def media(tmp_path_factory: pytest.TempPathFactory) -> Path:
    folder = tmp_path_factory.mktemp("media")
    for name, rate, colour in (("one", "30000/1001", "red"), ("two", "50", "blue")):
        subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", f"color={colour}:size=320x180:rate={rate}:duration=30",
                        "-f", "lavfi", "-i", "sine=duration=30", "-pix_fmt", "yuv420p", "-shortest", str(folder / f"{name}.mov")], check=True)
    subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "sine=220:duration=40", str(folder / "music.wav")], check=True)
    return folder


def _project(media: Path) -> str:
    def rep(name: str) -> str:
        return f'<media-rep kind="original-media" src="{(media / name).as_uri()}"/>'

    video = 'hasVideo="1" hasAudio="1" videoSources="1" audioSources="1" audioChannels="1" audioRate="44100"'
    return f"""<fcpxml version="1.13"><resources>
<format id="r1" frameDuration="1001/30000s" width="1920" height="1080" colorSpace="1-1-1 (Rec. 709)"/>
<format id="r2" frameDuration="100/5000s" width="320" height="180" colorSpace="1-1-1 (Rec. 709)"/>
<asset id="a1" name="one" start="0s" duration="{t(890)}" format="r1" {video}>{rep("one.mov")}</asset>
<asset id="a2" name="two" start="0s" duration="29s" format="r2" {video}>{rep("two.mov")}</asset>
<asset id="a3" name="music" start="0s" duration="40s" hasAudio="1" audioSources="1" audioChannels="1" audioRate="44100">{rep("music.wav")}</asset>
<media id="m1" name="C"><sequence format="r1" duration="{t(200)}" tcStart="{t(90000)}"><spine>
  <asset-clip ref="a1" name="in" offset="{t(90000)}" start="{t(300)}" duration="{t(200)}"/></spine></sequence></media>
</resources><event name="E"><project name="P"><sequence format="r1" duration="{t(1000)}" tcStart="0s" tcFormat="NDF"><spine>
<asset-clip ref="a1" name="A" offset="0s" start="{t(30)}" duration="{t(300)}">
  <asset-clip ref="a3" lane="-1" name="song" offset="{t(30)}" duration="{t(1000)}" audioRole="music"/>
  <caption lane="1" name="said" offset="{t(130)}" duration="{t(60)}" role="iTT?captionFormat=ITT.en-US"><text>said</text></caption>
  <marker start="{t(230)}" duration="{t(1)}" value="here"/>
</asset-clip>
<asset-clip ref="a2" name="B" offset="{t(300)}" start="5s" duration="{t(300)}" format="r2">
  <conform-rate scaleEnabled="0" srcFrameRate="50"/>
  <asset-clip ref="a1" lane="1" name="cover" offset="{5 * F.denominator + 100 * F.numerator}/{F.denominator}s" start="{t(500)}" duration="{t(100)}"/>
</asset-clip>
<ref-clip ref="m1" name="C" offset="{t(600)}" duration="{t(200)}"/>
<asset-clip ref="a1" name="D" offset="{t(800)}" start="{t(600)}" duration="{t(200)}"/>
</spine></sequence></project></event></fcpxml>"""


@pytest.mark.parametrize("edits", [
    [Split(150 * F), Split(450 * F), Split(700 * F)],
    [Delete(120 * F, 170 * F), Delete(420 * F, 460 * F), Delete(650 * F, 690 * F)],
    [Delete(120 * F, 170 * F, leave_gap=True), Delete(300 * F, 600 * F)],
    [Move(300 * F, 600 * F, Fraction(0)), Move(850 * F, 900 * F, 200 * F)],
    [Delete(n * 40 * F, (n * 40 + 7) * F) for n in range(25)],
], ids=["split", "delete", "gap", "move", "many"])
def test_everything_arrives_in_its_place(media: Path, tmp_path: Path, edits: list[Edit]) -> None:
    timeline = open_project(ET.fromstring(_project(media)), "E", "P")
    assert timeline is not None
    out = cut(timeline, edits, lambda path, key: EffectRecord())
    document = as_new_project(out.timeline, "E", "P2")
    library = tmp_path / "test.fcpbundle"
    subprocess.run([str(FCPTOOL), "library", "new", str(library)], check=True, capture_output=True)
    arrived = open_project(FcpTool().send(document, library, tmp_path), "E", "P2")
    sent = open_project(document, "E", "P2")
    assert arrived is not None and sent is not None
    assert lost(sent, arrived) == [] and arrived.end == sent.end
    assert len(arrived.clips) == len(sent.clips)          # nothing was put in between either
