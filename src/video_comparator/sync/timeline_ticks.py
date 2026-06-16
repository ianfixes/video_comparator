"""Master timeline tick conversions (session timebase).

Authoritative playback position **T** and sync offset **Δ** are stored as integers in
nanoseconds. UI sliders and labels convert to/from ``float`` seconds at boundaries only.

No CFR ``int(seconds * fps)`` belongs in this module — use ``TimelineController`` scheduling
APIs or ``presentation_ticks`` for per-stream PTS mapping.
"""

from video_comparator.media.video_metadata import VideoMetadata

MASTER_TICKS_PER_SECOND: int = 1_000_000_000


def seconds_to_master_ticks(seconds: float) -> int:
    """Convert seconds to master timeline ticks (truncate toward zero)."""
    return int(seconds * MASTER_TICKS_PER_SECOND)


def master_ticks_to_seconds(ticks: int) -> float:
    """Convert master timeline ticks to seconds for UI display."""
    return ticks / MASTER_TICKS_PER_SECOND


def frame_period_master_ticks(metadata: VideoMetadata) -> int:
    """One nominal frame period in master ticks for ``metadata`` (≥ 1 tick)."""
    if metadata.fps <= 0:
        raise ValueError(f"fps must be > 0, got {metadata.fps}")
    return max(1, seconds_to_master_ticks(1.0 / metadata.fps))
