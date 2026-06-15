"""Unit tests for FrameRequestStatus and FrameResult classes."""

import unittest

import numpy as np

from video_comparator.cache.frame_result import FrameResult
from video_comparator.common.types import FrameRequestStatus
from video_comparator.decode.video_decoder import DecodeError, SeekError


class TestFrameRequestStatus(unittest.TestCase):
    """Test cases for FrameRequestStatus enum."""

    def test_enum_values_exist(self) -> None:
        """Test that all expected enum values exist and are accessible."""
        expected_values = {
            "SUCCESS",
            "CANCELLED",
            "DECODE_ERROR",
            "SEEK_ERROR",
            "OUT_OF_RANGE",
        }
        actual_values = {status.name for status in FrameRequestStatus}
        self.assertEqual(expected_values, actual_values)

    def test_enum_values_are_unique(self) -> None:
        """Test that all enum values are unique."""
        values = [
            FrameRequestStatus.SUCCESS,
            FrameRequestStatus.CANCELLED,
            FrameRequestStatus.DECODE_ERROR,
            FrameRequestStatus.SEEK_ERROR,
            FrameRequestStatus.OUT_OF_RANGE,
        ]
        unique_values = set(values)
        self.assertEqual(len(values), len(unique_values))

    def test_enum_can_be_compared(self) -> None:
        """Test that enum values can be compared for equality."""
        self.assertEqual(FrameRequestStatus.SUCCESS, FrameRequestStatus.SUCCESS)
        self.assertNotEqual(FrameRequestStatus.SUCCESS, FrameRequestStatus.CANCELLED)


class TestFrameResult(unittest.TestCase):
    """Test cases for FrameResult dataclass (KDS delivery package)."""

    def test_success_defaults_presentation_metadata(self) -> None:
        """A bare success package carries the frame and unknown presentation identity defaults."""
        frame = np.zeros((1080, 1920, 3), dtype=np.uint8)
        result = FrameResult(frame=frame, status=FrameRequestStatus.SUCCESS)

        assert result.frame is not None
        np.testing.assert_array_equal(result.frame, frame)
        self.assertEqual(result.status, FrameRequestStatus.SUCCESS)
        self.assertIsNone(result.error)
        self.assertEqual(result.presentation_key, -1)
        self.assertEqual(result.presentation_ordinal, -1)
        self.assertIsNone(result.resolved_presentation_time_seconds)
        self.assertIsNone(result.prev_presentation_pts)
        self.assertIsNone(result.next_presentation_pts)

    def test_carries_presentation_identity_and_lattice(self) -> None:
        """The package exposes the delivered picture's PTS, time, ordinal, and lattice neighbours."""
        result = FrameResult(
            frame=None,
            status=FrameRequestStatus.SUCCESS,
            presentation_key=48000,
            resolved_presentation_time_seconds=0.5,
            presentation_ordinal=12,
            prev_presentation_pts=46500,
            next_presentation_pts=49500,
        )
        self.assertEqual(result.presentation_key, 48000)
        self.assertEqual(result.resolved_presentation_time_seconds, 0.5)
        self.assertEqual(result.presentation_ordinal, 12)
        self.assertEqual(result.prev_presentation_pts, 46500)
        self.assertEqual(result.next_presentation_pts, 49500)

    def test_error_statuses_carry_exception(self) -> None:
        """Decode/seek/out-of-range packages carry the originating exception and no frame."""
        for status, error in (
            (FrameRequestStatus.DECODE_ERROR, DecodeError("decode failed")),
            (FrameRequestStatus.SEEK_ERROR, SeekError("seek failed")),
            (FrameRequestStatus.OUT_OF_RANGE, ValueError("out of range")),
        ):
            result = FrameResult(frame=None, status=status, error=error, presentation_key=7)
            self.assertIsNone(result.frame)
            self.assertEqual(result.status, status)
            self.assertIs(result.error, error)
            self.assertEqual(result.presentation_key, 7)

    def test_dataclass_is_frozen(self) -> None:
        """Test that FrameResult is frozen (immutable)."""
        from dataclasses import FrozenInstanceError

        result = FrameResult(frame=np.zeros((480, 640, 3), dtype=np.uint8), status=FrameRequestStatus.SUCCESS)
        with self.assertRaises(FrozenInstanceError):
            result.presentation_key = 20  # type: ignore # we're literally testing the frozenness of the dataclass
