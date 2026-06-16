"""Stubs for mocked FrameCache playback fetch methods in unit tests."""

from unittest.mock import MagicMock

import numpy as np

from video_comparator.cache.frame_result import FrameResult
from video_comparator.common.types import FrameRequestStatus


def stub_playback_frame_result(
    presentation_key: int,
    *,
    next_presentation_pts: int | None = None,
) -> FrameResult:
    """Minimal successful FrameResult for play/tick/frame-step controller tests.

    Default ``next_presentation_pts`` is ``None`` so generic play/tick tests do not
    accidentally trigger lattice-led jumps; tests that need neighbours set them explicitly.
    """
    return FrameResult(
        frame=np.zeros((4, 4, 3), dtype=np.uint8),
        status=FrameRequestStatus.SUCCESS,
        presentation_key=presentation_key,
        resolved_presentation_time_seconds=presentation_key * 0.001,
        presentation_ordinal=presentation_key,
        next_presentation_pts=next_presentation_pts,
    )


def wire_frame_cache_playback_fetch(frame_cache_video1: MagicMock, frame_cache_video2: MagicMock) -> None:
    """Configure both caches so goal-state KDS request paths return keyed FrameResult objects."""
    for cache in (frame_cache_video1, frame_cache_video2):
        cache.request_committed = MagicMock(side_effect=lambda target, **_: stub_playback_frame_result(target))
        cache.request_preview = MagicMock(side_effect=lambda target, **_: stub_playback_frame_result(target))
        cache.cancel_prefetch = MagicMock()
        cache.start_background_prefetch = MagicMock()
