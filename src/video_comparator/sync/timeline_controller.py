"""Timeline and synchronization controller.

Responsibilities:
- Single source of truth for master position **T** and sync offset **Δ** (integer nanosecond ticks)
- Resolves per-video presentation instants for decode/scheduling

API tiers:
- **Scheduling (authoritative):** ``get_master_position_ticks``, ``set_master_position_ticks``,
  ``get_sync_offset_ticks``, ``set_sync_offset_ticks``, ``adjust_sync_offset_ticks``,
  ``advance_master_by_frame_period``, ``step_target_pts_video1``,
  ``propagate_master_from_video1_pts``, ``reconcile_master_from_video1_pts``,
  ``master_ticks_from_video1_pts``, ``get_resolved_time_video*``,
  ``get_resolved_pts_ticks_video*``, ``get_target_pts_ticks``, ``get_effective_range_ticks``.
  Downstream decode/cache must use resolved PTS ticks or times from these APIs only.
- **UI boundary:** ``current_position`` / ``set_position`` (float seconds), ``sync_offset_frames``,
  ``increment_sync_offset`` / ``decrement_sync_offset`` / ``set_sync_offset`` (frame-labeled nudges
  at the **video 1** nominal rate, converted to tick **Δ** once).
"""

from typing import Optional, Tuple

from video_comparator.media.video_metadata import VideoMetadata
from video_comparator.sync.presentation_ticks import (
    presentation_pts_ticks_from_seconds,
    presentation_seconds_from_pts_ticks,
)
from video_comparator.sync.timeline_ticks import (
    frame_period_master_ticks,
    master_ticks_to_seconds,
    seconds_to_master_ticks,
)


class TimelineError(Exception):
    """Base exception for timeline controller errors."""


class InvalidPositionError(TimelineError):
    """Raised when a position is invalid (malformed or otherwise unusable)."""


class OutOfRangeError(InvalidPositionError):
    """Raised when a position lies outside the effective navigable range.

    Subclasses :class:`InvalidPositionError` so callers may catch either the specific
    out-of-range case or the broader invalid-position category.
    """


class TimelineController:
    """Manages master timeline **T**, sync offset **Δ**, and per-video resolved instants.

    See module docstring for scheduling vs legacy display APIs.
    """

    def __init__(
        self,
        metadata_video1: VideoMetadata,
        metadata_video2: VideoMetadata,
    ) -> None:
        """Initialize timeline controller with metadata for both videos."""
        self.metadata_video1: VideoMetadata = metadata_video1
        self.metadata_video2: VideoMetadata = metadata_video2
        self._master_position_ticks: int = 0
        self._sync_offset_ticks: int = 0

    @property
    def current_position(self) -> float:
        """Master timeline position in seconds (UI shim)."""
        return master_ticks_to_seconds(self._master_position_ticks)

    @current_position.setter
    def current_position(self, timestamp: float) -> None:
        self.set_position(timestamp)

    @property
    def sync_offset_frames(self) -> int:
        """UI shim: **Δ** in **video 1** nominal frame units (authoritative value is tick **Δ**)."""
        period = frame_period_master_ticks(self.metadata_video1)
        if period <= 0:
            return 0
        return self._sync_offset_ticks // period

    @sync_offset_frames.setter
    def sync_offset_frames(self, offset_frames: int) -> None:
        self.set_sync_offset(offset_frames)

    def get_master_position_ticks(self) -> int:
        """Authoritative master timeline position **T** (nanosecond ticks)."""
        return self._master_position_ticks

    def get_sync_offset_ticks(self) -> int:
        """Authoritative sync offset **Δ** (nanosecond ticks)."""
        return self._sync_offset_ticks

    def set_master_position_ticks(self, ticks: int) -> None:
        """Set master position from integer ticks (clamped to effective range)."""
        min_ticks, max_ticks = self.get_effective_range_ticks()
        if ticks < min_ticks or ticks > max_ticks:
            raise OutOfRangeError(f"Position ticks {ticks} out of range [{min_ticks}, {max_ticks}]")
        self._master_position_ticks = ticks

    def set_sync_offset_ticks(self, offset_ticks: int) -> None:
        """Set sync offset **Δ** in master ticks."""
        self._sync_offset_ticks = offset_ticks

    def adjust_sync_offset_ticks(self, delta_ticks: int) -> None:
        """Adjust **Δ** by ``delta_ticks``."""
        self._sync_offset_ticks += delta_ticks

    def _clamp_to_effective_range(self, ticks: int) -> int:
        """Clamp ``ticks`` to the effective navigable master range."""
        min_ticks, max_ticks = self.get_effective_range_ticks()
        return max(min_ticks, min(max_ticks, ticks))

    def advance_master_by_frame_period(self, *, reverse: bool = False) -> None:
        """Step **T** by one reference frame period (video 1 nominal rate)."""
        delta = frame_period_master_ticks(self.metadata_video1)
        if reverse:
            delta = -delta
        self._master_position_ticks = self._clamp_to_effective_range(self._master_position_ticks + delta)

    def master_ticks_from_video1_pts(self, pts_ticks: int) -> int:
        """Master ticks **T** corresponding to a video 1 stream PTS (PTS-first step mapping)."""
        seconds = presentation_seconds_from_pts_ticks(
            pts_ticks,
            self.metadata_video1,
            stream_start_pts=self.metadata_video1.stream_start_pts,
        )
        return seconds_to_master_ticks(seconds)

    def step_target_pts_video1(
        self,
        *,
        reverse: bool = False,
        next_pts: Optional[int] = None,
        prev_pts: Optional[int] = None,
    ) -> int:
        """Lattice-led video 1 target PTS for one frame step.

        Uses the delivered lattice neighbour (``next_pts`` forward, ``prev_pts`` backward) when
        known; otherwise falls back to advancing **T** by ±1 video 1 nominal frame period and
        mapping that instant to video 1 PTS.
        """
        neighbour = prev_pts if reverse else next_pts
        if neighbour is not None:
            return neighbour
        delta = frame_period_master_ticks(self.metadata_video1)
        if reverse:
            delta = -delta
        fallback_ticks = self._clamp_to_effective_range(self._master_position_ticks + delta)
        return presentation_pts_ticks_from_seconds(
            master_ticks_to_seconds(fallback_ticks),
            self.metadata_video1,
            stream_start_pts=self.metadata_video1.stream_start_pts,
        )

    def propagate_master_from_video1_pts(self, target_pts_v1: int) -> None:
        """Set master **T** from a chosen video 1 target PTS (clamped to the effective range)."""
        self._master_position_ticks = self._clamp_to_effective_range(self.master_ticks_from_video1_pts(target_pts_v1))

    def reconcile_master_from_video1_pts(self, delivered_pts_v1: int) -> None:
        """Reconcile master **T** once from video 1's delivered PTS, only when it differs from **T**."""
        ticks = self._clamp_to_effective_range(self.master_ticks_from_video1_pts(delivered_pts_v1))
        if ticks != self._master_position_ticks:
            self._master_position_ticks = ticks

    def get_effective_range(self) -> Tuple[float, float]:
        """Effective navigable master range in seconds (UI boundary).

        Clamps **T** so both resolved instants stay in range: video 1 needs ``0 ≤ T ≤ d1`` and
        video 2 needs ``0 ≤ T + Δ ≤ d2`` (Spec *Comparison clock* overlap). With offset Δ this is
        ``[max(0, -Δ), min(d1, d2 - Δ)]``. When a video is not loaded (duration 0), sync is disabled
        and the range spans the loaded video.
        """
        d1 = self.metadata_video1.duration
        d2 = self.metadata_video2.duration

        if d1 <= 0 or d2 <= 0:
            return (0.0, max(d1, d2))

        offset_seconds = master_ticks_to_seconds(self._sync_offset_ticks)
        min_position = max(0.0, -offset_seconds)
        max_position = max(min_position, min(d1, d2 - offset_seconds))
        return (min_position, max_position)

    def get_effective_range_ticks(self) -> Tuple[int, int]:
        """Effective navigable master range in master ticks."""
        min_s, max_s = self.get_effective_range()
        return seconds_to_master_ticks(min_s), seconds_to_master_ticks(max_s)

    def set_position(self, timestamp: float) -> None:
        """Set master timeline position from UI seconds."""
        min_position, max_position = self.get_effective_range()
        if timestamp < min_position or timestamp > max_position:
            raise OutOfRangeError(f"Position {timestamp} out of range [{min_position}, {max_position}]")
        self._master_position_ticks = seconds_to_master_ticks(timestamp)

    def set_metadata_video1(self, metadata: VideoMetadata) -> None:
        self.metadata_video1 = metadata

    def set_metadata_video2(self, metadata: VideoMetadata) -> None:
        self.metadata_video2 = metadata

    def set_sync_offset(self, offset_frames: int) -> None:
        """Set **Δ** from a frame count at **video 1**'s nominal rate (converted to ticks once)."""
        period = frame_period_master_ticks(self.metadata_video1)
        self._sync_offset_ticks = offset_frames * period

    def clamp_current_position_to_effective_range(self) -> None:
        self._master_position_ticks = self._clamp_to_effective_range(self._master_position_ticks)

    def increment_sync_offset(self) -> None:
        """Nudge **Δ** forward by one frame period at **video 1**'s nominal rate."""
        self._sync_offset_ticks += frame_period_master_ticks(self.metadata_video1)

    def decrement_sync_offset(self) -> None:
        """Nudge **Δ** backward by one frame period at **video 1**'s nominal rate."""
        self._sync_offset_ticks -= frame_period_master_ticks(self.metadata_video1)

    def get_resolved_time_video1(self) -> float:
        """Resolved presentation time for video 1 (= **T**)."""
        return master_ticks_to_seconds(self._master_position_ticks)

    def get_resolved_time_video2(self) -> float:
        """Resolved presentation time for video 2 (= **T + Δ**)."""
        return master_ticks_to_seconds(self._master_position_ticks + self._sync_offset_ticks)

    def get_resolved_pts_ticks_video1(self) -> int:
        """Scheduling: stream PTS ticks for video 1 at resolved instant **T**."""
        return presentation_pts_ticks_from_seconds(
            self.get_resolved_time_video1(),
            self.metadata_video1,
            stream_start_pts=self.metadata_video1.stream_start_pts,
        )

    def get_resolved_pts_ticks_video2(self) -> int:
        """Scheduling: stream PTS ticks for video 2 at resolved instant **T + Δ**."""
        return presentation_pts_ticks_from_seconds(
            self.get_resolved_time_video2(),
            self.metadata_video2,
            stream_start_pts=self.metadata_video2.stream_start_pts,
        )

    def get_target_pts_ticks(self) -> Tuple[int, int]:
        """Scheduling: per-stream PTS targets ``(target_pts_v1, target_pts_v2)`` for current (**T**, **Δ**).

        Single derivation point so ``PlaybackController`` never re-maps PTS targets itself
        (Architecture *Layer 1*; video 1 at **T**, video 2 at **T + Δ**).
        """
        return (self.get_resolved_pts_ticks_video1(), self.get_resolved_pts_ticks_video2())

    def get_resolved_times(self) -> Tuple[float, float]:
        return (self.get_resolved_time_video1(), self.get_resolved_time_video2())
