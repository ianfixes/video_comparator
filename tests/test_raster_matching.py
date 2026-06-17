"""Unit tests for raster matching helpers in ``tests.real_media_avi640``."""

from __future__ import annotations

import unittest

import numpy as np

from tests.real_media_avi640 import (
    best_partner_stats_per_reference,
    brute_force_optimal_one_to_one_match,
    match_reference_rasters_to_candidates_unordered,
    raster_diff_stats,
    rgb_rasters_equal,
)


def _solid_rgb(fill: int) -> np.ndarray:
    return np.full((4, 4, 3), fill, dtype=np.uint8)


class TestRasterDiffStats(unittest.TestCase):
    def test_identical_rasters_have_zero_diff(self) -> None:
        left = _solid_rgb(42)
        stats = raster_diff_stats(left, left.copy())
        self.assertEqual(stats.max_abs_diff, 0)
        self.assertEqual(stats.mean_abs_diff, 0.0)
        self.assertEqual(stats.signed_mean_diff_rgb, (0.0, 0.0, 0.0))
        self.assertEqual(stats.residual_max_abs_diff, 0)

    def test_different_rasters_have_positive_diff(self) -> None:
        stats = raster_diff_stats(_solid_rgb(0), _solid_rgb(1))
        self.assertGreater(stats.max_abs_diff, 0)


class TestBruteForceOptimalOneToOneMatch(unittest.TestCase):
    def test_finds_zero_bottleneck_when_pool_contains_distinct_exact_partners(self) -> None:
        references = [_solid_rgb(0), _solid_rgb(1), _solid_rgb(2), _solid_rgb(3)]
        candidates = [_solid_rgb(0), _solid_rgb(1), _solid_rgb(2), _solid_rgb(3), _solid_rgb(99)]

        bottleneck, matches = brute_force_optimal_one_to_one_match(references, candidates[:4])
        self.assertEqual(bottleneck, 0)
        self.assertEqual([matches[index][0] for index in range(4)], [0, 1, 2, 3])

    def test_small_pool_raises_bottleneck_when_required_partner_is_outside_window(self) -> None:
        """Same references; shrinking the candidate window forces a non-exact assignment."""
        references = [_solid_rgb(0), _solid_rgb(1)]
        candidates = [_solid_rgb(0), _solid_rgb(99), _solid_rgb(1)]

        small_bottleneck, _ = brute_force_optimal_one_to_one_match(references, candidates[:2])
        self.assertGreater(small_bottleneck, 0)

        large_bottleneck, large_matches = brute_force_optimal_one_to_one_match(references, candidates)
        self.assertEqual(large_bottleneck, 0)
        self.assertEqual(large_matches[0][0], 0)
        self.assertEqual(large_matches[1][0], 2)

    def test_competing_exact_partners_force_bottleneck_in_tight_pool(self) -> None:
        """Two references share one exact partner; a tight pool cannot satisfy both exactly."""
        shared = _solid_rgb(7)
        references = [shared, _solid_rgb(8)]
        candidates = [shared, _solid_rgb(50), _solid_rgb(8)]

        bottleneck, _ = brute_force_optimal_one_to_one_match(references, candidates[:2])
        self.assertGreater(bottleneck, 0)

        full_bottleneck, full_matches = brute_force_optimal_one_to_one_match(references, candidates)
        self.assertEqual(full_bottleneck, 0)
        self.assertTrue(rgb_rasters_equal(references[0], candidates[full_matches[0][0]]))
        self.assertTrue(rgb_rasters_equal(references[1], candidates[full_matches[1][0]]))


class TestGreedyUnorderedMatching(unittest.TestCase):
    def test_greedy_matches_in_sorted_candidate_order(self) -> None:
        references = [_solid_rgb(1), _solid_rgb(0)]
        candidates = [_solid_rgb(0), _solid_rgb(1)]

        matches, unmatched = match_reference_rasters_to_candidates_unordered(references, candidates)
        self.assertEqual(unmatched, [])
        self.assertEqual(matches[0], 1)
        self.assertEqual(matches[1], 0)

    def test_greedy_can_leave_duplicate_reference_unmatched_while_exact_partner_exists(self) -> None:
        """Greedy consumes the sole exact partner for an earlier duplicate reference index."""
        shared = _solid_rgb(0)
        references = [shared, shared]
        candidates = [shared, _solid_rgb(99)]

        matches, unmatched = match_reference_rasters_to_candidates_unordered(references, candidates)
        self.assertEqual(matches, {0: 0})
        self.assertEqual(unmatched, [1])

        best = best_partner_stats_per_reference(references, candidates)
        self.assertEqual(best[1].max_abs_diff, 0)


if __name__ == "__main__":
    unittest.main()
