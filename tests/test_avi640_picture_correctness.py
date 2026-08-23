"""Picture-correctness goal-state tests for ``file_example_AVI_640_800kB.avi``.

These tests validate **bitmap identity** and **overlay semantics** against an independent
PyAV ``container.decode`` **KDS decode-walk** reference — not merely monotonic integers.
Step-lattice sequence tests are **BP7b** (`requires-BP7b`).
"""

from __future__ import annotations

import unittest
from typing import List
from unittest.mock import MagicMock

import numpy as np

from tests.real_media_avi640 import (
    REFERENCE_FRAME_COUNT,
    assert_reference_set_matches_candidate_rasters_unordered,
    assert_rgb_matches_presentation_reference,
    assert_rgb_matches_reference_at_pts,
    assert_values_non_decreasing,
    avi640_metadata,
    best_partner_stats_per_reference,
    close_stack,
    decode_first_kds_pictures,
    frame_signature,
    load_presentation_reference_by_pts,
    load_presentation_reference_frames,
    match_reference_rasters_to_candidates_unordered,
    open_avi640_stack,
    raster_diff_stats,
    require_avi640,
    rgb_rasters_equal,
    walk_forward_lattice,
)
from tests.timelimit import TimeoutSignal
from video_comparator.app.application import Application
from video_comparator.cache.frame_cache import FrameCache
from video_comparator.cache.frame_result import FrameResult
from video_comparator.common.types import FrameRequestStatus
from video_comparator.config.settings_manager import SettingsManager
from video_comparator.decode.video_decoder import VideoDecoder
from video_comparator.errors.error_handler import ErrorHandler
from video_comparator.media.video_metadata import VideoMetadata
from video_comparator.playback.playback_controller import PlaybackController
from video_comparator.sync.timeline_controller import TimelineController


class _Avi640PictureFixture(unittest.TestCase):
    """Common AVI sample + PyAV KDS decode-walk reference."""

    metadata: VideoMetadata
    reference_frames: List[np.ndarray]
    reference_by_pts: dict[int, np.ndarray]

    def setUp(self) -> None:
        require_avi640(self)
        self.metadata = avi640_metadata()
        self.reference_frames = load_presentation_reference_frames(self.metadata, REFERENCE_FRAME_COUNT)
        self.reference_by_pts = load_presentation_reference_by_pts(self.metadata, REFERENCE_FRAME_COUNT)


class TestAvi640DecoderKdsVsPresentationReference(_Avi640PictureFixture):
    """Prerequisite: KDS decode must contain every presentation-reference raster before order tests."""

    KDS_POOL_SIZE = 32

    def test_kds_rasters_match_presentation_reference_set_without_ordering(self) -> None:
        """Each presentation-reference frame must appear in the KDS pool (one-to-one, order ignored)."""
        pictures = decode_first_kds_pictures(self.metadata, self.KDS_POOL_SIZE)
        self.assertGreaterEqual(len(pictures), REFERENCE_FRAME_COUNT)
        kds_frames = [rgb for _pts, rgb in pictures]

        assert_reference_set_matches_candidate_rasters_unordered(
            self,
            self.reference_frames,
            kds_frames,
            label="decoder KDS walk",
        )


class TestAvi640KdsVsPresentationReferenceDiffAnalysis(_Avi640PictureFixture):
    """Characterize KDS vs presentation-reference matching (pool size, greedy assignment)."""

    KDS_POOL_SIZE = 32
    reference_frames: List[np.ndarray]
    kds_frames: List[np.ndarray]

    @classmethod
    def setUpClass(cls) -> None:
        probe = cls()
        probe.setUp()
        cls.reference_frames = probe.reference_frames
        pictures = decode_first_kds_pictures(probe.metadata, cls.KDS_POOL_SIZE)
        if len(pictures) < REFERENCE_FRAME_COUNT:
            raise unittest.SkipTest(f"need at least {REFERENCE_FRAME_COUNT} KDS pictures")
        cls.kds_frames = [rgb for _pts, rgb in pictures]

    def _pools(self) -> tuple[List[np.ndarray], List[np.ndarray]]:
        return self.reference_frames, self.kds_frames

    def test_unrelated_reference_kds_pairs_are_not_exact_matches(self) -> None:
        """Control: unrelated index pairs must not be pixel-identical (guards static-video false positives)."""
        reference_frames, kds_frames = self._pools()
        offset = max(1, len(kds_frames) // 4)
        unrelated_diffs: List[int] = []
        false_exact = 0

        for index, reference_rgb in enumerate(reference_frames):
            kds_rgb = kds_frames[(index + offset) % len(kds_frames)]
            unrelated_diffs.append(raster_diff_stats(reference_rgb, kds_rgb).max_abs_diff)
            if rgb_rasters_equal(reference_rgb, kds_rgb):
                false_exact += 1

        self.assertGreater(float(np.mean(unrelated_diffs)), 0.0)
        self.assertEqual(false_exact, 0, msg=f"unrelated pairs produced {false_exact} false exact matches")

    def test_majority_of_reference_frames_have_exact_kds_partner_in_pool(self) -> None:
        """Each presentation-reference frame should have a pixel-identical KDS partner somewhere."""
        reference_frames, kds_frames = self._pools()
        best = best_partner_stats_per_reference(reference_frames, kds_frames)
        exact = [index for index, stats in enumerate(best) if stats.max_abs_diff == 0]

        self.assertGreaterEqual(
            len(exact),
            REFERENCE_FRAME_COUNT // 2,
            msg=(
                f"expected a majority of exact matches; got {len(exact)}/{REFERENCE_FRAME_COUNT}; "
                f"per-ref min max_diff={[s.max_abs_diff for s in best]!r}"
            ),
        )

    def test_greedy_unmatched_references_still_have_exact_pool_partner(self) -> None:
        """Greedy matching can miss references that still have an exact KDS partner in the pool."""
        reference_frames, kds_frames = self._pools()
        _matches, unmatched = match_reference_rasters_to_candidates_unordered(reference_frames, kds_frames)
        if not unmatched:
            self.skipTest("greedy matching covered all references")

        best = best_partner_stats_per_reference(reference_frames, kds_frames)
        for reference_index in unmatched:
            self.assertEqual(
                best[reference_index].max_abs_diff,
                0,
                msg=(
                    f"greedy left reference[{reference_index}] unmatched but best pool "
                    f"max_diff={best[reference_index].max_abs_diff}"
                ),
            )


class TestAvi640DecoderPictureCorrectness(_Avi640PictureFixture):
    """L decode: KDS output must match PyAV presentation-order reference at each CFR index."""

    def test_first_kds_pictures_match_presentation_reference_sequence(self) -> None:
        with TimeoutSignal(1, "decode_first_kds_pictures"):
            pictures = decode_first_kds_pictures(self.metadata, REFERENCE_FRAME_COUNT)
        self.assertGreaterEqual(len(pictures), REFERENCE_FRAME_COUNT)

        for index, (_pts, rgb) in enumerate(pictures[:REFERENCE_FRAME_COUNT]):
            assert_rgb_matches_presentation_reference(
                self,
                rgb,
                index,
                self.metadata,
                label=f"decoder presentation-order index {index}",
                reference_frames=self.reference_frames,
            )

    def test_fill_kds_raster_at_pts_matches_same_pts_in_fresh_decoder_walk(self) -> None:
        """Same PTS key via stream-open KDS walk vs a fresh walk must yield identical pixels."""
        with TimeoutSignal(1, "decode_first_kds_pictures"):
            pictures = decode_first_kds_pictures(self.metadata, 8)
        self.assertGreaterEqual(len(pictures), 4)

        target_pts, batch_rgb = pictures[3]
        solo_rgb: np.ndarray | None = None
        with TimeoutSignal(2, "fresh decoder fill_kds walk"):
            with VideoDecoder(self.metadata) as decoder:
                walk = decoder.fill_kds(1, start_pts=self.metadata.stream_start_pts)
                fills = 0
                while fills < 16:
                    for picture in walk:
                        if picture.presentation_key == target_pts:
                            solo_rgb = picture.frame
                            break
                    if solo_rgb is not None or not decoder.has_more_kds():
                        break
                    walk = decoder.fill_kds(1)
                    fills += 1

        self.assertIsNotNone(solo_rgb)
        assert solo_rgb is not None
        if not np.array_equal(batch_rgb, solo_rgb):
            max_diff = int(np.max(np.abs(batch_rgb.astype(np.int16) - solo_rgb.astype(np.int16))))
            self.fail(f"PTS {target_pts}: fill_kds raster differs from fresh-walk raster (max_diff={max_diff})")


class TestAvi640CachePictureCorrectness(_Avi640PictureFixture):
    """L3: cache delivery must return correct rasters keyed by PTS."""

    def setUp(self) -> None:
        require_avi640(self)
        self.metadata, self.decoder, self.cache = open_avi640_stack()
        self.reference_frames = load_presentation_reference_frames(self.metadata, REFERENCE_FRAME_COUNT)
        self.reference_by_pts = load_presentation_reference_by_pts(self.metadata, REFERENCE_FRAME_COUNT)

    def tearDown(self) -> None:
        close_stack(self.decoder, self.cache)

    def test_stream_open_committed_raster_matches_reference_at_anchor_pts(self) -> None:
        with TimeoutSignal(5, "request_committed: stream_start_pts"):
            result = self.cache.request_committed(self.metadata.stream_start_pts)
        self.assertEqual(result.status, FrameRequestStatus.SUCCESS)
        self.assertEqual(result.presentation_key, self.metadata.stream_start_pts)
        assert result.frame is not None
        assert_rgb_matches_reference_at_pts(
            self,
            result.frame,
            result.presentation_key,
            self.reference_by_pts,
            label="stream-open committed delivery",
            metadata=self.metadata,
        )

    def test_stream_open_fill_cached_pictures_match_decoder_walk(self) -> None:
        """Stream-open fill must insert the same rasters as an independent KDS walk."""
        with TimeoutSignal(1, "decode_first_kds_pictures"):
            kds_pictures = decode_first_kds_pictures(self.metadata, 6)
        self.assertGreaterEqual(len(kds_pictures), 4)

        with TimeoutSignal(5, "request_committed: stream_start_pts"):
            self.cache.request_committed(self.metadata.stream_start_pts)

        for pts, kds_rgb in kds_pictures[:4]:
            with TimeoutSignal(1, f"cache.get: pts={pts}"):
                cached_rgb = self.cache.get(pts)
            self.assertIsNotNone(cached_rgb, msg=f"PTS {pts} missing from cache after stream-open fill")
            assert cached_rgb is not None
            if not np.array_equal(cached_rgb, kds_rgb):
                max_diff = int(np.max(np.abs(cached_rgb.astype(np.int16) - kds_rgb.astype(np.int16))))
                self.fail(f"cache raster at PTS {pts} differs from decoder walk (max_diff={max_diff})")

    def test_lattice_forward_walk_rasters_match_reference_at_delivered_pts(self) -> None:
        with TimeoutSignal(2, "walk_forward_lattice"):
            results = walk_forward_lattice(self.cache, self.metadata.stream_start_pts, REFERENCE_FRAME_COUNT)
        self.assertGreaterEqual(len(results), 4)

        keys = [result.presentation_key for result in results]
        assert_values_non_decreasing(self, keys, label="presentation_key")

        for result in results:
            self.assertEqual(result.status, FrameRequestStatus.SUCCESS)
            assert result.frame is not None
            assert_rgb_matches_reference_at_pts(
                self,
                result.frame,
                result.presentation_key,
                self.reference_by_pts,
                label=f"lattice walk (presentation_key={result.presentation_key})",
                metadata=self.metadata,
            )

    def test_forward_lattice_steps_change_raster_when_pts_increases(self) -> None:
        with TimeoutSignal(2, "walk_forward_lattice"):
            results = walk_forward_lattice(self.cache, self.metadata.stream_start_pts, 12)
        self.assertGreaterEqual(len(results), 4)

        prev_pts: int | None = None
        prev_signature: int | None = None
        for index, result in enumerate(results):
            assert result.frame is not None
            signature = frame_signature(result.frame)
            if prev_pts is not None and result.presentation_key > prev_pts:
                stepped_anchor_to_first_neighbour = index == 1 and prev_pts == self.metadata.stream_start_pts
                if not stepped_anchor_to_first_neighbour:
                    self.assertNotEqual(
                        signature,
                        prev_signature,
                        msg=(
                            f"PTS {prev_pts}->{result.presentation_key} "
                            "reused identical raster on strict PTS increase"
                        ),
                    )
            prev_pts = result.presentation_key
            prev_signature = signature

    def test_cache_raster_matches_decoder_for_same_pts(self) -> None:
        with TimeoutSignal(1, "decode_first_kds_pictures"):
            pictures = decode_first_kds_pictures(self.metadata, 6)
        self.assertGreaterEqual(len(pictures), 4)

        with TimeoutSignal(5, "request_committed: stream_start_pts"):
            self.cache.request_committed(self.metadata.stream_start_pts)
        for pts, decoder_rgb in pictures[:4]:
            with TimeoutSignal(5, f"request_committed: pts={pts}"):
                result = self.cache.request_committed(pts, lattice_target=True)
            self.assertEqual(result.status, FrameRequestStatus.SUCCESS)
            assert result.frame is not None
            if not np.array_equal(result.frame, decoder_rgb):
                max_diff = int(np.max(np.abs(result.frame.astype(np.int16) - decoder_rgb.astype(np.int16))))
                self.fail(f"cache raster at PTS {pts} differs from decoder reference (max_diff={max_diff})")


class TestAvi640PlaybackPictureCorrectness(_Avi640PictureFixture):
    """L2: lattice frame step must paint presentation-reference rasters."""

    def setUp(self) -> None:
        super().setUp()
        self.timeline_controller = TimelineController(self.metadata, self.metadata)
        self.decoder_video1 = VideoDecoder(self.metadata)
        self.decoder_video2 = VideoDecoder(self.metadata)
        self.frame_cache_video1 = FrameCache(max_memory_mb=100)
        self.frame_cache_video2 = FrameCache(max_memory_mb=100)
        self.error_handler = MagicMock(spec=ErrorHandler)
        self.callbacks: List[tuple[FrameResult, FrameResult]] = []
        self.controller = PlaybackController(
            self.timeline_controller,
            self.decoder_video1,
            self.decoder_video2,
            self.frame_cache_video1,
            self.frame_cache_video2,
            self.error_handler,
            frame_callback=lambda r1, r2, *_: self.callbacks.append((r1, r2)),
        )

    def tearDown(self) -> None:
        close_stack(self.decoder_video1, self.frame_cache_video1)
        close_stack(self.decoder_video2, self.frame_cache_video2)

    def _deliveries_v1(self) -> List[FrameResult]:
        return [pair[0] for pair in self.callbacks]

    def test_deliver_current_raster_matches_reference_at_anchor_pts(self) -> None:
        with TimeoutSignal(5, "deliver_current"):
            self.controller.deliver_current()
        r1 = self.callbacks[-1][0]
        assert r1.frame is not None
        assert_rgb_matches_reference_at_pts(
            self,
            r1.frame,
            r1.presentation_key,
            self.reference_by_pts,
            label="deliver_current at T=0",
            metadata=self.metadata,
        )

    def test_forward_steps_paint_reference_rasters_at_delivered_pts(self) -> None:
        with TimeoutSignal(5, "deliver_current"):
            self.controller.deliver_current()
        for _ in range(1, REFERENCE_FRAME_COUNT):
            self.controller.frame_step_forward()
            r1 = self.callbacks[-1][0]
            assert r1.frame is not None
            assert_rgb_matches_reference_at_pts(
                self,
                r1.frame,
                r1.presentation_key,
                self.reference_by_pts,
                label=f"frame_step_forward (presentation_key={r1.presentation_key})",
                metadata=self.metadata,
            )

    def test_forward_steps_presentation_keys_non_decreasing(self) -> None:
        with TimeoutSignal(5, "deliver_current"):
            self.controller.deliver_current()
        keys = [self._deliveries_v1()[0].presentation_key]
        for _ in range(REFERENCE_FRAME_COUNT - 1):
            self.controller.frame_step_forward()
            keys.append(self._deliveries_v1()[-1].presentation_key)
        assert_values_non_decreasing(self, keys, label="presentation_key (overlay Frame: PTS)")


class TestAvi640ApplicationPictureCorrectness(_Avi640PictureFixture):
    """L4: Application / REPL step path must deliver presentation-reference rasters."""

    def setUp(self) -> None:
        super().setUp()
        self.settings_manager = MagicMock(spec=SettingsManager)
        self.error_handler = MagicMock(spec=ErrorHandler)
        self.timeline_controller = TimelineController(self.metadata, self.metadata)
        self.decoder_video1 = VideoDecoder(self.metadata)
        self.decoder_video2 = VideoDecoder(self.metadata)
        self.frame_cache_video1 = FrameCache(max_memory_mb=100)
        self.frame_cache_video2 = FrameCache(max_memory_mb=100)
        self.deliveries: List[tuple[FrameResult, FrameResult]] = []
        self.playback_controller = PlaybackController(
            self.timeline_controller,
            self.decoder_video1,
            self.decoder_video2,
            self.frame_cache_video1,
            self.frame_cache_video2,
            self.error_handler,
            frame_callback=lambda r1, r2, *_: self.deliveries.append((r1, r2)),
        )
        self.application = Application(
            settings_manager=self.settings_manager,
            error_handler=self.error_handler,
        )
        self.application.timeline_controller = self.timeline_controller
        self.application.metadata_video1 = self.metadata
        self.application.metadata_video2 = self.metadata
        self.application.decoder_video1 = self.decoder_video1
        self.application.decoder_video2 = self.decoder_video2
        self.application.frame_cache_video1 = self.frame_cache_video1
        self.application.frame_cache_video2 = self.frame_cache_video2
        self.application.playback_controller = self.playback_controller
        self.application.control_panel = MagicMock()
        self.application.control_panel.timeline_slider = MagicMock()

    def tearDown(self) -> None:
        close_stack(self.decoder_video1, self.frame_cache_video1)
        close_stack(self.decoder_video2, self.frame_cache_video2)

    def test_script_step_deliveries_match_reference_at_delivered_pts(self) -> None:
        with TimeoutSignal(5, "deliver_current"):
            self.playback_controller.deliver_current()
        for _ in range(1, REFERENCE_FRAME_COUNT):
            result = self.application.execute_script_command("step 1")
            self.assertTrue(str(result).startswith("OK:"), msg=str(result))
            r1 = self.deliveries[-1][0]
            assert r1.frame is not None
            assert_rgb_matches_reference_at_pts(
                self,
                r1.frame,
                r1.presentation_key,
                self.reference_by_pts,
                label=f"execute_script_command step 1 (presentation_key={r1.presentation_key})",
                metadata=self.metadata,
            )

    def test_script_step_increasing_pts_coincides_with_changing_raster(self) -> None:
        with TimeoutSignal(5, "deliver_current"):
            self.playback_controller.deliver_current()
        signatures: List[int] = []
        keys: List[int] = []

        for _ in range(1, 9):
            self.application.execute_script_command("step 1")
            r1 = self.deliveries[-1][0]
            assert r1.frame is not None
            signatures.append(frame_signature(r1.frame))
            keys.append(r1.presentation_key)
            assert_rgb_matches_reference_at_pts(
                self,
                r1.frame,
                r1.presentation_key,
                self.reference_by_pts,
                label=f"script step raster at PTS {r1.presentation_key}",
                metadata=self.metadata,
            )

        self.assertGreaterEqual(len(set(signatures)), 6)
        for prev_index in range(1, len(keys)):
            if keys[prev_index] > keys[prev_index - 1]:
                self.assertNotEqual(signatures[prev_index], signatures[prev_index - 1])


class TestAvi640BP7bStepLatticeGoalState(_Avi640PictureFixture):
    """BP7b: step-lattice sequence and stream-open Policy A (skipped until implementation)."""

    @unittest.skip("requires-BP7b")
    def test_first_forward_step_pts_one_and_T_one_frame_period(self) -> None:
        from video_comparator.sync.presentation_ticks import nominal_frame_period_pts_ticks

        metadata, decoder, cache = open_avi640_stack()
        try:
            timeline = TimelineController(metadata, metadata)
            controller = PlaybackController(
                timeline,
                decoder,
                decoder,
                cache,
                cache,
                MagicMock(spec=ErrorHandler),
            )
            controller.deliver_current()
            period = nominal_frame_period_pts_ticks(metadata)
            t_before = timeline.get_master_position_ticks()
            controller.frame_step_forward()
            t_after = timeline.get_master_position_ticks()
            self.assertLessEqual(abs(t_after - t_before - period), period)
            r1 = controller._last_result_video1
            assert r1 is not None
            self.assertEqual(r1.presentation_key, 1)
        finally:
            close_stack(decoder, cache)

    @unittest.skip("requires-BP7b")
    def test_open_gop_access_plan_fills_prime_chain_before_playhead(self) -> None:
        self.skipTest("no open-GOP normative sample in tests/sample_data/")
