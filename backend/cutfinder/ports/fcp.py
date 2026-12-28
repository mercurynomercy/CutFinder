"""Port for reading and writing Final Cut Pro libraries."""

from __future__ import annotations

from pathlib import Path
from typing import Protocol


class FcpError(RuntimeError):
    """Final Cut Pro or its library cannot be used; worded for the user."""


class FinalCut(Protocol):
    def export(self, library: Path, workdir: Path) -> Path:
        """Write the whole library as FCPXML into *workdir* → the ``Info.fcpxml``. The library is only read."""
