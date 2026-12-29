"""The sound library: cutting files into sounds, adding them, and its API. All media is made up here."""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from PIL import Image

from cutfinder.adapters.sound_cutter import FfmpegSoundCutter
from cutfinder.api.sound_routes import _build_router
from cutfinder.domain.models import TextBox
from cutfinder.pipeline.sound_service import SoundService, name_of
from cutfinder.ports.sounds import SoundUnusable
from cutfinder.sounds.library import PICTURE, POSTER, SOUND, SoundLibrary

pytestmark = pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="needs ffmpeg")

# Three sounds that do not resemble each other, one second apart.
_TONES = ("sin(2*PI*440*t)", "sin(2*PI*(300+900*t)*t)", "random(0)*2-1")
_GREY = {90: "FIRST ONE", 150: "SECOND ONE", 210: "THIRD ONE"}


class Reader:
    """Reads the "name" off a picture's shade, plus a watermark that is always there."""

    def text_boxes(self, paths: list[Path], *, progress: Any = None) -> list[list[TextBox]]:
        out = []
        for path in paths:
            with Image.open(path) as picture:
                shade = picture.convert("L").getpixel((picture.width // 2, picture.height // 2))
            assert isinstance(shade, int)
            name = next((n for g, n in _GREY.items() if abs(shade - g) < 12), "")
            out.append([TextBox(text="maker", y=.9, height=.1)] + ([TextBox(text=name, y=.5, height=.2)] if name else []))
        return out


def _make(out: Path, *args: str) -> Path:
    subprocess.run(["ffmpeg", "-v", "error", "-y", *args, str(out)], check=True, stdin=subprocess.DEVNULL)
    return out


def _sound(out: Path, tone: int = 0, volume: float = .5, dur: float = .6) -> Path:
    """Half a second of silence, the tone, and a second of silence."""
    return _make(out, "-f", "lavfi", "-i", f"aevalsrc='{volume}*({_TONES[tone]})':d={dur}:s=48000",
                 "-af", "adelay=500:all=1,apad=pad_dur=1")


def _collection(folder: Path, picture: bool = True) -> Path:
    """One tone in each of three seconds, with its "name" in the picture."""
    audio = "".join(f"[{n}:a]adelay=200:all=1,apad=whole_dur=1[a{n}];" for n in range(3)) + "[a0][a1][a2]concat=n=3:v=0:a=1[s]"
    inputs = [x for t in _TONES for x in ("-f", "lavfi", "-i", f"aevalsrc='.4*({t})':d=0.5:s=48000")]
    if not picture:
        return _make(folder / "three.wav", *inputs, "-filter_complex", audio, "-map", "[s]")
    shades = "+".join(f"{grey}*between(T,{n},{n + .999})" for n, grey in enumerate(_GREY))
    video = f"[3:v]format=gray,geq=lum='{shades}',format=yuv420p[v]"
    return _make(folder / "three.mp4", *inputs, "-f", "lavfi", "-i", "color=black:s=320x180:r=10:d=3",
                 "-filter_complex", f"{audio};{video}", "-map", "[v]", "-map", "[s]")


@pytest.fixture
def service(tmp_path: Path) -> SoundService:
    return SoundService(SoundLibrary(tmp_path / "sounds"), FfmpegSoundCutter(Reader()))  # type: ignore[arg-type]


def test_silence_goes_and_loudness_is_evened_out(service: SoundService, tmp_path: Path) -> None:
    source = _sound(tmp_path / "duck_quack-112941.mp3", volume=.9)
    before = source.read_bytes()
    loud = service.add(source)
    quiet = service.add(_sound(tmp_path / "quiet.wav", 1, .05))
    assert loud.name == "duck quack" and loud.kind == "sound" and loud.origin == source.name
    assert loud.duration_s == pytest.approx(.6, abs=.08) and loud.origin_s == pytest.approx(.5, abs=.05)
    assert loud.gain_db < 0 < quiet.gain_db
    assert source.read_bytes() == before
    assert not list((service.library.root / "incoming").iterdir())


def test_the_same_recording_is_added_once(service: SoundService, tmp_path: Path) -> None:
    service.add(_sound(tmp_path / "one.wav"))
    service.add(_sound(tmp_path / "other.wav", 2))
    with pytest.raises(SoundUnusable) as again:
        service.add(_sound(tmp_path / "copy.mp3", volume=.2))
    assert "one" in service.explain(again.value)
    assert len(service.library.load()) == 2


def test_a_video_keeps_its_picture_without_the_bars(service: SoundService, tmp_path: Path) -> None:
    service.add(_sound(tmp_path / "just the sound.wav"))   # the same sound without a picture does not get in the way
    video = _make(tmp_path / "video_nice-www_site_com.mp4", "-f", "lavfi", "-i", "testsrc2=s=180x180:r=25:d=1", "-f", "lavfi",
                  "-i", f"aevalsrc='.5*{_TONES[0]}':d=0.6:s=48000", "-af", "adelay=400:all=1", "-vf", "pad=320:180:70:0:black")
    made = service.add(video)
    picture = service.library.file(made, PICTURE)
    assert made.kind == "reaction" and made.name == "nice" and picture and service.library.file(made, POSTER)
    seen = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "stream=codec_type,width,height,duration", "-of",
                           "csv=p=0", str(picture)], capture_output=True, text=True, check=True).stdout
    assert "video,180,180,0.6" in seen and "audio,0.6" in seen


def test_cards_are_told_from_reactions(service: SoundService, tmp_path: Path) -> None:
    card = _make(tmp_path / "video_two_hours_later.mp4", "-f", "lavfi", "-i", "color=gray:s=320x180:r=25:d=0.6",
                 "-f", "lavfi", "-i", "sine=d=0.6")
    assert service.add(card).kind == "card"


@pytest.mark.parametrize("picture", [True, False])
def test_a_collection_is_cut_and_named(service: SoundService, tmp_path: Path, picture: bool) -> None:
    service.add(_sound(tmp_path / "noise.wav", 1, dur=.5))
    pieces = service.split(_collection(tmp_path, picture))
    assert [p.name for p in pieces] == (["First One", "Second One", "Third One"] if picture else ["声音 1", "声音 2", "声音 3"])
    assert [round(p.start_s, 1) for p in pieces] == [.2, 1.2, 2.2]
    assert [p.known for p in pieces] == ["", "noise", ""] and all(p.file.is_file() for p in pieces)
    assert len(service.library.load()) == 1                # nothing is added before the user agrees
    kept = service.keep({pieces[0].key: " 改过的名字 ", pieces[2].key: "", "../x": "no"})
    assert [s.name for s in kept] == ["改过的名字", pieces[2].name]
    assert len(service.library.load()) == 3 and not list((service.library.root / "incoming").iterdir())


def test_what_cannot_be_added_says_why(service: SoundService, tmp_path: Path) -> None:
    text = tmp_path / "notes.txt"
    text.write_text("no sound here")
    cases = {
        "读不了": text,
        "没有声音": _make(tmp_path / "mute.mp4", "-f", "lavfi", "-i", "color=red:s=64x64:d=0.5"),
        "静音": _make(tmp_path / "silent.wav", "-f", "lavfi", "-i", "anullsrc", "-t", "1"),
        "太长了": _make(tmp_path / "long.wav", "-f", "lavfi", "-i", "sine=d=31"),
    }
    for reason, path in cases.items():
        with pytest.raises(SoundUnusable) as problem:
            service.add(path)
        assert reason in service.explain(problem.value)
    assert service.library.load() == []


def test_names_lose_what_download_sites_add() -> None:
    names = ("download_a_few_moments_later_mp4-www_site_com", "video_5_hours_later-www_site_com", "duck-quack-112941", "偷袭", "7")
    assert [name_of(Path(n + ".mp4")) for n in names] == ["a few moments later", "5 hours later", "duck quack", "偷袭", "7"]


def test_the_api(service: SoundService, tmp_path: Path) -> None:
    app = FastAPI()
    app.include_router(_build_router(SimpleNamespace(sounds=service)))
    client = TestClient(app)
    made = client.post("/api/sounds", json={"path": str(_sound(tmp_path / "bell.wav"))}).json()
    assert made["name"] == "bell" and made["file"].endswith(SOUND) and made["picture"] is None
    url = f"/api/sounds/{made['id']}"
    changed = client.put(url, json={"name": "铃声", "aliases": ["bell"], "scenes": ["到了"], "enabled": False}).json()
    assert (changed["name"], changed["aliases"], changed["scenes"], changed["enabled"]) == ("铃声", ["bell"], ["到了"], False)
    assert client.put(url, json={"kind": "card"}).status_code == 422 and client.put(url, json={"name": ""}).status_code == 422
    assert client.get("/api/sounds").json()["sounds"] == [changed]
    failed = client.post("/api/sounds", json={"path": str(tmp_path / "gone.mp3")})
    assert failed.status_code == 422 and "读不了" in failed.json()["detail"]

    pieces = client.post("/api/sounds/split", json={"path": str(_collection(tmp_path))}).json()["pieces"]
    kept = client.post("/api/sounds/keep", json={"names": {pieces[1]["key"]: "滑音"}}).json()["sounds"]
    assert [s["name"] for s in kept] == ["滑音"]

    service.library.change(made["id"], used=True)
    refused = client.delete(url)
    assert refused.status_code == 409 and "离线" in refused.json()["detail"]
    assert client.delete(f"/api/sounds/{kept[0]['id']}").status_code == 200
    assert client.delete("/api/sounds/nope").status_code == 404 and len(service.library.load()) == 1


def test_without_a_library_sounds_are_unavailable() -> None:
    app = FastAPI()
    app.include_router(_build_router(SimpleNamespace(sounds=None)))
    assert TestClient(app).get("/api/sounds").status_code == 503
