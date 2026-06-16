"""Unit tests for presentation PTS tick helpers."""

import unittest

from video_comparator.media.video_metadata import VideoMetadata
from video_comparator.sync.presentation_ticks import (
    PtsRange,
    nominal_frame_period_pts_ticks,
    presentation_pts_ticks_from_seconds,
    presentation_seconds_from_pts_ticks,
)


class TestPresentationTicks(unittest.TestCase):
    def setUp(self) -> None:
        self.metadata = VideoMetadata(
            file_path=None,
            duration=10.0,
            fps=30.0,
            width=640,
            height=480,
            pixel_format="yuv420p",
            total_frames=300,
            time_base=0.001,
        )

    def test_nominal_frame_period_pts_ticks(self) -> None:
        self.assertEqual(nominal_frame_period_pts_ticks(self.metadata), 33)

    def test_presentation_pts_ticks_from_seconds(self) -> None:
        self.assertEqual(presentation_pts_ticks_from_seconds(0.0, self.metadata), 0)
        self.assertEqual(presentation_pts_ticks_from_seconds(1.0, self.metadata), 1000)

    def test_presentation_pts_ticks_includes_stream_start_pts(self) -> None:
        self.assertEqual(
            presentation_pts_ticks_from_seconds(1.0, self.metadata, stream_start_pts=3600),
            3600 + 1000,
        )

    def test_presentation_pts_ticks_one_frame_period_at_30fps(self) -> None:
        """One master frame step must advance PTS (int truncate would leave PTS unchanged)."""
        metadata = VideoMetadata(
            file_path=None,
            duration=10.0,
            fps=30.0,
            width=640,
            height=360,
            pixel_format="yuv420p",
            total_frames=300,
            time_base=1.0 / 30.0,
        )
        start = 1
        self.assertEqual(presentation_pts_ticks_from_seconds(0.0, metadata, stream_start_pts=start), start)
        one_frame_s = 1.0 / 30.0
        self.assertEqual(
            presentation_pts_ticks_from_seconds(one_frame_s, metadata, stream_start_pts=start),
            start + 1,
        )

    def test_presentation_seconds_from_pts_ticks_inverts_forward_map(self) -> None:
        for seconds in (0.0, 1.0, 3.25):
            pts = presentation_pts_ticks_from_seconds(seconds, self.metadata, stream_start_pts=3600)
            self.assertAlmostEqual(
                presentation_seconds_from_pts_ticks(pts, self.metadata, stream_start_pts=3600),
                seconds,
                places=6,
            )

    def test_presentation_seconds_from_pts_ticks_clamps_below_anchor(self) -> None:
        self.assertEqual(
            presentation_seconds_from_pts_ticks(3500, self.metadata, stream_start_pts=3600),
            0.0,
        )


class TestPtsRange(unittest.TestCase):
    def test_single_picture_range_is_valid(self) -> None:
        rng = PtsRange(start_pts=1000, end_pts=1000)
        self.assertEqual(rng.start_pts, rng.end_pts)

    def test_start_after_end_raises(self) -> None:
        with self.assertRaises(ValueError):
            PtsRange(start_pts=2000, end_pts=1000)
