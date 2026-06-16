"""Map anchor-relative presentation seconds to stream PTS ticks (integers).

Float seconds are converted once at scheduling boundaries (timeline → prefill/decode).
Cache and prefill use integer PTS ticks only; they never compare float seconds for identity.

Used by ``TimelineController.get_resolved_pts_ticks_video*`` — the scheduling path from
master **T** / **Δ** to decode targets.
"""

from dataclasses import dataclass

from video_comparator.media.video_metadata import VideoMetadata


@dataclass(frozen=True)
class PtsRange:
    """Bounded inclusive PTS interval ``[start_pts, end_pts]`` in one stream's tick domain.

    The L1-owned unit a :class:`~video_comparator.cache.prefill_strategy.PrefillStrategy`
    emits and ``FrameCache`` / ``VideoDecoder`` map to KDS work. Both endpoints are inclusive
    integer PTS ticks; ``start_pts == end_pts`` is a valid single-picture range.
    """

    start_pts: int
    end_pts: int

    def __post_init__(self) -> None:
        if self.start_pts > self.end_pts:
            raise ValueError(f"PtsRange start_pts {self.start_pts} must be <= end_pts {self.end_pts}")


def nominal_frame_period_pts_ticks(metadata: VideoMetadata) -> int:
    """Nominal one-frame step in stream PTS ticks (≥ 1)."""
    if metadata.time_base <= 0 or metadata.fps <= 0:
        raise ValueError("metadata must have positive time_base and fps")
    return max(1, int(round((1.0 / metadata.fps) / metadata.time_base)))


def presentation_pts_ticks_from_seconds(
    presentation_seconds: float,
    metadata: VideoMetadata,
    *,
    stream_start_pts: int = 0,
) -> int:
    """Convert anchor-relative presentation seconds to stream PTS ticks.

    ``stream_start_pts`` must be ``VideoMetadata.stream_start_pts`` (stream ``start_time``)
    so scheduling keys match decoded ``presentation_key`` values (``int(frame.pts)``).

    Selection at decode time uses integer PTS inequality (last picture with PTS ≤ target),
    not float equality.
    """
    if presentation_seconds < 0.0:
        return stream_start_pts
    # Round so one nominal frame period (e.g. master tick 33333333 ns at 30 fps) advances PTS by one step.
    return stream_start_pts + int(round(presentation_seconds / metadata.time_base))


def presentation_seconds_from_pts_ticks(
    pts_ticks: int,
    metadata: VideoMetadata,
    *,
    stream_start_pts: int = 0,
) -> float:
    """Anchor-relative presentation seconds for a stream PTS tick value.

    Inverse of :func:`presentation_pts_ticks_from_seconds`; used to propagate/reconcile master
    **T** from a stream's PTS during PTS-first frame step. Clamped at zero so PTS values below the
    anchor map to the timeline start.
    """
    return max(0.0, (pts_ticks - stream_start_pts) * metadata.time_base)
