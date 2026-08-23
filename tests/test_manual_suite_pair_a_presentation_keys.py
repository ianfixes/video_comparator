"""Headless PTS goldens for manual-suite ``VideoExpectation.frame`` (overlay = presentation_key).

Goldens encode **step-lattice / presentation-time** targets per TestSuite.md pair A (0→1→30),
not KDS decode-walk order.
"""

from __future__ import annotations

import unittest
from pathlib import Path

from tests.manual_suite.pair_a_headless import (
    close_dual_playback_stack,
    deliver_and_step_forward,
    open_dual_playback_stack,
    pair_a_avi_path,
    pair_a_cfr_mp4_path,
    v1_presentation_key,
)
from tests.manual_suite.pair_a_pts_goldens import (
    PAIR_A_AVI_AFTER_MT09_NET_PTS,
    PAIR_A_AVI_AFTER_STEP_1_PTS,
    PAIR_A_AVI_AFTER_STEP_30_PTS,
    PAIR_A_CFR_MP4_AFTER_STEP_1_PTS,
    PAIR_A_CFR_MP4_AFTER_STEP_30_PTS,
)
from tests.timelimit import TimeoutSignal
from video_comparator.media.video_metadata import VideoMetadata


class _PairAHeadlessFixture(unittest.TestCase):
    media_path: Path
    metadata: VideoMetadata

    @classmethod
    def setUpClass(cls) -> None:
        if not cls.media_path.is_file():
            raise unittest.SkipTest(f"missing sample media: {cls.media_path}")
        cls.metadata = VideoMetadata.from_path(cls.media_path)

    def _keys_after_forward_steps(self, forward_steps: int) -> int:
        timeline, dec_v1, dec_v2, cache_v1, cache_v2, controller, deliveries = open_dual_playback_stack(self.metadata)
        try:
            with TimeoutSignal(5, f"deliver_and_step_forward: {forward_steps}"):
                deliver_and_step_forward(controller, forward_steps=forward_steps)
            self.assertTrue(deliveries)
            return v1_presentation_key(deliveries)
        finally:
            close_dual_playback_stack(dec_v1, dec_v2, cache_v1, cache_v2)


class TestManualSuitePairAAviPresentationKeys(_PairAHeadlessFixture):
    """Pair A as driven by ``TestManualSuiteSyncIntegration`` (identical AVI ×2)."""

    media_path = pair_a_avi_path()

    def test_stream_open_presentation_key_is_anchor(self) -> None:
        key = self._keys_after_forward_steps(0)
        self.assertEqual(key, self.metadata.stream_start_pts)

    def test_mt00_one_forward_step_overlay_pts(self) -> None:
        """MT-00: first ``step 1`` overlay PTS on pair A AVI."""
        key = self._keys_after_forward_steps(1)
        self.assertEqual(key, PAIR_A_AVI_AFTER_STEP_1_PTS)

    def test_mt01_thirty_forward_steps_overlay_pts(self) -> None:
        """MT-01: ``step 30`` overlay PTS on pair A AVI."""
        key = self._keys_after_forward_steps(30)
        self.assertEqual(key, PAIR_A_AVI_AFTER_STEP_30_PTS)

    def test_mt09_net_five_forward_steps_overlay_pts(self) -> None:
        """MT-09: +30, -30, +5 net overlay PTS on pair A AVI."""
        timeline, dec_v1, dec_v2, cache_v1, cache_v2, controller, deliveries = open_dual_playback_stack(self.metadata)
        try:
            with TimeoutSignal(5, "mt09 step sequence"):
                controller.deliver_current()
                for _ in range(30):
                    controller.frame_step_forward()
                for _ in range(30):
                    controller.frame_step_backward()
                for _ in range(5):
                    controller.frame_step_forward()
            self.assertTrue(deliveries)
            self.assertEqual(v1_presentation_key(deliveries), PAIR_A_AVI_AFTER_MT09_NET_PTS)
        finally:
            close_dual_playback_stack(dec_v1, dec_v2, cache_v1, cache_v2)


class TestManualSuitePairACfrMp4PresentationKeys(_PairAHeadlessFixture):
    """Normative TestSuite pair A media (12 fps CFR MP4 with 1 s black leader)."""

    media_path = pair_a_cfr_mp4_path()

    def test_stream_open_presentation_key_is_anchor(self) -> None:
        key = self._keys_after_forward_steps(0)
        self.assertEqual(key, self.metadata.stream_start_pts)

    def test_one_forward_step_overlay_pts(self) -> None:
        key = self._keys_after_forward_steps(1)
        self.assertEqual(key, PAIR_A_CFR_MP4_AFTER_STEP_1_PTS)

    def test_thirty_forward_steps_overlay_pts(self) -> None:
        key = self._keys_after_forward_steps(30)
        self.assertEqual(key, PAIR_A_CFR_MP4_AFTER_STEP_30_PTS)
