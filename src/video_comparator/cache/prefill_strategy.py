"""Prefill strategy for the frame cache.

Responsibilities:
- Declare an ordered list of bounded inclusive PTS ranges (``start_pts``..``end_pts``) to prefill
- Swappable strategy pattern for different prefetching approaches

Scheduling contract (normative): strategies yield integer PTS-tick ranges only. Float timeline
values may exist at UI boundaries; convert to PTS ticks once before prefill/decode. The strategy
has no KDS insight — ``FrameCache`` / ``VideoDecoder`` map each range to KDS work.
"""

from abc import ABC, abstractmethod
from enum import Enum, auto
from typing import List, Optional

from video_comparator.sync.presentation_ticks import PtsRange

# Power-of-2 chunk sizes (nominal frame periods) for bounded prefill ranges (Architecture L3).
PREFILL_CHUNK_SIZES = (1, 2, 4, 8, 16, 32, 64)


class PrefillRangeError(Exception):
    """Raised when prefill range parameters are invalid (e.g. non-positive frame period)."""


class PrefillMode(Enum):
    """Direction of background prefill, selected from playback state by the caller."""

    FORWARD = auto()
    REVERSE = auto()
    BIDIRECTIONAL = auto()


class PrefillStrategy(ABC):
    """Abstract base: yields bounded inclusive PTS ranges in priority order (nearest first)."""

    @abstractmethod
    def prefill_ranges(self) -> List[PtsRange]:
        """Bounded inclusive PTS ranges to prefill, in priority order (nearest first).

        ``FrameCache.prefetch_ranges`` maps each range to KDS work.
        """
        raise NotImplementedError


class PowerOfTwoPrefillStrategy(PrefillStrategy):
    """Bounded PTS ranges in power-of-2 chunks around an anchor (Architecture L3).

    Chunk sizes follow :data:`PREFILL_CHUNK_SIZES` nominal frame periods. ``FORWARD`` yields
    ranges ahead of the anchor, ``REVERSE`` behind it, and ``BIDIRECTIONAL`` alternates ±
    (+1, −1, +2, −2, …). The first forward chunk starts at ``next_pts`` and the first reverse
    chunk ends at ``prev_pts`` when those lattice neighbours are known; otherwise the anchor ±
    one nominal period is used. The caller uses no strategy at all for STOPPED / slider drag.
    """

    def __init__(
        self,
        anchor_pts: int,
        nominal_frame_period_pts: int,
        mode: PrefillMode,
        *,
        next_pts: Optional[int] = None,
        prev_pts: Optional[int] = None,
    ) -> None:
        if nominal_frame_period_pts < 1:
            raise PrefillRangeError(f"nominal_frame_period_pts must be >= 1, got {nominal_frame_period_pts}")
        self._anchor_pts = anchor_pts
        self._step = nominal_frame_period_pts
        self._mode = mode
        self._next_pts = next_pts
        self._prev_pts = prev_pts

    def _forward_ranges(self) -> List[PtsRange]:
        cursor = self._next_pts if self._next_pts is not None else self._anchor_pts + self._step
        ranges: List[PtsRange] = []
        for size in PREFILL_CHUNK_SIZES:
            end = cursor + (size - 1) * self._step
            ranges.append(PtsRange(cursor, end))
            cursor = end + self._step
        return ranges

    def _reverse_ranges(self) -> List[PtsRange]:
        cursor = self._prev_pts if self._prev_pts is not None else self._anchor_pts - self._step
        ranges: List[PtsRange] = []
        for size in PREFILL_CHUNK_SIZES:
            end = cursor
            start = cursor - (size - 1) * self._step
            if end >= 0:
                ranges.append(PtsRange(max(0, start), end))
            cursor -= size * self._step
        return ranges

    def prefill_ranges(self) -> List[PtsRange]:
        if self._mode is PrefillMode.FORWARD:
            return self._forward_ranges()
        if self._mode is PrefillMode.REVERSE:
            return self._reverse_ranges()
        forward = self._forward_ranges()
        reverse = self._reverse_ranges()
        interleaved: List[PtsRange] = []
        for fwd, rev in zip(forward, reverse):
            interleaved.append(fwd)
            interleaved.append(rev)
        return interleaved
