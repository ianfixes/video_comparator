"""Unit tests for TimelineController class."""

import unittest
from pathlib import Path

from video_comparator.media.video_metadata import VideoMetadata
from video_comparator.sync.timeline_controller import InvalidPositionError, TimelineController


@unittest.skip("requires-BP5")
class TestTimelineController(unittest.TestCase):
    """Position, navigable range, and sync-offset (Δ) behavior at the UI boundary.

    Goal-state L0 scheduling (tick/PTS storage, navigable range, PTS-first step) is covered in
    ``test_timeline_ticks.py``.
    """

    def setUp(self) -> None:
        """Set up test fixtures."""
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

    def test_position_setting_updates_current_position(self) -> None:
        """Test position setting updates current position."""
        controller = TimelineController(self.metadata_30fps, self.metadata_24fps)
        self.assertEqual(controller.current_position, 0.0)

        controller.set_position(5.0)
        self.assertEqual(controller.current_position, 5.0)

        controller.set_position(7.5)
        self.assertEqual(controller.current_position, 7.5)

    def test_position_setting_out_of_range_raises_error(self) -> None:
        """Test position setting with out of range value raises error."""
        controller = TimelineController(self.metadata_30fps, self.metadata_24fps)

        with self.assertRaises(InvalidPositionError) as context:
            controller.set_position(-1.0)
        self.assertIn("out of range", str(context.exception))

        with self.assertRaises(InvalidPositionError) as context:
            controller.set_position(11.0)
        self.assertIn("out of range", str(context.exception))

    def test_clamp_current_position_to_effective_range(self) -> None:
        """After sync offset shrinks max timeline, clamp brings position in range."""
        controller = TimelineController(self.metadata_30fps, self.metadata_24fps)
        controller.set_position(9.5)
        controller.set_sync_offset(24)
        controller.clamp_current_position_to_effective_range()
        _, max_position = controller.get_effective_range()
        self.assertAlmostEqual(controller.current_position, max_position)
        self.assertLessEqual(controller.current_position, 9.5)

    def test_sync_offset_setting(self) -> None:
        """Test sync offset setting."""
        controller = TimelineController(self.metadata_30fps, self.metadata_24fps)
        self.assertEqual(controller.sync_offset_frames, 0)

        controller.set_sync_offset(5)
        self.assertEqual(controller.sync_offset_frames, 5)

        controller.set_sync_offset(-10)
        self.assertEqual(controller.sync_offset_frames, -10)

        controller.set_sync_offset(0)
        self.assertEqual(controller.sync_offset_frames, 0)

    def test_sync_offset_increment(self) -> None:
        """Test sync offset increment (+1 frame)."""
        controller = TimelineController(self.metadata_30fps, self.metadata_24fps)
        self.assertEqual(controller.sync_offset_frames, 0)

        controller.increment_sync_offset()
        self.assertEqual(controller.sync_offset_frames, 1)

        controller.increment_sync_offset()
        self.assertEqual(controller.sync_offset_frames, 2)

    def test_sync_offset_decrement(self) -> None:
        """Test sync offset decrement (-1 frame)."""
        controller = TimelineController(self.metadata_30fps, self.metadata_24fps)
        self.assertEqual(controller.sync_offset_frames, 0)

        controller.decrement_sync_offset()
        self.assertEqual(controller.sync_offset_frames, -1)

        controller.decrement_sync_offset()
        self.assertEqual(controller.sync_offset_frames, -2)

    def test_resolved_time_calculation_video1(self) -> None:
        """Test resolved time calculation for video 1 equals master **T**."""
        controller = TimelineController(self.metadata_30fps, self.metadata_24fps)
        controller.set_position(5.0)
        self.assertEqual(controller.get_resolved_time_video1(), 5.0)

    def test_resolved_time_calculation_video2(self) -> None:
        """Test resolved time for video 2 is **T + Δ** (not master position alone)."""
        from video_comparator.sync.timeline_ticks import master_ticks_to_seconds

        controller = TimelineController(self.metadata_30fps, self.metadata_24fps)
        controller.set_position(5.0)
        controller.set_sync_offset(10)

        resolved_time = controller.get_resolved_time_video2()
        delta_s = master_ticks_to_seconds(controller.get_sync_offset_ticks())
        self.assertAlmostEqual(resolved_time, 5.0 + delta_s)
        self.assertNotAlmostEqual(resolved_time, controller.current_position)

    def test_resolved_times_both_videos(self) -> None:
        """Test resolved times: video1 = **T**; video2 = **T + Δ** when offset is set."""
        from video_comparator.sync.timeline_ticks import master_ticks_to_seconds

        controller = TimelineController(self.metadata_30fps, self.metadata_24fps)
        controller.set_position(5.0)
        controller.set_sync_offset(10)

        times = controller.get_resolved_times()
        delta_s = master_ticks_to_seconds(controller.get_sync_offset_ticks())
        self.assertEqual(len(times), 2)
        self.assertEqual(times[0], 5.0)
        self.assertAlmostEqual(times[1], 5.0 + delta_s)
        self.assertNotAlmostEqual(times[0], times[1])

    def test_position_with_different_durations(self) -> None:
        """Test position setting with videos of different durations."""
        metadata_short = VideoMetadata(
            file_path=Path("/test/short.avi"),
            duration=5.0,
            fps=30.0,
            width=1920,
            height=1080,
            pixel_format="yuv420p",
            total_frames=150,
            time_base=0.001,
        )

        controller = TimelineController(metadata_short, self.metadata_30fps)

        controller.set_position(5.0)
        self.assertEqual(controller.current_position, 5.0)

        with self.assertRaises(InvalidPositionError):
            controller.set_position(6.0)
