from dataclasses import dataclass
from typing import Optional

import numpy as np

from video_comparator.common.types import FrameRequestStatus


@dataclass(frozen=True)
class FrameResult:
    """
    Delivery package returned by FrameCache for one PTS frame request (per stream).

    Pixels and overlay/lattice metadata always describe the **same** delivered picture so the UI
    never mixes intent with what is on screen.

    Attributes:
        frame (Optional[np.ndarray]): The decoded frame data, if successful; None if request failed.
        status (FrameRequestStatus): Status indicating the result of the frame request.
        error (Optional[Exception]): Exception object providing error details for error statuses, None if not applicable.
        presentation_key (int): Stream PTS ticks of the delivered picture (or synthetic key when PTS is unavailable).
        resolved_presentation_time_seconds (Optional[float]): Anchor-relative presentation time of the delivered picture.
        presentation_ordinal (int): Decoder presentation ordinal of the delivered picture (-1 when unknown).
        prev_presentation_pts (Optional[int]): Greatest cached PTS strictly less than ``presentation_key`` (cache lattice), or None.
        next_presentation_pts (Optional[int]): Least cached PTS strictly greater than ``presentation_key`` (cache lattice), or None.
    """

    frame: Optional[np.ndarray]
    status: FrameRequestStatus
    error: Optional[Exception] = None
    presentation_key: int = -1
    resolved_presentation_time_seconds: Optional[float] = None
    presentation_ordinal: int = -1
    prev_presentation_pts: Optional[int] = None
    next_presentation_pts: Optional[int] = None
