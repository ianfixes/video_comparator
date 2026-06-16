"""Unit tests for master timeline tick helpers and tick-based TimelineController APIs."""

import unittest
from pathlib import Path

from video_comparator.media.video_metadata import VideoMetadata
from video_comparator.sync.presentation_ticks import presentation_pts_ticks_from_seconds
from video_comparator.sync.timeline_controller import InvalidPositionError, OutOfRangeError, TimelineController
from video_comparator.sync.timeline_ticks import (
    MASTER_TICKS_PER_SECOND,
    frame_period_master_ticks,
    master_ticks_to_seconds,
    seconds_to_master_ticks,
)


class TestTimelineTicks(unittest.TestCase):
    def test_seconds_round_trip(self) -> None:
        ticks = seconds_to_master_ticks(1.5)
        self.assertEqual(ticks, 1_500_000_000)
        self.assertAlmostEqual(master_ticks_to_seconds(ticks), 1.5)

    def test_frame_period_is_positive_integer(self) -> None:
        metadata = VideoMetadata(
            file_path=None,
            duration=10.0,
            fps=30.0,
            width=640,
            height=480,
            pixel_format="yuv420p",
            total_frames=300,
            time_base=0.001,
        )
        period = frame_period_master_ticks(metadata)
        self.assertGreaterEqual(period, 1)
        self.assertAlmostEqual(master_ticks_to_seconds(period), 1.0 / 30.0, places=6)


class TestTimelineControllerTicks(unittest.TestCase):
    def setUp(self) -> None:
        self.metadata_30fps = VideoMetadata(
            file_path=Path("/test/video1.avi"),
            duration=10.0,
            fps=30.0,
            width=1920,
            height=1080,
            pixel_format="yuv420p",
            total_frames=300,
            time_base=0.001,
        )
        self.metadata_24fps = VideoMetadata(
            file_path=Path("/test/video2.avi"),
            duration=10.0,
            fps=24.0,
            width=1920,
            height=1080,
            pixel_format="yuv420p",
            total_frames=240,
            time_base=0.001,
        )

    def test_initial_master_ticks_zero(self) -> None:
        controller = TimelineController(self.metadata_30fps, self.metadata_24fps)
        self.assertEqual(controller.get_master_position_ticks(), 0)
        self.assertEqual(controller.get_sync_offset_ticks(), 0)

    def test_set_position_updates_master_ticks(self) -> None:
        controller = TimelineController(self.metadata_30fps, self.metadata_24fps)
        controller.set_position(2.0)
        self.assertEqual(controller.get_master_position_ticks(), 2 * MASTER_TICKS_PER_SECOND)
        self.assertAlmostEqual(controller.current_position, 2.0)

    def test_resolved_video2_time_differs_by_sync_offset_ticks(self) -> None:
        controller = TimelineController(self.metadata_30fps, self.metadata_24fps)
        controller.set_position(1.0)
        controller.set_sync_offset(3)
        t1 = controller.get_resolved_time_video1()
        t2 = controller.get_resolved_time_video2()
        delta = t2 - t1
        expected = master_ticks_to_seconds(controller.get_sync_offset_ticks())
        self.assertAlmostEqual(delta, expected, places=6)
        self.assertNotAlmostEqual(t1, t2)

    def test_frame_step_advances_master_ticks_by_frame_period(self) -> None:
        controller = TimelineController(self.metadata_30fps, self.metadata_24fps)
        period = frame_period_master_ticks(self.metadata_30fps)
        before = controller.get_master_position_ticks()
        controller.advance_master_by_frame_period()
        self.assertEqual(controller.get_master_position_ticks(), before + period)

    def test_increment_sync_offset_uses_video1_frame_period(self) -> None:
        controller = TimelineController(self.metadata_30fps, self.metadata_24fps)
        period = frame_period_master_ticks(self.metadata_30fps)
        controller.increment_sync_offset()
        self.assertEqual(controller.get_sync_offset_ticks(), period)
        self.assertEqual(controller.sync_offset_frames, 1)

    def test_sync_offset_frame_unit_is_video1_not_video2(self) -> None:
        """Spec: ±1 sync nudge is one **video 1** frame period, regardless of video 2 fps."""
        controller = TimelineController(self.metadata_30fps, self.metadata_24fps)
        controller.set_sync_offset(1)
        self.assertEqual(
            controller.get_sync_offset_ticks(),
            frame_period_master_ticks(self.metadata_30fps),
        )
        self.assertNotEqual(
            controller.get_sync_offset_ticks(),
            frame_period_master_ticks(self.metadata_24fps),
        )

    def test_get_target_pts_ticks_returns_both_streams(self) -> None:
        controller = TimelineController(self.metadata_30fps, self.metadata_24fps)
        controller.set_position(2.0)
        controller.set_sync_offset(5)
        target_v1, target_v2 = controller.get_target_pts_ticks()
        self.assertEqual(target_v1, controller.get_resolved_pts_ticks_video1())
        self.assertEqual(target_v2, controller.get_resolved_pts_ticks_video2())
        self.assertNotEqual(target_v1, target_v2)

    def test_advance_master_by_frame_period_reverse(self) -> None:
        controller = TimelineController(self.metadata_30fps, self.metadata_24fps)
        controller.set_position(2.0)
        period = frame_period_master_ticks(self.metadata_30fps)
        before = controller.get_master_position_ticks()
        controller.advance_master_by_frame_period(reverse=True)
        self.assertEqual(controller.get_master_position_ticks(), before - period)

    def test_advance_master_by_frame_period_clamps_at_range_ends(self) -> None:
        controller = TimelineController(self.metadata_30fps, self.metadata_24fps)
        min_ticks, max_ticks = controller.get_effective_range_ticks()
        controller.set_master_position_ticks(max_ticks)
        controller.advance_master_by_frame_period()
        self.assertEqual(controller.get_master_position_ticks(), max_ticks)

        controller.set_master_position_ticks(min_ticks)
        controller.advance_master_by_frame_period(reverse=True)
        self.assertEqual(controller.get_master_position_ticks(), min_ticks)

    def test_set_master_position_ticks_respects_effective_range(self) -> None:
        controller = TimelineController(self.metadata_30fps, self.metadata_24fps)
        min_ticks, max_ticks = controller.get_effective_range_ticks()
        controller.set_master_position_ticks(min_ticks)
        self.assertEqual(controller.get_master_position_ticks(), min_ticks)
        controller.set_master_position_ticks(max_ticks)
        self.assertEqual(controller.get_master_position_ticks(), max_ticks)
        with self.assertRaises(OutOfRangeError):
            controller.set_master_position_ticks(max_ticks + 1)

    def test_out_of_range_error_is_invalid_position_error(self) -> None:
        controller = TimelineController(self.metadata_30fps, self.metadata_24fps)
        _, max_ticks = controller.get_effective_range_ticks()
        with self.assertRaises(InvalidPositionError):
            controller.set_master_position_ticks(max_ticks + 1)
        with self.assertRaises(OutOfRangeError):
            controller.set_position(-1.0)

    def test_resolved_pts_ticks_match_presentation_seconds_mapping(self) -> None:
        controller = TimelineController(self.metadata_30fps, self.metadata_24fps)
        controller.set_position(3.25)
        expected_v1 = presentation_pts_ticks_from_seconds(
            controller.get_resolved_time_video1(),
            self.metadata_30fps,
            stream_start_pts=self.metadata_30fps.stream_start_pts,
        )
        expected_v2 = presentation_pts_ticks_from_seconds(
            controller.get_resolved_time_video2(),
            self.metadata_24fps,
            stream_start_pts=self.metadata_24fps.stream_start_pts,
        )
        self.assertEqual(controller.get_resolved_pts_ticks_video1(), expected_v1)
        self.assertEqual(controller.get_resolved_pts_ticks_video2(), expected_v2)

    def test_resolved_pts_ticks_video2_differs_with_offset_unlike_fps(self) -> None:
        controller = TimelineController(self.metadata_30fps, self.metadata_24fps)
        controller.set_position(2.0)
        controller.set_sync_offset(5)
        pts1 = controller.get_resolved_pts_ticks_video1()
        pts2 = controller.get_resolved_pts_ticks_video2()
        self.assertNotEqual(pts1, pts2)
        cfr_at_master_only = presentation_pts_ticks_from_seconds(2.0, self.metadata_24fps)
        self.assertNotEqual(pts2, cfr_at_master_only)


class TestTimelineControllerLatticeStep(unittest.TestCase):
    """Lattice-led PTS-first frame step primitives (Architecture Layer 0 Operations)."""

    def setUp(self) -> None:
        self.metadata_v1 = VideoMetadata(
            file_path=Path("/test/video1.avi"),
            duration=10.0,
            fps=30.0,
            width=1920,
            height=1080,
            pixel_format="yuv420p",
            total_frames=300,
            time_base=0.001,
        )
        self.metadata_v2 = VideoMetadata(
            file_path=Path("/test/video2.avi"),
            duration=10.0,
            fps=24.0,
            width=1920,
            height=1080,
            pixel_format="yuv420p",
            total_frames=240,
            time_base=0.001,
        )
        self.controller = TimelineController(self.metadata_v1, self.metadata_v2)

    def test_step_target_uses_lattice_neighbours_when_known(self) -> None:
        self.assertEqual(self.controller.step_target_pts_video1(reverse=False, next_pts=2034), 2034)
        self.assertEqual(self.controller.step_target_pts_video1(reverse=True, prev_pts=1967), 1967)

    def test_step_target_ignores_opposite_direction_neighbour(self) -> None:
        """Forward step uses ``next_pts`` only; a stale ``prev_pts`` must not be chosen."""
        self.controller.set_position(2.0)
        forward = self.controller.step_target_pts_video1(reverse=False, prev_pts=1000)
        self.assertNotEqual(forward, 1000)

    def test_step_target_falls_back_to_frame_period_when_neighbours_none(self) -> None:
        self.controller.set_position(2.0)
        period_ticks = frame_period_master_ticks(self.metadata_v1)
        expected = presentation_pts_ticks_from_seconds(
            master_ticks_to_seconds(2 * MASTER_TICKS_PER_SECOND + period_ticks),
            self.metadata_v1,
            stream_start_pts=self.metadata_v1.stream_start_pts,
        )
        self.assertEqual(self.controller.step_target_pts_video1(reverse=False), expected)

    def test_propagate_master_from_video1_pts_sets_master_ticks(self) -> None:
        target_pts = presentation_pts_ticks_from_seconds(
            3.0, self.metadata_v1, stream_start_pts=self.metadata_v1.stream_start_pts
        )
        self.controller.propagate_master_from_video1_pts(target_pts)
        self.assertEqual(
            self.controller.get_master_position_ticks(),
            self.controller.master_ticks_from_video1_pts(target_pts),
        )
        self.assertAlmostEqual(self.controller.current_position, 3.0, places=3)

    def test_propagate_master_clamps_to_effective_range(self) -> None:
        _, max_ticks = self.controller.get_effective_range_ticks()
        far_pts = presentation_pts_ticks_from_seconds(
            999.0, self.metadata_v1, stream_start_pts=self.metadata_v1.stream_start_pts
        )
        self.controller.propagate_master_from_video1_pts(far_pts)
        self.assertEqual(self.controller.get_master_position_ticks(), max_ticks)

    def test_reconcile_updates_master_when_delivered_pts_differs(self) -> None:
        self.controller.set_position(2.0)
        delivered = presentation_pts_ticks_from_seconds(
            2.5, self.metadata_v1, stream_start_pts=self.metadata_v1.stream_start_pts
        )
        self.controller.reconcile_master_from_video1_pts(delivered)
        self.assertAlmostEqual(self.controller.current_position, 2.5, places=3)

    def test_reconcile_is_noop_when_delivered_pts_matches_master(self) -> None:
        self.controller.set_position(2.0)
        before = self.controller.get_master_position_ticks()
        delivered = self.controller.get_resolved_pts_ticks_video1()
        self.controller.reconcile_master_from_video1_pts(delivered)
        self.assertEqual(self.controller.get_master_position_ticks(), before)


class TestTimelineControllerEffectiveRange(unittest.TestCase):
    """Effective navigable range keeps both T and T+Δ in range (Spec Comparison clock overlap)."""

    def setUp(self) -> None:
        self.metadata_v1 = VideoMetadata(
            file_path=Path("/test/video1.avi"),
            duration=10.0,
            fps=30.0,
            width=1920,
            height=1080,
            pixel_format="yuv420p",
            total_frames=300,
            time_base=0.001,
        )
        self.metadata_v2 = VideoMetadata(
            file_path=Path("/test/video2.avi"),
            duration=8.0,
            fps=24.0,
            width=1920,
            height=1080,
            pixel_format="yuv420p",
            total_frames=192,
            time_base=0.001,
        )
        self.controller = TimelineController(self.metadata_v1, self.metadata_v2)

    def test_zero_offset_range_is_overlap_of_durations(self) -> None:
        self.assertEqual(self.controller.get_effective_range(), (0.0, 8.0))

    def test_positive_offset_shrinks_upper_bound_so_video2_stays_in_range(self) -> None:
        offset_s = 2.0
        self.controller.set_sync_offset_ticks(seconds_to_master_ticks(offset_s))
        min_s, max_s = self.controller.get_effective_range()
        self.assertAlmostEqual(min_s, 0.0)
        self.assertAlmostEqual(max_s, self.metadata_v2.duration - offset_s)
        self.assertLessEqual(max_s + offset_s, self.metadata_v2.duration + 1e-9)

    def test_negative_offset_raises_lower_bound_so_video2_stays_non_negative(self) -> None:
        offset_s = -2.0
        self.controller.set_sync_offset_ticks(seconds_to_master_ticks(offset_s))
        min_s, max_s = self.controller.get_effective_range()
        self.assertAlmostEqual(min_s, 2.0)
        self.assertGreaterEqual(min_s + offset_s, -1e-9)
        self.assertLessEqual(max_s, self.metadata_v1.duration + 1e-9)

    def test_negative_offset_position_below_lower_bound_rejected(self) -> None:
        self.controller.set_sync_offset_ticks(seconds_to_master_ticks(-2.0))
        with self.assertRaises(InvalidPositionError):
            self.controller.set_position(1.0)

    def test_single_video_range_spans_loaded_video(self) -> None:
        not_loaded = VideoMetadata(
            file_path=None,
            duration=0.0,
            fps=30.0,
            width=1920,
            height=1080,
            pixel_format="yuv420p",
            total_frames=0,
            time_base=0.001,
        )
        controller = TimelineController(self.metadata_v1, not_loaded)
        self.assertEqual(controller.get_effective_range(), (0.0, 10.0))
