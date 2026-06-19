"""Parse REPL ``info`` responses into structured snapshots."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Optional

_TIME_FRAME_RE = re.compile(r"Time:\s*([0-9.]+)s\s*/\s*Frame:\s*(-?\d+)")


@dataclass(frozen=True)
class PaneSnapshot:
    time_seconds: Optional[float]
    frame: Optional[int]


@dataclass(frozen=True)
class InfoSnapshot:
    timeline_slider_ms: Optional[int]
    timeline_label: str
    offset_slider_frames: Optional[int]
    offset_label: str
    video1: PaneSnapshot
    video2: PaneSnapshot
    playback_state: Optional[str]


def parse_info_response(response: str) -> Optional[InfoSnapshot]:
    """Parse a multi-line ``info`` OK block; return None if not an info response."""
    if not response.startswith("OK:"):
        return None
    if "playback_state=" not in response:
        return None
    lines = response.splitlines()
    if len(lines) < 2:
        return None

    timeline_slider_ms: Optional[int] = None
    timeline_label = ""
    offset_slider_frames: Optional[int] = None
    offset_label = ""
    playback_state: Optional[str] = None
    v1 = PaneSnapshot(None, None)
    v2 = PaneSnapshot(None, None)
    section: Optional[str] = None

    for raw in lines[1:]:
        line = raw.strip()
        if line == "video1:":
            section = "v1"
            continue
        if line == "video2:":
            section = "v2"
            continue
        if line.startswith("timeline_slider_ms="):
            timeline_slider_ms = int(line.split("=", 1)[1])
        elif line.startswith("timeline_label="):
            timeline_label = line.split("=", 1)[1].strip("'")
        elif line.startswith("offset_slider_frames="):
            offset_slider_frames = int(line.split("=", 1)[1])
        elif line.startswith("offset_label="):
            offset_label = line.split("=", 1)[1].strip("'")
        elif line.startswith("playback_state="):
            playback_state = line.split("=", 1)[1]
        elif line.startswith("Time:"):
            match = _TIME_FRAME_RE.search(line)
            if match and section == "v1":
                v1 = PaneSnapshot(float(match.group(1)), int(match.group(2)))
            elif match and section == "v2":
                v2 = PaneSnapshot(float(match.group(1)), int(match.group(2)))

    return InfoSnapshot(
        timeline_slider_ms=timeline_slider_ms,
        timeline_label=timeline_label,
        offset_slider_frames=offset_slider_frames,
        offset_label=offset_label,
        video1=v1,
        video2=v2,
        playback_state=playback_state,
    )
