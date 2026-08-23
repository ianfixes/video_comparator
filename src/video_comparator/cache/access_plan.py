"""Access plan construction for committed PTS requests (L3, BP7b)."""

from __future__ import annotations

from dataclasses import dataclass
from typing import List, Optional, Tuple

from video_comparator.cache.kds_segment import KdsSegmentRole


@dataclass(frozen=True)
class AccessPlanStep:
    """One seek+fill phase in an access plan."""

    rap_pts: int
    keyframe_index: int
    fill_kds_count: int
    role: KdsSegmentRole


@dataclass(frozen=True)
class AccessPlan:
    """Ordered decode steps to cache picture ``target_pts``."""

    target_pts: int
    rap_index: int
    rap_pts: int
    lookback_n: int
    gop_index: int
    steps: Tuple[AccessPlanStep, ...]


def gop_index_for_pts(keyframe_pts_index: Tuple[int, ...], target_pts: int) -> int:
    """Index ``i`` where ``K[i] <= target_pts`` and ``K[i+1] > target_pts`` (or last GOP)."""
    if not keyframe_pts_index:
        return 0
    index = 0
    for i, keyframe_pts in enumerate(keyframe_pts_index):
        if keyframe_pts <= target_pts:
            index = i
        else:
            break
    return index


def access_plan_for(
    target_pts: int,
    *,
    stream_start_pts: int,
    keyframe_pts_index: Tuple[int, ...],
    lookback_n: int,
    policy_a: bool = False,
) -> AccessPlan:
    """Build an access plan for committed target ``target_pts``."""
    keyframes = keyframe_pts_index if keyframe_pts_index else (stream_start_pts,)
    lookback = max(1, lookback_n)
    gop_i = gop_index_for_pts(keyframes, target_pts)

    if policy_a or target_pts == stream_start_pts:
        rap_index = 0
    else:
        rap_index = max(0, gop_i - (lookback - 1))

    rap_pts = keyframes[rap_index]
    steps: List[AccessPlanStep] = []

    for j in range(rap_index, gop_i):
        steps.append(
            AccessPlanStep(
                rap_pts=keyframes[j],
                keyframe_index=j,
                fill_kds_count=1,
                role=KdsSegmentRole.PRIME,
            )
        )

    steps.append(
        AccessPlanStep(
            rap_pts=keyframes[gop_i],
            keyframe_index=gop_i,
            fill_kds_count=1,
            role=KdsSegmentRole.PLAYHEAD,
        )
    )

    return AccessPlan(
        target_pts=target_pts,
        rap_index=rap_index,
        rap_pts=rap_pts,
        lookback_n=lookback,
        gop_index=gop_i,
        steps=tuple(steps),
    )


def should_elide_rap_seek(demuxer_anchor_pts: Optional[int], rap_pts: int) -> bool:
    """True when the demuxer is already at or forward of the plan RAP."""
    if demuxer_anchor_pts is None:
        return False
    return demuxer_anchor_pts >= rap_pts
