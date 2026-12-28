"""FcpTool — Final Cut Pro libraries through the ``fcptool`` that ships with Final Cut Pro 13.

``fcptool`` refuses a library that is open in Final Cut Pro, so the export runs
on a copy of its databases (a few MB, taken with SQLite's online backup). Media
are linked, not copied. The library itself is never written here.
"""

from __future__ import annotations

import os
import shutil
import sqlite3
import subprocess
from pathlib import Path
from urllib.parse import quote

from ..cutplan.prompts import message
from ..ports.fcp import FcpError

FCPTOOL = Path("/Applications/Final Cut Pro.app/Contents/MacOS/fcptool")
_EXPORT_TIMEOUT_S = 300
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
    def __init__(self, ui_language: str = "zh", tool: Path = FCPTOOL) -> None:
        self._lang = ui_language
        self._tool = tool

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


def _reason(done: subprocess.CompletedProcess[str]) -> str:
    """The last thing fcptool said."""
    lines = [line.strip() for line in (done.stderr + "\n" + done.stdout).splitlines() if line.strip()]
    return lines[-1][:200] if lines else f"exit {done.returncode}"
