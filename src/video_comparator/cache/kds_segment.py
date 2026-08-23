"""KdsSegment metadata for completed ``fill_kds`` bursts (L3, BP7b)."""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from typing import Optional, Sequence, Tuple

from video_comparator.decode.video_decoder import DecodedPicture


class KdsSegmentRole(str, Enum):
    """Role of a ``KdsSegment`` in an access plan."""

    PRIME = "prime"
    PLAYHEAD = "playhead"


@dataclass(frozen=True)
class KdsSegment:
    """Metadata for one ``fill_kds`` burst."""

    anchor_pts: int
    keyframe_index: int
    min_pts: int
    max_pts: int
    pts_in_presentation_time_order: Tuple[int, ...]
    plan_rap_pts: int
    lookback_n: int
    role: KdsSegmentRole


def presentation_pts_from_pictures(pictures: Sequence[DecodedPicture]) -> Tuple[int, ...]:
    """Sorted unique presentation keys from a decode burst."""
    return tuple(sorted({picture.presentation_key for picture in pictures}))


def kds_segment_from_pictures(
    pictures: Sequence[DecodedPicture],
    *,
    anchor_pts: int,
    keyframe_index: int,
    plan_rap_pts: int,
    lookback_n: int,
    role: KdsSegmentRole,
) -> KdsSegment:
    """Build a ``KdsSegment`` from decoded pictures."""
    pts = presentation_pts_from_pictures(pictures)
    if not pts:
        raise ValueError("KdsSegment requires at least one picture")
    return KdsSegment(
        anchor_pts=anchor_pts,
        keyframe_index=keyframe_index,
        min_pts=pts[0],
        max_pts=pts[-1],
        pts_in_presentation_time_order=pts,
        plan_rap_pts=plan_rap_pts,
        lookback_n=lookback_n,
        role=role,
    )


def step_lattice_neighbours(
    presentation_key: int,
    playhead: Optional[KdsSegment],
    next_segment: Optional[KdsSegment] = None,
) -> Tuple[Optional[int], Optional[int]]:
    """Presentation-time prev/next from playhead segment (and optional next retained segment)."""
    if playhead is None:
        return None, None

    prev_key: Optional[int] = None
    next_key: Optional[int] = None
    for pts in playhead.pts_in_presentation_time_order:
        if pts < presentation_key:
            prev_key = pts
        elif pts > presentation_key:
            next_key = pts
            break

    if next_key is None and next_segment is not None:
        next_key = next_segment.min_pts

    return prev_key, next_key
