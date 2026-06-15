"""Unit tests for PrefillStrategy classes."""

import unittest

from video_comparator.cache.prefill_strategy import (
    PREFILL_CHUNK_SIZES,
    PowerOfTwoPrefillStrategy,
    PrefillMode,
    PrefillRangeError,
    PrefillStrategy,
)
from video_comparator.sync.presentation_ticks import PtsRange


class TestPrefillStrategy(unittest.TestCase):
    """Test cases for PrefillStrategy ABC."""

    def test_abc_cannot_be_instantiated(self) -> None:
        """Test that PrefillStrategy ABC cannot be instantiated directly."""
        with self.assertRaises(TypeError):
            PrefillStrategy()  # type: ignore


class TestPowerOfTwoPrefillStrategy(unittest.TestCase):
    """Power-of-2 chunked PTS range strategy (Architecture L3)."""

    @staticmethod
    def _chunk_frame_count(pts_range: PtsRange, step: int) -> int:
        return (pts_range.end_pts - pts_range.start_pts) // step + 1

    def test_forward_ranges_grow_in_powers_of_two_from_anchor(self) -> None:
        strategy = PowerOfTwoPrefillStrategy(anchor_pts=100, nominal_frame_period_pts=1, mode=PrefillMode.FORWARD)
        ranges = strategy.prefill_ranges()
        self.assertEqual(ranges[:3], [PtsRange(101, 101), PtsRange(102, 103), PtsRange(104, 107)])
        self.assertEqual([self._chunk_frame_count(r, 1) for r in ranges], list(PREFILL_CHUNK_SIZES))

    def test_forward_first_chunk_starts_at_next_pts_when_known(self) -> None:
        strategy = PowerOfTwoPrefillStrategy(
            anchor_pts=100, nominal_frame_period_pts=1, mode=PrefillMode.FORWARD, next_pts=150
        )
        self.assertEqual(strategy.prefill_ranges()[0], PtsRange(150, 150))

    def test_reverse_ranges_go_behind_anchor(self) -> None:
        strategy = PowerOfTwoPrefillStrategy(anchor_pts=100, nominal_frame_period_pts=1, mode=PrefillMode.REVERSE)
        ranges = strategy.prefill_ranges()
        self.assertEqual(ranges[:3], [PtsRange(99, 99), PtsRange(97, 98), PtsRange(93, 96)])

    def test_reverse_ranges_clamp_at_zero(self) -> None:
        strategy = PowerOfTwoPrefillStrategy(anchor_pts=2, nominal_frame_period_pts=1, mode=PrefillMode.REVERSE)
        ranges = strategy.prefill_ranges()
        for pts_range in ranges:
            self.assertGreaterEqual(pts_range.start_pts, 0)
            self.assertGreaterEqual(pts_range.end_pts, 0)
        self.assertEqual(ranges, [PtsRange(1, 1), PtsRange(0, 0)])

    def test_bidirectional_alternates_forward_and_reverse(self) -> None:
        strategy = PowerOfTwoPrefillStrategy(anchor_pts=100, nominal_frame_period_pts=1, mode=PrefillMode.BIDIRECTIONAL)
        ranges = strategy.prefill_ranges()
        self.assertEqual(ranges[:4], [PtsRange(101, 101), PtsRange(99, 99), PtsRange(102, 103), PtsRange(97, 98)])

    def test_unlike_fps_chunk_sizes_respect_stream_step(self) -> None:
        step = 33
        strategy = PowerOfTwoPrefillStrategy(
            anchor_pts=1000, nominal_frame_period_pts=step, mode=PrefillMode.FORWARD, next_pts=1033
        )
        ranges = strategy.prefill_ranges()
        self.assertEqual(ranges[0], PtsRange(1033, 1033))
        self.assertEqual([self._chunk_frame_count(r, step) for r in ranges], list(PREFILL_CHUNK_SIZES))

    def test_non_positive_frame_period_raises(self) -> None:
        with self.assertRaises(PrefillRangeError):
            PowerOfTwoPrefillStrategy(anchor_pts=0, nominal_frame_period_pts=0, mode=PrefillMode.FORWARD)
