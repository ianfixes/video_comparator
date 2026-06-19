"""Unit tests for VideoDecoder class (PTS-only API)."""

import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

import numpy as np

from video_comparator.decode.video_decoder import UnsupportedFormatError, VideoDecoder
from video_comparator.media.video_metadata import VideoMetadata
from video_comparator.sync.presentation_ticks import nominal_frame_period_pts_ticks, presentation_pts_ticks_from_seconds

# Live normative fixtures (see tests/sample_data/README.md); bare ``.avi`` names are stale.
_LIVE_SAMPLES = (
    "file_example_AVI_640_800kB_12fps_with_1s_black.mp4",
    "file_example_AVI_480_750kB_24fps_with_1s_black.mp4",
)


def _sample_video(sample_dir: Path) -> Path:
    """First available live sample; falls back to a non-existent path so callers skip cleanly."""
    for name in _LIVE_SAMPLES:
        candidate = sample_dir / name
        if candidate.exists():
            return candidate
    return sample_dir / "file_example_AVI_480_750kB.avi"


def _pts_for_nominal_index(metadata: VideoMetadata, frame_index: int) -> int:
    seconds = frame_index / metadata.fps
    return presentation_pts_ticks_from_seconds(seconds, metadata, stream_start_pts=metadata.stream_start_pts)


class TestVideoDecoder(unittest.TestCase):
    """Test cases for VideoDecoder class."""

    def setUp(self) -> None:
        self.sample_data_dir = Path(__file__).parent / "sample_data"

    def test_container_opening_with_valid_video_file(self) -> None:
        avi_file = _sample_video(self.sample_data_dir)
        if not avi_file.exists():
            self.skipTest(f"Test video file not found: {avi_file}")

        metadata = VideoMetadata.from_path(avi_file)
        decoder = VideoDecoder(metadata)
        try:
            decoder._ensure_open()
            self.assertIsNotNone(decoder._container)
            self.assertIsNotNone(decoder._video_stream)
        finally:
            decoder.close()

    def test_container_opening_with_invalid_file_raises_error(self) -> None:
        invalid_file = Path("/nonexistent/file.avi")
        metadata = VideoMetadata(
            file_path=invalid_file,
            duration=10.0,
            fps=30.0,
            width=1920,
            height=1080,
            pixel_format="yuv420p",
            total_frames=300,
            time_base=0.001,
        )
        with self.assertRaises(FileNotFoundError):
            VideoDecoder(metadata)

    def test_container_opening_with_none_file_path_raises_error(self) -> None:
        metadata = VideoMetadata(
            file_path=None,
            duration=10.0,
            fps=30.0,
            width=1920,
            height=1080,
            pixel_format="yuv420p",
            total_frames=300,
            time_base=0.001,
        )
        with self.assertRaises(ValueError) as context:
            VideoDecoder(metadata)
        self.assertIn("file_path", str(context.exception))

    def test_video_stream_detection_and_selection(self) -> None:
        avi_file = _sample_video(self.sample_data_dir)
        if not avi_file.exists():
            self.skipTest(f"Test video file not found: {avi_file}")

        metadata = VideoMetadata.from_path(avi_file)
        decoder = VideoDecoder(metadata)
        try:
            decoder._ensure_open()
            self.assertIsNotNone(decoder._video_stream)
            if decoder._video_stream is not None:
                self.assertEqual(decoder._video_stream.type, "video")
        finally:
            decoder.close()

    def test_context_manager(self) -> None:
        avi_file = _sample_video(self.sample_data_dir)
        if not avi_file.exists():
            self.skipTest(f"Test video file not found: {avi_file}")

        metadata = VideoMetadata.from_path(avi_file)
        with VideoDecoder(metadata) as decoder:
            picture = decoder.seek_to_keyframe(metadata.stream_start_pts)
            self.assertIsNotNone(picture.frame)

        self.assertIsNone(decoder._container)
        self.assertIsNone(decoder._video_stream)

    def test_close_releases_resources(self) -> None:
        avi_file = _sample_video(self.sample_data_dir)
        if not avi_file.exists():
            self.skipTest(f"Test video file not found: {avi_file}")

        metadata = VideoMetadata.from_path(avi_file)
        decoder = VideoDecoder(metadata)
        decoder._ensure_open()
        self.assertIsNotNone(decoder._container)
        decoder.close()
        self.assertIsNone(decoder._container)

    def test_no_video_stream_raises_error(self) -> None:
        from unittest.mock import patch

        test_file = self.sample_data_dir / "test_no_video.avi"
        test_file.touch()
        try:
            metadata = VideoMetadata(
                file_path=test_file,
                duration=10.0,
                fps=30.0,
                width=1920,
                height=1080,
                pixel_format="yuv420p",
                total_frames=300,
                time_base=0.001,
            )
            with patch("av.open") as mock_open:
                mock_container = MagicMock()
                mock_streams = MagicMock()
                mock_streams.video = []
                mock_container.streams = mock_streams
                mock_container.close = MagicMock()
                mock_open.return_value = mock_container

                decoder = VideoDecoder(metadata)
                with self.assertRaises(UnsupportedFormatError) as context:
                    decoder._ensure_open()
                self.assertIn("No video stream found", str(context.exception))
                mock_container.close.assert_called_once()
        finally:
            if test_file.exists():
                test_file.unlink()


class TestVideoDecoderKDS(unittest.TestCase):
    """Goal-state KDS primitives (seek_to_keyframe / fill_kds / cover_pts_range) on real media."""

    def setUp(self) -> None:
        self.sample = _sample_video(Path(__file__).parent / "sample_data")
        if not self.sample.exists():
            self.skipTest(f"No live sample video: {self.sample}")
        self.metadata = VideoMetadata.from_path(self.sample)

    def _mid_target(self) -> int:
        return _pts_for_nominal_index(self.metadata, min(48, max(1, self.metadata.total_frames // 2)))

    def test_seek_to_keyframe_decodes_only_landing_keyframe(self) -> None:
        target = self._mid_target()
        with VideoDecoder(self.metadata) as decoder:
            picture = decoder.seek_to_keyframe(target)
            self.assertIsInstance(picture.frame, np.ndarray)
            self.assertEqual(picture.frame.shape[2], 3)
            self.assertLessEqual(picture.presentation_key, target)
            # The landing keyframe begins the KDS to be filled next.
            self.assertTrue(decoder.has_more_kds())
            self.assertEqual(decoder.next_kds_start_pts(), picture.presentation_key)

    def test_fill_kds_one_returns_one_kds_then_continues_forward(self) -> None:
        target = self._mid_target()
        with VideoDecoder(self.metadata) as decoder:
            first = decoder.fill_kds(1, start_pts=target)
            self.assertGreaterEqual(len(first), 1)
            first_keys = [p.presentation_key for p in first]
            if not decoder.has_more_kds():
                self.skipTest("Sample has only one KDS from the chosen target")
            boundary = decoder.next_kds_start_pts()
            assert boundary is not None
            self.assertGreater(boundary, max(first_keys))

            second = decoder.fill_kds(1)
            self.assertEqual(second[0].presentation_key, boundary)
            self.assertGreater(second[-1].presentation_key, max(first_keys))

    def test_cover_pts_range_covers_interval(self) -> None:
        start = _pts_for_nominal_index(self.metadata, 0)
        end = _pts_for_nominal_index(self.metadata, min(40, max(2, self.metadata.total_frames - 1)))
        with VideoDecoder(self.metadata) as decoder:
            pictures = decoder.cover_pts_range(start, end)
            self.assertTrue(pictures)
            keys = [p.presentation_key for p in pictures]
            # Either we reached the end of the interval, or the stream ended first.
            self.assertTrue(max(keys) >= end or not decoder.has_more_kds())

    def test_cover_pts_range_rejects_inverted_interval(self) -> None:
        with VideoDecoder(self.metadata) as decoder:
            with self.assertRaises(ValueError):
                decoder.cover_pts_range(2000, 1000)


class TestVideoDecoderKDSBoundaries(unittest.TestCase):
    """Deterministic KDS-boundary detection using mocked PyAV frames."""

    def setUp(self) -> None:
        self.sample = _sample_video(Path(__file__).parent / "sample_data")
        if not self.sample.exists():
            self.skipTest(f"No live sample video: {self.sample}")
        self.metadata = VideoMetadata.from_path(self.sample)

    @staticmethod
    def _frame(pts: int, key_frame: bool) -> MagicMock:
        frame = MagicMock()
        frame.pts = pts
        frame.key_frame = key_frame
        frame.to_ndarray.return_value = np.full((2, 2, 3), pts % 256, dtype=np.uint8)
        return frame

    @staticmethod
    def _stream() -> MagicMock:
        stream = MagicMock()
        stream.time_base = 1 / 30  # real float so the decoder can map PTS -> seconds
        return stream

    def test_fill_kds_splits_on_keyframe_boundaries(self) -> None:
        frames = [
            self._frame(0, True),
            self._frame(1, False),
            self._frame(2, False),
            self._frame(3, True),
            self._frame(4, False),
            self._frame(5, True),
        ]
        mock_container = MagicMock()
        mock_container.decode.return_value = iter(frames)

        with patch.object(VideoDecoder, "_ensure_open"):
            decoder = VideoDecoder(self.metadata)
            decoder._container = mock_container
            decoder._video_stream = self._stream()

            landing = decoder.seek_to_keyframe(0)
            self.assertEqual(landing.presentation_key, 0)

            first = decoder.fill_kds(1)
            self.assertEqual([p.presentation_key for p in first], [0, 1, 2])
            self.assertEqual(decoder.next_kds_start_pts(), 3)

            second = decoder.fill_kds(1)
            self.assertEqual([p.presentation_key for p in second], [3, 4])
            self.assertEqual(decoder.next_kds_start_pts(), 5)

    def test_fill_kds_multiple_kds_in_one_call(self) -> None:
        frames = [
            self._frame(0, True),
            self._frame(1, False),
            self._frame(2, True),
            self._frame(3, False),
            self._frame(4, True),
        ]
        mock_container = MagicMock()
        mock_container.decode.return_value = iter(frames)

        with patch.object(VideoDecoder, "_ensure_open"):
            decoder = VideoDecoder(self.metadata)
            decoder._container = mock_container
            decoder._video_stream = self._stream()

            decoder.seek_to_keyframe(0)
            pictures = decoder.fill_kds(2)
            self.assertEqual([p.presentation_key for p in pictures], [0, 1, 2, 3])
            self.assertEqual(decoder.next_kds_start_pts(), 4)

    def test_fill_kds_requires_positioned_start(self) -> None:
        from video_comparator.decode.video_decoder import DecodeError

        with patch.object(VideoDecoder, "_ensure_open"):
            decoder = VideoDecoder(self.metadata)
            decoder._container = MagicMock()
            decoder._video_stream = MagicMock()
            with self.assertRaises(DecodeError):
                decoder.fill_kds(1)

    def test_fill_kds_rejects_non_positive_n(self) -> None:
        with patch.object(VideoDecoder, "_ensure_open"):
            decoder = VideoDecoder(self.metadata)
            decoder._container = MagicMock()
            decoder._video_stream = MagicMock()
            with self.assertRaises(ValueError):
                decoder.fill_kds(0)


class TestVideoDecoderAvi640PresentationOrder(unittest.TestCase):
    """Goal state (L decode): KDS output on real AVI preserves PyAV presentation decode order."""

    def setUp(self) -> None:
        from tests.real_media_avi640 import avi640_metadata, require_avi640

        require_avi640(self)
        self.metadata = avi640_metadata()

    def test_fill_kds_from_stream_start_matches_presentation_reference_sequence(self) -> None:
        from tests.real_media_avi640 import (
            REFERENCE_FRAME_COUNT,
            assert_rgb_matches_presentation_reference,
            load_presentation_reference_frames,
        )

        reference_frames = load_presentation_reference_frames(self.metadata, REFERENCE_FRAME_COUNT)
        with VideoDecoder(self.metadata) as decoder:
            pictures = decoder.fill_kds(1, start_pts=self.metadata.stream_start_pts)
            self.assertGreaterEqual(len(pictures), REFERENCE_FRAME_COUNT)
            for index, picture in enumerate(pictures[:REFERENCE_FRAME_COUNT]):
                assert_rgb_matches_presentation_reference(
                    self,
                    picture.frame,
                    index,
                    self.metadata,
                    label=f"fill_kds presentation-order index {index}",
                    reference_frames=reference_frames,
                )

    def test_fill_kds_returned_pictures_remain_stable_after_batch(self) -> None:
        """Each ``DecodedPicture`` must keep its raster after the full KDS batch returns."""
        import numpy as np

        with VideoDecoder(self.metadata) as decoder:
            pictures = decoder.fill_kds(1, start_pts=self.metadata.stream_start_pts)
            self.assertGreaterEqual(len(pictures), 4)
            snapshots = [picture.frame.copy() for picture in pictures[:4]]
            for picture, expected in zip(pictures[:4], snapshots):
                np.testing.assert_array_equal(picture.frame, expected)

    def test_cover_pts_range_preserves_presentation_order_within_span(self) -> None:
        from tests.real_media_avi640 import decode_first_kds_pictures

        kds_pictures = decode_first_kds_pictures(self.metadata, 12)
        self.assertGreaterEqual(len(kds_pictures), 8)
        end_pts = kds_pictures[7][0]
        with VideoDecoder(self.metadata) as decoder:
            range_pictures = decoder.cover_pts_range(self.metadata.stream_start_pts, end_pts)
        range_keys = [picture.presentation_key for picture in range_pictures]
        kds_keys = [pts for pts, _rgb in kds_pictures[: len(range_keys)]]
        self.assertEqual(range_keys, kds_keys)
