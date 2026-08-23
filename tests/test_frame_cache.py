"""Unit tests for FrameCache."""

import threading
import time
import unittest
from pathlib import Path
from unittest import mock
from unittest.mock import MagicMock

import numpy as np

from tests.timelimit import TimeoutSignal
from video_comparator.cache.frame_cache import CacheCapacityError, FrameCache, InvalidPresentationKeyError
from video_comparator.cache.prefill_strategy import PowerOfTwoPrefillStrategy, PrefillMode, PrefillStrategy
from video_comparator.common.types import FrameRequestStatus
from video_comparator.decode.video_decoder import DecodedPicture, VideoDecoder
from video_comparator.sync.presentation_ticks import PtsRange


class _SegmentListStrategy(PrefillStrategy):
    """Test strategy: one single-PTS range per segment id (inclusive ordering)."""

    def __init__(self, segment_ids: list[int]) -> None:
        self._segment_ids = segment_ids

    def prefill_ranges(self) -> list[PtsRange]:
        return [PtsRange(segment_id, segment_id) for segment_id in self._segment_ids]


class TestFrameCache(unittest.TestCase):
    """Cache storage and eviction bookkeeping (decoder-independent)."""

    def test_get_by_presentation_key_returns_defensive_copy(self) -> None:
        """Primary cache API is presentation_key; get returns a defensive copy."""
        frame_cache = FrameCache(max_memory_mb=10)
        frame = np.ones((4, 4, 3), dtype=np.uint8)
        frame_cache.put(9001, frame, presentation_time_seconds=1.25)

        cached = frame_cache.get(9001)
        assert cached is not None
        np.testing.assert_array_equal(cached, frame)
        cached[0, 0, 0] = 0
        again = frame_cache.get(9001)
        assert again is not None
        np.testing.assert_array_equal(again, frame)

    def test_cache_size_tracks_insertion_and_eviction_incrementally(self) -> None:
        """cache_size should reflect insertions and evictions correctly."""
        frame_cache = FrameCache(max_memory_mb=1)
        frame = np.zeros((100, 100, 3), dtype=np.uint8)
        frame_bytes = frame.nbytes

        with TimeoutSignal(1, "put: 100"):
            frame_cache.put(100, frame)
        self.assertEqual(frame_cache.cache_size(), frame_bytes)

        with TimeoutSignal(1, "put: 200"):
            frame_cache.put(200, frame)
        self.assertEqual(frame_cache.cache_size(), frame_bytes * 2)

        for idx in range(2, 80):
            with TimeoutSignal(1, f"put: 300 + {idx}"):
                frame_cache.put(300 + idx, frame)

        self.assertLessEqual(frame_cache.cache_size(), frame_cache.max_memory_bytes)

    def test_protected_presentation_keys_survive_lru_before_unprotected(self) -> None:
        """Strategy-protected keys should not be evicted while unprotected surplus entries exist."""
        frame_cache = FrameCache(max_memory_mb=1)
        frame = np.zeros((90, 90, 3), dtype=np.uint8)
        frame_cache._protected_presentation_keys = [100, 200]
        frame_cache._protected_presentation_keys_set = {100, 200}
        with TimeoutSignal(1, "put: 100"):
            frame_cache.put(100, frame)
        with TimeoutSignal(1, "put: 200"):
            frame_cache.put(200, frame)
        for surplus_key in range(300, 380):
            with TimeoutSignal(1, f"put: {surplus_key}"):
                frame_cache.put(surplus_key, frame)
        self.assertTrue(frame_cache.has_presentation_key(100))
        self.assertTrue(frame_cache.has_presentation_key(200))
        self.assertFalse(frame_cache.has_presentation_key(300))


class TestFrameCacheKDSRequests(unittest.TestCase):
    """Goal-state L3 KDS request service: request_committed / request_preview / prefetch_ranges."""

    @staticmethod
    def _kds_decoder() -> MagicMock:
        decoder = MagicMock(spec=VideoDecoder)
        decoder.metadata = MagicMock(
            total_frames=100, time_base=1.0 / 30.0, stream_start_pts=0, fps=30.0, duration=10.0
        )
        return decoder

    @staticmethod
    def _picture(pts: int, fill: int) -> DecodedPicture:
        return DecodedPicture(
            presentation_key=pts,
            frame=np.full((2, 2, 3), fill, dtype=np.uint8),
            presentation_time_seconds=pts * 0.001,
        )

    def _committed_decoder(self) -> MagicMock:
        """Decoder whose single KDS covers PTS 0,1,2 with the next keyframe far ahead."""
        decoder = self._kds_decoder()
        decoder.fill_kds.return_value = [self._picture(0, 0), self._picture(1, 1), self._picture(2, 2)]
        decoder.has_more_kds.return_value = True
        decoder.next_kds_start_pts.return_value = 100
        return decoder

    def test_request_committed_returns_floor_with_lattice_neighbours(self) -> None:
        cache = FrameCache(max_memory_mb=10)
        decoder = self._committed_decoder()
        cache.attach_decoder(decoder)

        result = cache.request_committed(1)

        self.assertEqual(result.status, FrameRequestStatus.SUCCESS)
        self.assertEqual(result.presentation_key, 1)
        self.assertEqual(result.prev_presentation_pts, 0)
        self.assertEqual(result.next_presentation_pts, 2)
        assert result.frame is not None
        np.testing.assert_array_equal(result.frame, np.full((2, 2, 3), 1, dtype=np.uint8))
        decoder.fill_kds.assert_called_once_with(1, start_pts=1)

    def test_request_committed_selection_is_floor_when_target_between_pictures(self) -> None:
        """A target with no exact PTS returns the last cached picture with PTS <= target."""
        cache = FrameCache(max_memory_mb=10)
        decoder = self._kds_decoder()
        decoder.fill_kds.return_value = [self._picture(0, 0), self._picture(2, 2), self._picture(4, 4)]
        decoder.has_more_kds.return_value = True
        decoder.next_kds_start_pts.return_value = 100
        cache.attach_decoder(decoder)

        result = cache.request_committed(3)  # lattice {0,2,4}; floor(3) == 2
        self.assertEqual(result.presentation_key, 2)
        self.assertEqual(result.prev_presentation_pts, 0)
        self.assertEqual(result.next_presentation_pts, 4)

    def test_second_committed_request_is_cache_only(self) -> None:
        cache = FrameCache(max_memory_mb=10)
        decoder = self._committed_decoder()
        cache.attach_decoder(decoder)

        cache.request_committed(2)
        again = cache.request_committed(1)

        self.assertEqual(again.presentation_key, 1)
        decoder.fill_kds.assert_called_once()

    def test_backward_committed_request_served_from_cache(self) -> None:
        cache = FrameCache(max_memory_mb=10)
        decoder = self._committed_decoder()
        cache.attach_decoder(decoder)

        cache.request_committed(2)
        backward = cache.request_committed(0)

        self.assertEqual(backward.presentation_key, 0)
        self.assertIsNone(backward.prev_presentation_pts)
        self.assertEqual(backward.next_presentation_pts, 1)
        decoder.fill_kds.assert_called_once()

    def test_request_preview_is_keyframes_only(self) -> None:
        cache = FrameCache(max_memory_mb=10)
        decoder = self._kds_decoder()
        decoder.seek_to_keyframe.return_value = self._picture(0, 7)
        cache.attach_decoder(decoder)

        result = cache.request_preview(40)

        self.assertEqual(result.status, FrameRequestStatus.SUCCESS)
        self.assertEqual(result.presentation_key, 0)
        decoder.seek_to_keyframe.assert_called_once_with(40)
        decoder.fill_kds.assert_not_called()

    def test_prefetch_ranges_fills_strategy_ranges(self) -> None:
        cache = FrameCache(max_memory_mb=10)
        decoder = self._kds_decoder()
        decoder.cover_pts_range.side_effect = lambda start, end: [
            self._picture(pts, pts % 256) for pts in range(start, end + 1)
        ]
        strategy = PowerOfTwoPrefillStrategy(
            anchor_pts=0, nominal_frame_period_pts=1, mode=PrefillMode.FORWARD, next_pts=1
        )

        cache.prefetch_ranges(strategy, decoder)

        for pts in (1, 2, 3, 4):
            self.assertTrue(cache.has_presentation_key(pts))
        self.assertEqual(decoder.cover_pts_range.call_count, len(strategy.prefill_ranges()))

    def test_prefetch_ranges_honors_cancellation(self) -> None:
        cache = FrameCache(max_memory_mb=10)
        decoder = self._kds_decoder()
        strategy = PowerOfTwoPrefillStrategy(anchor_pts=0, nominal_frame_period_pts=1, mode=PrefillMode.FORWARD)
        cache._cancellation_event.set()

        cache.prefetch_ranges(strategy, decoder)

        decoder.cover_pts_range.assert_not_called()

    def test_capacity_floor_tracks_largest_gop(self) -> None:
        cache = FrameCache(max_memory_mb=10)
        decoder = self._committed_decoder()  # KDS of 3 pictures
        cache.attach_decoder(decoder)

        cache.request_committed(2)

        self.assertEqual(cache.capacity_floor_frames(), 5)  # ceil(1.5 * 3)
        self.assertEqual(cache.capacity_target_frames(), 6)  # ceil(2.0 * 3)

    def test_negative_target_raises_invalid_presentation_key(self) -> None:
        cache = FrameCache(max_memory_mb=10)
        cache.attach_decoder(self._committed_decoder())
        with self.assertRaises(InvalidPresentationKeyError):
            cache.request_committed(-1)
        with self.assertRaises(InvalidPresentationKeyError):
            cache.request_preview(-1)

    def test_request_without_attached_decoder_raises(self) -> None:
        cache = FrameCache(max_memory_mb=10)
        with self.assertRaises(CacheCapacityError):
            cache.request_committed(0)

    def test_start_background_prefetch_runs_on_worker_thread(self) -> None:
        cache = FrameCache(max_memory_mb=10)
        decoder = self._kds_decoder()
        started = threading.Event()
        worker_ids: list[int] = []

        def slow_cover(start: int, end: int) -> list[DecodedPicture]:
            worker_ids.append(threading.get_ident())
            started.set()
            time.sleep(0.05)
            return [self._picture(start, start % 256)]

        decoder.cover_pts_range.side_effect = slow_cover
        strategy = PowerOfTwoPrefillStrategy(anchor_pts=0, nominal_frame_period_pts=1, mode=PrefillMode.FORWARD)

        cache.start_background_prefetch(strategy, decoder)
        self.assertTrue(started.wait(timeout=1.0))
        cache.cancel_prefetch()

        self.assertEqual(len(worker_ids), 1)
        self.assertNotEqual(worker_ids[0], threading.get_ident())

    def test_cancel_prefetch_joins_worker_before_next_start(self) -> None:
        cache = FrameCache(max_memory_mb=10)
        decoder = self._kds_decoder()
        fill_started = threading.Event()
        release_fill = threading.Event()

        def blocking_cover(start: int, end: int) -> list[DecodedPicture]:
            fill_started.set()
            release_fill.wait(timeout=1.0)
            return [self._picture(start, 0)]

        decoder.cover_pts_range.side_effect = blocking_cover
        strategy = PowerOfTwoPrefillStrategy(anchor_pts=0, nominal_frame_period_pts=1, mode=PrefillMode.FORWARD)

        cache.start_background_prefetch(strategy, decoder)
        self.assertTrue(fill_started.wait(timeout=1.0))
        cache.cancel_prefetch()
        release_fill.set()
        cache.start_background_prefetch(strategy, decoder)
        cache.cancel_prefetch()

    def test_request_committed_preempts_background_prefetch(self) -> None:
        """Synchronous committed requests cancel in-flight prefetch before decode."""
        cache = FrameCache(max_memory_mb=10)
        decoder = self._committed_decoder()
        cache.attach_decoder(decoder)
        prefetch_started = threading.Event()

        def slow_cover(start: int, end: int) -> list[DecodedPicture]:
            prefetch_started.set()
            if cache._cancellation_event.wait(timeout=1.0):
                return []
            return [self._picture(start, start % 256)]

        decoder.cover_pts_range.side_effect = slow_cover
        strategy = PowerOfTwoPrefillStrategy(anchor_pts=0, nominal_frame_period_pts=1, mode=PrefillMode.FORWARD)
        cache.start_background_prefetch(strategy, decoder)
        self.assertTrue(prefetch_started.wait(timeout=1.0))

        result = cache.request_committed(1)

        self.assertEqual(result.status, FrameRequestStatus.SUCCESS)
        self.assertEqual(result.presentation_key, 1)
        decoder.fill_kds.assert_called()

    def test_request_preview_preempts_background_prefetch(self) -> None:
        cache = FrameCache(max_memory_mb=10)
        decoder = self._kds_decoder()
        decoder.seek_to_keyframe.return_value = self._picture(0, 3)
        cache.attach_decoder(decoder)
        prefetch_started = threading.Event()

        def slow_cover(start: int, end: int) -> list[DecodedPicture]:
            prefetch_started.set()
            if cache._cancellation_event.wait(timeout=1.0):
                return []
            return [self._picture(start, 0)]

        decoder.cover_pts_range.side_effect = slow_cover
        strategy = PowerOfTwoPrefillStrategy(anchor_pts=0, nominal_frame_period_pts=1, mode=PrefillMode.FORWARD)
        cache.start_background_prefetch(strategy, decoder)
        self.assertTrue(prefetch_started.wait(timeout=1.0))

        cache.request_preview(5)

        decoder.seek_to_keyframe.assert_called_once_with(5)
        cache.cancel_prefetch()

    def test_backward_lattice_miss_refills_missing_presentation_key(self) -> None:
        """Lattice-step target PTS missing from cache triggers KDS refill (backward miss)."""
        cache = FrameCache(max_memory_mb=10)
        decoder = self._committed_decoder()
        cache.attach_decoder(decoder)

        with TimeoutSignal(1, "request_committed: 2"):
            cache.request_committed(2)
        with cache._lock:
            cache._cache.pop(1, None)
            cache._access_order.pop(1, None)
            cache._frame_sizes.pop(1, None)

        result = cache.request_committed(1, lattice_target=True)

        self.assertEqual(result.status, FrameRequestStatus.SUCCESS)
        self.assertEqual(result.presentation_key, 1)
        self.assertEqual(decoder.fill_kds.call_count, 2)

    def test_committed_target_below_all_picture_pts_returns_out_of_range(self) -> None:
        """L3 inequality rule: non-anchor target with no floor after fill yields OUT_OF_RANGE."""
        cache = FrameCache(max_memory_mb=10)
        decoder = self._kds_decoder()
        decoder.fill_kds.return_value = [self._picture(5, 0), self._picture(6, 1)]
        decoder.has_more_kds.return_value = False
        decoder.next_kds_start_pts.return_value = None
        cache.attach_decoder(decoder)

        result = cache.request_committed(4)

        self.assertEqual(result.status, FrameRequestStatus.OUT_OF_RANGE)
        self.assertIsNone(result.frame)

    def test_anchor_shim_synthesizes_at_stream_start_pts(self) -> None:
        """Stream-open anchor: copy lowest PTS raster to stream_start_pts when floor missing."""
        cache = FrameCache(max_memory_mb=10)
        decoder = self._kds_decoder()
        decoder.fill_kds.return_value = [self._picture(1, 10), self._picture(2, 20), self._picture(3, 30)]
        decoder.has_more_kds.return_value = False
        decoder.next_kds_start_pts.return_value = None
        cache.attach_decoder(decoder)

        result = cache.request_committed(0)

        self.assertEqual(result.status, FrameRequestStatus.SUCCESS)
        self.assertEqual(result.presentation_key, 0)
        self.assertEqual(result.resolved_presentation_time_seconds, 0.0)
        self.assertIsNone(result.prev_presentation_pts)
        self.assertEqual(result.next_presentation_pts, 1)
        assert result.frame is not None
        np.testing.assert_array_equal(result.frame, np.full((2, 2, 3), 10, dtype=np.uint8))

    def test_preview_anchor_shim_at_stream_start_pts(self) -> None:
        """Preview at stream anchor copies landing keyframe raster when anchor PTS has no floor."""
        cache = FrameCache(max_memory_mb=10)
        decoder = self._kds_decoder()
        decoder.seek_to_keyframe.return_value = self._picture(1, 42)
        cache.attach_decoder(decoder)

        result = cache.request_preview(0)

        self.assertEqual(result.status, FrameRequestStatus.SUCCESS)
        self.assertEqual(result.presentation_key, 0)
        self.assertEqual(result.resolved_presentation_time_seconds, 0.0)
        self.assertEqual(result.next_presentation_pts, 1)
        assert result.frame is not None
        np.testing.assert_array_equal(result.frame, np.full((2, 2, 3), 42, dtype=np.uint8))

    def test_committed_at_landing_keyframe_pts_succeeds_after_fill(self) -> None:
        """Committed request at the decoder landing PTS succeeds (contrast with T=0 scheduling gap)."""
        cache = FrameCache(max_memory_mb=10)
        decoder = self._kds_decoder()
        decoder.fill_kds.return_value = [self._picture(1, 0), self._picture(2, 1), self._picture(3, 2)]
        decoder.has_more_kds.return_value = True
        decoder.next_kds_start_pts.return_value = 100
        cache.attach_decoder(decoder)

        result = cache.request_committed(1)

        self.assertEqual(result.status, FrameRequestStatus.SUCCESS)
        self.assertEqual(result.presentation_key, 1)


class TestFrameCachePrefetchIntegration(unittest.TestCase):
    """BP4 prefetch: memory limit, strategy rollover, protected-key replacement."""

    _FRAME_SHAPE = (250, 250, 3)

    @classmethod
    def _frame(cls, fill: int) -> np.ndarray:
        return np.full(cls._FRAME_SHAPE, fill, dtype=np.uint8)

    @classmethod
    def _picture(cls, segment_id: int) -> DecodedPicture:
        return DecodedPicture(
            presentation_key=segment_id,
            frame=cls._frame(segment_id),
            presentation_time_seconds=segment_id * 0.001,
        )

    @classmethod
    def _cache_for_n_frames(cls, n: int) -> FrameCache:
        """Cache sized so exactly ``n`` test frames fit under the memory cap."""
        frame_bytes = cls._frame(0).nbytes
        max_memory_mb = max(1, (n * frame_bytes + 1023) // 1024 // 1024 + 1)
        cache = FrameCache(max_memory_mb=max_memory_mb)
        # Tighten to exact capacity after init (tests only).
        cache.max_memory_bytes = n * frame_bytes
        return cache

    def _segment_decoder(self) -> MagicMock:
        decoder = MagicMock(spec=VideoDecoder)
        decoder.metadata = MagicMock(
            total_frames=100, time_base=1.0 / 30.0, stream_start_pts=0, fps=30.0, duration=10.0
        )
        decoder.cover_pts_range.side_effect = lambda start, end: [self._picture(start)]
        return decoder

    def test_prefetch_stops_at_memory_limit_without_evicting_protected_segments(self) -> None:
        """Strategy segments 1–7 with room for five: fill 1–5, stop before evicting protected keys."""
        cache = self._cache_for_n_frames(5)
        decoder = self._segment_decoder()
        strategy = _SegmentListStrategy([1, 2, 3, 4, 5, 6, 7])

        cache.prefetch_ranges(strategy, decoder)

        for segment_id in (1, 2, 3, 4, 5):
            self.assertTrue(cache.has_presentation_key(segment_id))
        for segment_id in (6, 7):
            self.assertFalse(cache.has_presentation_key(segment_id))
        self.assertEqual(decoder.cover_pts_range.call_count, 6)

    def test_strategy_rollover_evicts_segments_outside_new_strategy(self) -> None:
        """Segments 2–5 cache-hit; segment 6 admits by evicting unprotected segment 1."""
        cache = self._cache_for_n_frames(5)
        decoder = self._segment_decoder()
        cache.prefetch_ranges(_SegmentListStrategy([1, 2, 3, 4, 5, 6, 7]), decoder)
        decoder.cover_pts_range.reset_mock()

        cache.prefetch_ranges(_SegmentListStrategy([2, 3, 4, 5, 6, 7, 8]), decoder)

        for segment_id in (2, 3, 4, 5, 6):
            self.assertTrue(cache.has_presentation_key(segment_id))
        self.assertFalse(cache.has_presentation_key(1))
        self.assertFalse(cache.has_presentation_key(7))
        self.assertFalse(cache.has_presentation_key(8))
        self.assertEqual(
            decoder.cover_pts_range.call_args_list,
            [mock.call(6, 6), mock.call(7, 7)],
        )

    def test_strategy_update_replaces_protected_keys_without_accumulating(self) -> None:
        """A new strategy overwrites the protected set; keys outside it become evictable."""
        cache = self._cache_for_n_frames(3)
        decoder = self._segment_decoder()
        cache.prefetch_ranges(_SegmentListStrategy([1, 2, 3]), decoder)
        self.assertEqual(set(cache._protected_presentation_keys_set), {1, 2, 3})

        cache.prefetch_ranges(_SegmentListStrategy([11, 12, 13]), decoder)

        self.assertEqual(set(cache._protected_presentation_keys_set), {11, 12, 13})
        for segment_id in (1, 2, 3):
            self.assertFalse(cache.has_presentation_key(segment_id))

    def test_prefetch_reverse_near_stream_start_clamps_ranges(self) -> None:
        """Reverse prefill near PTS 0 clamps ranges and still inserts segment 0."""
        cache = FrameCache(max_memory_mb=10)
        decoder = self._segment_decoder()
        strategy = PowerOfTwoPrefillStrategy(anchor_pts=2, nominal_frame_period_pts=1, mode=PrefillMode.REVERSE)

        cache.prefetch_ranges(strategy, decoder)

        self.assertTrue(cache.has_presentation_key(0))
        self.assertTrue(cache.has_presentation_key(1))
        for call in decoder.cover_pts_range.call_args_list:
            start, end = call.args
            self.assertGreaterEqual(start, 0)
            self.assertGreaterEqual(end, 0)

    def test_background_prefetch_completes_when_memory_allows(self) -> None:
        """Worker-thread prefetch fills every strategy segment when under the memory cap."""
        cache = FrameCache(max_memory_mb=10)
        decoder = self._segment_decoder()
        cache.start_background_prefetch(_SegmentListStrategy([10, 11, 12]), decoder)
        deadline = time.time() + 2.0
        while time.time() < deadline:
            if all(cache.has_presentation_key(segment_id) for segment_id in (10, 11, 12)):
                break
            time.sleep(0.01)
        cache.cancel_prefetch()
        for segment_id in (10, 11, 12):
            self.assertTrue(cache.has_presentation_key(segment_id))


_NORMATIVE_SAMPLES = (
    "file_example_AVI_640_800kB_12fps_with_1s_black.mp4",
    "file_example_AVI_480_750kB_24fps_with_1s_black.mp4",
)


class TestTimelineStartCommittedContract(unittest.TestCase):
    """L1 scheduling at T=0 vs L3 committed selection on normative fixtures.

    At stream open, L1 maps T=0 to ``stream_start_pts``. When the first decoded pictures
    sit above that anchor, L3 stream-anchor shim delivers SUCCESS at ``stream_start_pts``.
    """

    def setUp(self) -> None:
        self.sample_data_dir = Path(__file__).parent / "sample_data"

    def _normative_sample(self) -> Path:
        for name in _NORMATIVE_SAMPLES:
            candidate = self.sample_data_dir / name
            if candidate.exists():
                return candidate
        return self.sample_data_dir / _NORMATIVE_SAMPLES[0]

    def test_timeline_zero_committed_succeeds_via_anchor_shim(self) -> None:
        from video_comparator.decode.video_decoder import VideoDecoder
        from video_comparator.media.video_metadata import VideoMetadata
        from video_comparator.sync.timeline_controller import TimelineController

        sample = self._normative_sample()
        if not sample.exists():
            self.skipTest(f"Normative sample not found: {sample}")

        metadata = VideoMetadata.from_path(sample)
        timeline = TimelineController(metadata, metadata)
        decoder = VideoDecoder(metadata)
        cache: FrameCache | None = None
        try:
            timeline_target = timeline.get_resolved_pts_ticks_video1()
            landing_key = decoder.seek_to_keyframe(timeline_target).presentation_key
            self.assertEqual(timeline_target, metadata.stream_start_pts)

            cache = FrameCache(max_memory_mb=50)
            cache.attach_decoder(decoder)
            result = cache.request_committed(timeline_target)

            self.assertEqual(result.status, FrameRequestStatus.SUCCESS)
            self.assertIsNotNone(result.frame)
            self.assertEqual(result.presentation_key, timeline_target)
            if timeline_target < landing_key:
                self.assertEqual(result.resolved_presentation_time_seconds, 0.0)
                self.assertIsNone(result.prev_presentation_pts)
                self.assertEqual(result.next_presentation_pts, landing_key)

            landing_result = cache.request_committed(landing_key)
            self.assertEqual(landing_result.status, FrameRequestStatus.SUCCESS)
            self.assertEqual(landing_result.presentation_key, landing_key)
        finally:
            decoder.close()
            if cache is not None:
                cache.close()


class TestFrameCacheLatticeTargetGoalState(unittest.TestCase):
    """Goal state (L3): lattice_target delivers exact neighbour PTS after refill."""

    def test_lattice_target_after_refill_returns_exact_key_not_floor(self) -> None:
        """Frame-step neighbour PTS must be delivered exactly after KDS refill."""
        cache = FrameCache(max_memory_mb=10)
        decoder = MagicMock(spec=VideoDecoder)
        decoder.metadata = MagicMock(stream_start_pts=0)
        pictures = [
            DecodedPicture(100, np.zeros((2, 2, 3), dtype=np.uint8)),
            DecodedPicture(104, np.ones((2, 2, 3), dtype=np.uint8)),
            DecodedPicture(102, np.full((2, 2, 3), 2, dtype=np.uint8)),
            DecodedPicture(101, np.full((2, 2, 3), 3, dtype=np.uint8)),
            DecodedPicture(103, np.full((2, 2, 3), 4, dtype=np.uint8)),
        ]
        decoder.fill_kds.return_value = pictures
        decoder.has_more_kds.return_value = False
        decoder.next_kds_start_pts.return_value = None
        cache.attach_decoder(decoder)

        cache.request_committed(100)
        with cache._lock:
            cache._cache.pop(101)
            cache._access_order.pop(101, None)
            cache._frame_sizes.pop(101, None)

        result = cache.request_committed(101, lattice_target=True)

        self.assertEqual(result.status, FrameRequestStatus.SUCCESS)
        self.assertEqual(result.presentation_key, 101)


class TestFrameCacheAvi640GoalState(unittest.TestCase):
    """Goal state (L3) on ``file_example_AVI_640_800kB.avi``."""

    def setUp(self) -> None:
        from tests.real_media_avi640 import open_avi640_stack, require_avi640

        require_avi640(self)
        self.metadata, self.decoder, self.cache = open_avi640_stack()

    def tearDown(self) -> None:
        from tests.real_media_avi640 import close_stack

        close_stack(self.decoder, self.cache)

    def test_stream_open_inserts_low_pts_from_first_kds_fill(self) -> None:
        """Stream-open fill must retain early lattice PTS keys (not evicted mid-GOP)."""
        from video_comparator.decode.video_decoder import VideoDecoder

        fresh = VideoDecoder(self.metadata)
        try:
            first_kds = fresh.fill_kds(1, start_pts=self.metadata.stream_start_pts)
        finally:
            fresh.close()

        self.cache.request_committed(self.metadata.stream_start_pts)
        cached = set(self.cache.cached_presentation_keys())
        for picture in first_kds[:16]:
            self.assertIn(
                picture.presentation_key,
                cached,
                msg=(
                    f"missing PTS {picture.presentation_key} after stream-open fill; "
                    f"stream_start_pts={self.metadata.stream_start_pts}"
                ),
            )

    def test_lattice_target_delivers_exact_neighbour_pts_after_forced_miss(self) -> None:
        start = self.cache.request_committed(self.metadata.stream_start_pts)
        target = start.next_presentation_pts
        self.assertIsNotNone(target)
        assert target is not None
        with self.cache._lock:
            self.cache._cache.pop(target)
            self.cache._access_order.pop(target, None)
            self.cache._frame_sizes.pop(target, None)

        result = self.cache.request_committed(target, lattice_target=True)

        self.assertEqual(result.status, FrameRequestStatus.SUCCESS)
        self.assertEqual(result.presentation_key, target)

    def test_forward_lattice_walk_presentation_keys_non_decreasing(self) -> None:
        from tests.real_media_avi640 import assert_values_non_decreasing, walk_forward_lattice

        results = walk_forward_lattice(self.cache, self.metadata.stream_start_pts, 16)
        self.assertGreaterEqual(len(results), 3, msg="expected several lattice neighbours from stream open")

        keys = [result.presentation_key for result in results]
        assert_values_non_decreasing(self, keys, label="presentation_key")

    def test_prefetch_then_forward_lattice_presentation_keys_non_decreasing(self) -> None:
        """Prefetch must not break forward lattice PTS monotonicity."""
        from tests.real_media_avi640 import assert_values_non_decreasing, walk_forward_lattice
        from video_comparator.sync.presentation_ticks import nominal_frame_period_pts_ticks

        step = nominal_frame_period_pts_ticks(self.metadata)
        start = self.cache.request_committed(self.metadata.stream_start_pts)
        strategy = PowerOfTwoPrefillStrategy(
            anchor_pts=start.presentation_key,
            nominal_frame_period_pts=step,
            mode=PrefillMode.FORWARD,
            next_pts=start.next_presentation_pts,
        )
        self.cache.prefetch_ranges(strategy, self.decoder)

        results = walk_forward_lattice(self.cache, start.presentation_key, 16)
        self.assertGreaterEqual(len(results), 3)

        keys = [result.presentation_key for result in results]
        assert_values_non_decreasing(self, keys, label="presentation_key after prefetch")


class TestFrameCacheBP7bStepLatticeGoalState(unittest.TestCase):
    """BP7b goal state: ``KdsSegment`` step lattice and access plans (skipped until implementation)."""

    def setUp(self) -> None:
        from tests.real_media_avi640 import avi640_metadata, open_avi640_stack, require_avi640

        require_avi640(self)
        self.metadata, self.decoder, self.cache = open_avi640_stack()

    def tearDown(self) -> None:
        from tests.real_media_avi640 import close_stack

        close_stack(self.decoder, self.cache)

    def test_consecutive_kds_spans_do_not_overlap_on_avi(self) -> None:
        from tests.real_media_avi640 import kds_segment_span_from_pictures

        first = self.decoder.fill_kds(1, start_pts=self.metadata.stream_start_pts)
        span0 = kds_segment_span_from_pictures(first)
        self.assertTrue(self.decoder.has_more_kds())
        second = self.decoder.fill_kds(1)
        span1 = kds_segment_span_from_pictures(second)
        self.assertLess(span0.max_pts, span1.min_pts)

    @unittest.skip("requires-BP7b")
    def test_step_lattice_neighbours_presentation_time_adjacent_after_stream_open(self) -> None:
        from tests.real_media_avi640 import expected_step_lattice_neighbours, walk_forward_lattice

        start = self.cache.request_committed(self.metadata.stream_start_pts)
        self.assertEqual(start.status, FrameRequestStatus.SUCCESS)
        results = walk_forward_lattice(self.cache, start.presentation_key, 16)
        self.assertGreaterEqual(len(results), 16)
        for result in results[:-1]:
            expected_next = result.presentation_key + 1
            self.assertEqual(result.next_presentation_pts, expected_next)

    @unittest.skip("requires-BP7b")
    def test_playhead_segment_records_plan_rap_and_lookback_n(self) -> None:
        self.fail("KdsSegment table with plan_rap_pts and lookback_n not implemented")

    @unittest.skip("requires-BP7b")
    def test_stream_open_uses_file_start_access_plan(self) -> None:
        result = self.cache.request_committed(self.metadata.stream_start_pts)
        self.assertEqual(result.presentation_key, 1)
        self.assertEqual(result.next_presentation_pts, 2)

    @unittest.skip("requires-BP7b")
    def test_access_plan_lookback_probe_closed_gop_n_is_one(self) -> None:
        self.assertEqual(getattr(self.metadata, "keyframe_lookback_max", 1), 1)
