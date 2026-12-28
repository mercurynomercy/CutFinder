"""Reading a Final Cut Pro library exported as FCPXML — pure, no I/O."""

from __future__ import annotations

import datetime as _dt
import xml.etree.ElementTree as ET
from dataclasses import dataclass


@dataclass(frozen=True)
class ProjectInfo:
    event: str
    name: str
    modified: str                    # ISO, or "" when unknown


def _iso(value: str) -> str:
    try:
        return _dt.datetime.strptime(value, "%Y-%m-%d %H:%M:%S %z").isoformat()
    except ValueError:
        return ""


def list_projects(root: ET.Element) -> list[ProjectInfo]:
    """Every project of the library, most recently changed first."""
    found = [
        ProjectInfo(event.get("name", ""), project.get("name", ""), _iso(project.get("modDate", "")))
        for event in root.iter("event") for project in event.findall("project")
    ]
    # Same time zone within one export, so the text sorts by time.
    return sorted(found, key=lambda p: p.modified, reverse=True)


def list_events(root: ET.Element) -> list[str]:
    return [event.get("name", "") for event in root.iter("event")]
