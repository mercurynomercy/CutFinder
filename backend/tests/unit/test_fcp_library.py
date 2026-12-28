"""Reading Final Cut Pro libraries: databases are copied, media linked, the library left alone."""

from __future__ import annotations

import sqlite3
import xml.etree.ElementTree as ET
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from cutfinder.adapters import fcp_library
from cutfinder.adapters.fcp_library import FcpTool, snapshot
from cutfinder.api.fcp_routes import _build_router
from cutfinder.cutplan.fcp_timeline import ProjectInfo, list_events, list_projects
from cutfinder.ports.fcp import FcpError

XML = """<?xml version="1.0"?>
<!DOCTYPE fcpxml>
<fcpxml version="1.15"><library>
  <event name="甲"><project name="旧" modDate="2026-01-01 10:00:00 +1100"/>
                   <project name="新" modDate="2026-01-02 09:00:00 +1100"/></event>
  <event name="空"/>
</library></fcpxml>"""


def _database(path: Path, value: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(path)
    db.execute("CREATE TABLE t (v TEXT)")
    db.execute("INSERT INTO t VALUES (?)", (value,))
    db.commit()
    db.close()


@pytest.fixture
def library(tmp_path: Path) -> Path:
    """A library with one event, one project and one clip, laid out as Final Cut Pro does."""
    lib = tmp_path / "测试 库.fcpbundle"
    _database(lib / "CurrentVersion.flexolibrary", "library")
    _database(lib / "事件 1" / "CurrentVersion.fcpevent", "event")
    _database(lib / "事件 1" / "项目" / "CurrentVersion.fcpevent", "project")
    (lib / "CurrentVersion.plist").write_text("x")
    (lib / ".lock").touch()
    (lib / "事件 1" / "Render Files").mkdir()
    (lib / "事件 1" / "Render Files" / "CurrentVersion.fcpevent").write_text("cache")
    footage = tmp_path / "clip.mov"
    footage.write_bytes(b"footage")
    (lib / "事件 1" / "Original Media").mkdir()
    (lib / "事件 1" / "Original Media" / "clip.mov").symlink_to(footage)
    (lib / "事件 1" / "Original Media" / "copied.mov").write_bytes(b"inside")
    return lib


def _state(lib: Path) -> dict[str, tuple[bytes, int]]:
    return {str(p.relative_to(lib)): (p.read_bytes(), p.stat().st_mtime_ns) for p in lib.rglob("*") if p.is_file()}


def _tool(tmp_path: Path, script: str) -> Path:
    tool = tmp_path / "fcptool"
    tool.write_text("#!/bin/sh\n" + script)
    tool.chmod(0o755)
    return tool


def test_snapshot_copies_databases_and_links_media(library: Path, tmp_path: Path) -> None:
    before = _state(library)
    copy = tmp_path / "copy.fcpbundle"
    open_elsewhere = sqlite3.connect(library / "事件 1" / "CurrentVersion.fcpevent")  # as Final Cut Pro has it
    open_elsewhere.execute("SELECT * FROM t").fetchall()
    snapshot(library, copy)
    open_elsewhere.close()

    assert _state(library) == before
    for path, value in (("CurrentVersion.flexolibrary", "library"), ("事件 1/CurrentVersion.fcpevent", "event"),
                        ("事件 1/项目/CurrentVersion.fcpevent", "project")):
        assert sqlite3.connect(copy / path).execute("SELECT v FROM t").fetchone() == (value,)
    media = copy / "事件 1" / "Original Media"
    assert (media / "clip.mov").is_symlink() and (media / "clip.mov").resolve() == (tmp_path / "clip.mov").resolve()
    assert (media / "copied.mov").is_symlink() and (media / "copied.mov").read_bytes() == b"inside"
    assert not (copy / ".lock").exists() and not (copy / "事件 1" / "Render Files").exists()


def test_export_runs_on_the_copy(library: Path, tmp_path: Path) -> None:
    (tmp_path / "answer.xml").write_text(XML)
    tool = _tool(tmp_path, f'echo "$@" > "{tmp_path}/args"; mkdir "$5"; cp "{tmp_path}/answer.xml" "$5/Info.fcpxml"')
    work = tmp_path / "work"
    work.mkdir()
    info = FcpTool(tool=tool).export(library, work)
    assert info.read_text() == XML
    args = (tmp_path / "args").read_text()
    assert args.startswith(f"xml export {work}/") and str(library) not in args


def test_failures_are_explained(library: Path, tmp_path: Path) -> None:
    work = tmp_path / "work"
    work.mkdir()
    with pytest.raises(FcpError, match="Final Cut Pro 13"):
        FcpTool(tool=tmp_path / "nope").export(library, work)
    broken = FcpTool(tool=_tool(tmp_path, "echo 'Error: catalog is too new' >&2; exit 1"))
    with pytest.raises(FcpError, match="catalog is too new"):
        broken.export(library, work)
    with pytest.raises(FcpError, match="不是 Final Cut Pro 资源库"):
        broken.export(tmp_path, work)


SEND = """<fcpxml version="1.15"><resources><format id="r1" frameDuration="1/30s"/></resources>
<event name="事件 1"><project name="新版"><sequence format="r1"><spine><gap duration="1s"/></spine></sequence></project></event>
</fcpxml>"""


@pytest.mark.parametrize("is_open", [False, True])
def test_send_adds_a_project(library: Path, tmp_path: Path, is_open: bool) -> None:
    """fcptool imports into a closed library; Final Cut Pro itself is asked when it has the library open."""
    work = tmp_path / "work"
    (work / "export.fcpxmld").mkdir(parents=True)
    (work / "export.fcpxmld" / "Info.fcpxml").write_text("old")
    (work / "export.fcpxmld" / "tracking.data").write_text("t")
    add = f'mkdir -p "{library}/事件 1/新版"; cp "{library}/事件 1/项目/CurrentVersion.fcpevent" "{library}/事件 1/新版/"'
    imported = "echo 'Error: Library permissions error: x' >&2; exit 1" if is_open else add
    tool = _tool(tmp_path, f"""case "$2" in
export) mkdir "$5"; cp "{tmp_path}/work/send.fcpxmld/Info.fcpxml" "$5/Info.fcpxml";;
import) echo "$@" >> "{tmp_path}/imports"; {imported};;
esac""")
    opener = tmp_path / "opener"
    opener.write_text(f'#!/bin/sh\necho "$@" > "{tmp_path}/opened"; {add}\n')
    opener.chmod(0o755)
    root = FcpTool(tool=tool, opener=(str(opener), "-g")).send(ET.fromstring(SEND), library, work)
    assert [p.name for p in list_projects(root)] == ["新版"]
    assert (tmp_path / "opened").exists() == is_open
    sent = work / "send.fcpxmld"
    assert (tmp_path / "imports").read_text() == f"xml import {sent} --into {library}\n"
    assert (sent / "tracking.data").read_text() == "t"
    options = {o.get("key"): o.get("value") for o in ET.parse(sent / "Info.fcpxml").iter("option")}
    assert options == {"library location": library.resolve().as_uri() + "/", "copy assets": "0", "suppress warnings": "1"}


def test_send_reports_when_nothing_arrives(library: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(fcp_library, "_ARRIVAL_TIMEOUT_S", .2)
    monkeypatch.setattr(fcp_library, "_POLL_S", .05)
    for name, script, reason in (("a", "echo 'Library permissions error' >&2; exit 1", "没有导入“新版”"),
                                 ("b", "echo 'bad xml' >&2; exit 1", "bad xml")):
        work = tmp_path / name
        work.mkdir()
        with pytest.raises(FcpError, match=reason):
            FcpTool(tool=_tool(tmp_path, script), opener=("/usr/bin/true",)).send(ET.fromstring(SEND), library, work)


def test_projects_newest_first() -> None:
    root = ET.fromstring(XML)
    assert list_projects(root) == [ProjectInfo("甲", "新", "2026-01-02T09:00:00+11:00"),
                                   ProjectInfo("甲", "旧", "2026-01-01T10:00:00+11:00")]
    assert list_events(root) == ["甲", "空"]


def test_projects_route(tmp_path: Path) -> None:
    class Fake:
        def export(self, library: Path, workdir: Path) -> Path:
            if library.name != "a.fcpbundle":
                raise FcpError("读不了")
            (workdir / "Info.fcpxml").write_text(XML)
            return workdir / "Info.fcpxml"

    app = FastAPI()
    app.include_router(_build_router(SimpleNamespace(fcp=Fake())))
    client = TestClient(app)
    body = client.post("/api/fcp/projects", json={"library": "/x/a.fcpbundle"}).json()
    assert body["events"] == ["甲", "空"]
    assert body["projects"][0] == {"event": "甲", "name": "新", "modified": "2026-01-02T09:00:00+11:00"}
    failed = client.post("/api/fcp/projects", json={"library": "/x/b.fcpbundle"})
    assert failed.status_code == 409 and failed.json()["detail"] == "读不了"
