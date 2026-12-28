"""FcpTool — Final Cut Pro libraries through the ``fcptool`` that ships with Final Cut Pro 13.

``fcptool`` refuses a library that is open in Final Cut Pro, so the export runs
on a copy of its databases (a few MB, taken with SQLite's online backup). Media
are linked, not copied. New projects go in through ``fcptool`` when the library
is closed, and otherwise by handing Final Cut Pro the FCPXML, which names the
library so that it does not ask. Nothing else ever writes to a library.
"""

from __future__ import annotations

import os
import shutil
import sqlite3
import subprocess
import time
import xml.etree.ElementTree as ET
from pathlib import Path
from urllib.parse import quote

from ..cutplan.fcp_timeline import open_project
from ..cutplan.prompts import message
from ..ports.fcp import FcpError

FCPTOOL = Path("/Applications/Final Cut Pro.app/Contents/MacOS/fcptool")
_EXPORT_TIMEOUT_S = 300
_ARRIVAL_TIMEOUT_S = 90.0
_POLL_S = .5
_LOCKED = "permissions error"      # what fcptool says about a library that is open in Final Cut Pro
_MEDIA = "Original Media"
# Everything else in a library is media, caches or lock files.
_SKIPPED = {_MEDIA, "Transcoded Media", "Render Files", "Analysis Files", "__Trash", "__Temp"}


def snapshot(library: Path, copy: Path) -> None:
    """Copy what *library* knows, without its media, to *copy*."""
    for folder, names, files in os.walk(library):
        if _MEDIA in names:
            linked = copy / Path(folder).relative_to(library) / _MEDIA
            linked.mkdir(parents=True)
            for item in (Path(folder) / _MEDIA).iterdir():
                (linked / item.name).symlink_to(item.resolve())
        names[:] = [n for n in names if n not in _SKIPPED]
        for name in files:
            if name != "Settings.plist" and name not in (
                "CurrentVersion.flexolibrary", "CurrentVersion.fcpevent", "CurrentVersion.plist"):
                continue
            source = Path(folder) / name
            target = copy / source.relative_to(library)
            target.parent.mkdir(parents=True, exist_ok=True)
            if name.endswith(".plist"):
                shutil.copyfile(source, target)
                continue
            # Consistent even while Final Cut Pro writes to it.
            reader = sqlite3.connect(f"file:{quote(str(source))}?mode=ro", uri=True, timeout=10)
            writer = sqlite3.connect(target)
            try:
                reader.backup(writer)
            finally:
                writer.close()
                reader.close()


class FcpTool:
    def __init__(self, ui_language: str = "zh", tool: Path = FCPTOOL,
                 opener: tuple[str, ...] = ("/usr/bin/open", "-g", "-a", "Final Cut Pro")) -> None:
        self._lang = ui_language
        self._tool = tool
        self._opener = opener        # -g: Final Cut Pro stays in the background

    def export(self, library: Path, workdir: Path) -> Path:
        self._check(library)
        copy, bundle = workdir / "library.fcpbundle", workdir / "export.fcpxmld"
        try:
            snapshot(library, copy)
        except (OSError, sqlite3.Error) as exc:
            raise FcpError(message("fcp_unreadable", self._lang, name=library.name, reason=exc)) from exc
        done = self._run("xml", "export", str(copy), "--output", str(bundle), timeout=_EXPORT_TIMEOUT_S)
        info = bundle / "Info.fcpxml"
        if done.returncode or not info.is_file():
            raise FcpError(message("fcp_unreadable", self._lang, name=library.name, reason=_reason(done)))
        return info

    def send(self, document: ET.Element, library: Path, workdir: Path) -> ET.Element:
        self._check(library)
        event, project = document.find("event"), document.find("event/project")
        assert event is not None and project is not None
        name = project.get("name", "")
        options = ET.Element("import-options")
        for key, value in (("library location", library.resolve().as_uri() + "/"),
                           ("copy assets", "0"), ("suppress warnings", "1")):
            ET.SubElement(options, "option", key=key, value=value)
        document.insert(0, options)
        bundle = workdir / "send.fcpxmld"
        # Tracking and similar data live in files next to the document.
        exported = workdir / "export.fcpxmld"
        if exported.is_dir():
            shutil.copytree(exported, bundle, ignore=shutil.ignore_patterns("Info.fcpxml"))
        bundle.mkdir(exist_ok=True)
        (bundle / "Info.fcpxml").write_text(
            '<?xml version="1.0" encoding="UTF-8"?>\n<!DOCTYPE fcpxml>\n' + ET.tostring(document, encoding="unicode"),
            encoding="utf-8")
        before = _project_files(library)
        done = self._run("xml", "import", str(bundle), "--into", str(library), timeout=_EXPORT_TIMEOUT_S)
        if done.returncode and _LOCKED in done.stderr + done.stdout:
            done = subprocess.run([*self._opener, str(bundle)], capture_output=True, text=True)
            if not done.returncode and not self._arrived(library, before):
                raise FcpError(message("fcp_no_answer", self._lang, project=name))
        if done.returncode:
            raise FcpError(message("fcp_not_sent", self._lang, name=library.name, reason=_reason(done)))
        for attempt in range(3):            # a new project's databases are written one after another
            check = workdir / f"check{attempt}"
            check.mkdir()
            try:
                root = ET.parse(self.export(library, check)).getroot()
            except FcpError:
                if attempt == 2:
                    raise
            else:
                timeline = open_project(root, event.get("name", ""), name)
                if timeline is not None and timeline.clips:
                    return root
            time.sleep(_POLL_S)
        raise FcpError(message("fcp_no_answer", self._lang, project=name))

    @staticmethod
    def _arrived(library: Path, before: set[Path]) -> bool:
        """Wait until Final Cut Pro has written a project that was not there *before*."""
        end = time.monotonic() + _ARRIVAL_TIMEOUT_S
        while time.monotonic() < end:
            if _project_files(library) - before:
                return True
            time.sleep(_POLL_S)
        return False

    def _check(self, library: Path) -> None:
        if not self._tool.is_file():
            raise FcpError(message("fcp_missing", self._lang))
        if not (library / "CurrentVersion.flexolibrary").is_file():
            raise FcpError(message("fcp_no_library", self._lang, path=library))

    def _run(self, *args: str, timeout: float) -> subprocess.CompletedProcess[str]:
        try:
            return subprocess.run([str(self._tool), *args], capture_output=True, text=True, timeout=timeout)
        except (OSError, subprocess.TimeoutExpired) as exc:
            return subprocess.CompletedProcess(args, 1, "", str(exc))


def _project_files(library: Path) -> set[Path]:
    return set(library.glob("*/*/CurrentVersion.fcpevent"))


def _reason(done: subprocess.CompletedProcess[str]) -> str:
    """The last thing fcptool said."""
    lines = [line.strip() for line in (done.stderr + "\n" + done.stdout).splitlines() if line.strip()]
    return lines[-1][:200] if lines else f"exit {done.returncode}"
