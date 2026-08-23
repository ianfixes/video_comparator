"""Unit tests for PlaybackController class."""

import unittest
from pathlib import Path
from typing import Optional
from unittest.mock import MagicMock

import numpy as np

from tests.frame_cache_stubs import wire_frame_cache_playback_fetch
from video_comparator.app.application import Application
from video_comparator.cache.frame_cache import FrameCache, InvalidPresentationKeyError
from video_comparator.cache.frame_result import FrameResult
from video_comparator.cache.prefill_strategy import PrefillMode
from video_comparator.common.types import FrameRequestStatus, PlaybackDirection, PlaybackState
from video_comparator.config.settings_manager import SettingsManager
from video_comparator.decode.video_decoder import VideoDecoder
from video_comparator.errors.error_handler import ErrorHandler
from video_comparator.media.video_metadata import VideoMetadata
from video_comparator.playback.playback_controller import DeliveryMode, PlaybackController
from video_comparator.sync.presentation_ticks import nominal_frame_period_pts_ticks, presentation_pts_ticks_from_seconds
from video_comparator.sync.timeline_controller import TimelineController
from video_comparator.sync.timeline_ticks import master_ticks_to_seconds, seconds_to_master_ticks


class TestPlaybackController(unittest.TestCase):
    """State machine, timed play, tick advancement, and lattice frame-step."""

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

        self.timeline_controller = TimelineController(self.metadata_30fps, self.metadata_24fps)
        self.decoder_video1 = MagicMock(spec=VideoDecoder)
        self.decoder_video1.metadata = self.metadata_30fps
        self.decoder_video2 = MagicMock(spec=VideoDecoder)
        self.decoder_video2.metadata = self.metadata_24fps
        self.frame_cache_video1 = MagicMock(spec=FrameCache)
        self.frame_cache_video2 = MagicMock(spec=FrameCache)
        wire_frame_cache_playback_fetch(self.frame_cache_video1, self.frame_cache_video2)
        self.error_handler = MagicMock(spec=ErrorHandler)

    def _controller(self) -> PlaybackController:
        return PlaybackController(
            self.timeline_controller,
            self.decoder_video1,
            self.decoder_video2,
            self.frame_cache_video1,
            self.frame_cache_video2,
            self.error_handler,
        )

    def test_initial_state_is_stopped(self) -> None:
        """Test initial state is STOPPED."""
        self.assertEqual(self._controller().state, PlaybackState.STOPPED)

    def test_state_transition_stopped_to_playing(self) -> None:
        """Test state transition STOPPED → PLAYING."""
        controller = self._controller()
        controller.play()
        self.assertEqual(controller.state, PlaybackState.PLAYING)

    def test_state_transition_playing_to_paused(self) -> None:
        """Test state transition PLAYING → PAUSED."""
        controller = self._controller()
        controller.play()
        controller.pause()
        self.assertEqual(controller.state, PlaybackState.PAUSED)

    def test_state_transition_paused_to_playing(self) -> None:
        """Test state transition PAUSED → PLAYING."""
        controller = self._controller()
        controller.play()
        controller.pause()
        controller.play()
        self.assertEqual(controller.state, PlaybackState.PLAYING)

    def test_state_transition_playing_to_stopped(self) -> None:
        """Test state transition PLAYING → STOPPED resets master timeline to start."""
        controller = self._controller()
        controller.play()
        controller.stop()
        self.assertEqual(controller.state, PlaybackState.STOPPED)
        self.assertEqual(self.timeline_controller.current_position, 0.0)

    def test_state_transition_paused_to_stopped(self) -> None:
        """Test state transition PAUSED → STOPPED."""
        controller = self._controller()
        controller.play()
        controller.pause()
        controller.stop()
        self.assertEqual(controller.state, PlaybackState.STOPPED)
        self.assertEqual(self.timeline_controller.current_position, 0.0)

    def test_frame_step_forward_when_paused(self) -> None:
        """Frame-step forward advances the timeline when paused."""
        controller = self._controller()
        controller.play()
        controller.pause()
        initial_position = self.timeline_controller.current_position
        controller.frame_step_forward()
        self.assertGreater(self.timeline_controller.current_position, initial_position)

    def test_frame_step_forward_when_playing(self) -> None:
        """Frame-step forward advances the timeline when playing."""
        controller = self._controller()
        controller.play()
        initial_position = self.timeline_controller.current_position
        controller.frame_step_forward()
        self.assertGreater(self.timeline_controller.current_position, initial_position)

    def test_frame_step_backward_when_paused(self) -> None:
        """Frame-step backward retreats the timeline when paused."""
        controller = self._controller()
        controller.play()
        self.timeline_controller.set_position(1.0)
        controller.pause()
        initial_position = self.timeline_controller.current_position
        controller.frame_step_backward()
        self.assertLess(self.timeline_controller.current_position, initial_position)

    def test_frame_step_backward_when_playing(self) -> None:
        """Frame-step backward retreats the timeline when playing."""
        controller = self._controller()
        controller.play()
        self.timeline_controller.set_position(1.0)
        initial_position = self.timeline_controller.current_position
        controller.frame_step_backward()
        self.assertLess(self.timeline_controller.current_position, initial_position)

    def test_frame_step_forward_requests_correct_frames(self) -> None:
        """Frame-step cancels prefetch then requests one committed picture per stream (lattice-led)."""
        controller = self._controller()
        controller.play()
        self.frame_cache_video1.request_committed.reset_mock()
        self.frame_cache_video2.request_committed.reset_mock()
        controller.frame_step_forward()

        self.frame_cache_video1.cancel_prefetch.assert_called_once()
        self.frame_cache_video2.cancel_prefetch.assert_called_once()
        self.frame_cache_video1.request_committed.assert_called_once()
        self.frame_cache_video2.request_committed.assert_called_once()

    def test_frame_step_backward_requests_correct_frames(self) -> None:
        """Frame-step backward requests one committed picture per stream after master **T** moves back."""
        controller = self._controller()
        controller.play()
        self.timeline_controller.set_position(1.0)
        self.frame_cache_video1.request_committed.reset_mock()
        self.frame_cache_video2.request_committed.reset_mock()
        controller.frame_step_backward()

        self.frame_cache_video1.cancel_prefetch.assert_called_once()
        self.frame_cache_video2.cancel_prefetch.assert_called_once()
        self.frame_cache_video1.request_committed.assert_called_once()
        self.frame_cache_video2.request_committed.assert_called_once()

    def test_tick_loop_advances_master_in_tick_space(self) -> None:
        """Test tick loop advances master **T** in tick space."""
        controller = self._controller()
        controller.play()
        initial_ticks = self.timeline_controller.get_master_position_ticks()
        controller.tick(0.1)
        self.assertGreater(self.timeline_controller.get_master_position_ticks(), initial_ticks)
        self.assertEqual(
            self.timeline_controller.get_master_position_ticks() - initial_ticks,
            seconds_to_master_ticks(0.1),
        )

    def test_playback_speed_adjustment(self) -> None:
        """Test playback speed adjustment scales tick advancement."""
        controller = self._controller()
        controller.set_playback_speed(2.0)
        self.assertEqual(controller.playback_speed, 2.0)

        controller.play()
        initial_position = self.timeline_controller.current_position
        controller.tick(0.1)
        delta = self.timeline_controller.current_position - initial_position
        self.assertAlmostEqual(delta, 0.2, places=5)

    def test_playback_speed_validation(self) -> None:
        """Test playback speed validation."""
        controller = self._controller()
        with self.assertRaises(ValueError):
            controller.set_playback_speed(0.0)
        with self.assertRaises(ValueError):
            controller.set_playback_speed(-1.0)

    def test_edge_case_step_at_start_of_video(self) -> None:
        """Test edge case: step backward at start of video stays clamped."""
        controller = self._controller()
        controller.play()
        self.timeline_controller.set_position(0.0)
        controller.frame_step_backward()
        self.assertEqual(self.timeline_controller.current_position, 0.0)

    def test_edge_case_step_at_end_of_video(self) -> None:
        """Test edge case: step forward at end of video stays clamped."""
        controller = self._controller()
        controller.play()
        max_duration = min(self.metadata_30fps.duration, self.metadata_24fps.duration)
        self.timeline_controller.set_position(max_duration)
        initial_position = self.timeline_controller.current_position
        controller.frame_step_forward()
        self.assertEqual(self.timeline_controller.current_position, initial_position)

    def _effective_midpoint_seconds(self) -> float:
        """Midpoint of the current effective navigable range (adapts if durations or Δ change)."""
        min_s, max_s = self.timeline_controller.get_effective_range()
        return (min_s + max_s) / 2.0

    def _effective_max_seconds(self) -> float:
        _, max_s = self.timeline_controller.get_effective_range()
        return max_s

    def test_pause_step_forward_at_midpoint_then_play_advances_monotonically(self) -> None:
        """Pause at timeline midpoint -> step -> play tick advances **T** without clamping at the end."""
        controller = self._controller()
        controller.play()
        self.timeline_controller.set_position(self._effective_midpoint_seconds())
        controller.pause()

        ticks_after_pause = self.timeline_controller.get_master_position_ticks()
        controller.frame_step_forward()
        stepped_ticks = self.timeline_controller.get_master_position_ticks()
        self.assertGreater(stepped_ticks, ticks_after_pause)
        self.assertLess(stepped_ticks, seconds_to_master_ticks(self._effective_max_seconds()))

        controller.play()
        controller.tick(0.1)
        ticks_after_resume_tick = self.timeline_controller.get_master_position_ticks()

        self.assertGreater(ticks_after_resume_tick, stepped_ticks)
        self.assertEqual(ticks_after_resume_tick, stepped_ticks + seconds_to_master_ticks(0.1))

    def test_frame_step_forward_at_timeline_end_does_not_advance(self) -> None:
        """At the effective range maximum, frame-step forward is a no-op (paused or playing)."""
        controller = self._controller()
        controller.play()
        self.timeline_controller.set_position(self._effective_max_seconds())
        controller.pause()

        ticks_at_end = self.timeline_controller.get_master_position_ticks()
        controller.frame_step_forward()
        self.assertEqual(self.timeline_controller.get_master_position_ticks(), ticks_at_end)
        self.assertEqual(self.timeline_controller.current_position, self._effective_max_seconds())

    def test_tick_stops_at_end_of_video(self) -> None:
        """Forward play halts at the timeline end as PAUSED (Spec §5; STOPPED reserved for user Stop)."""
        controller = self._controller()
        controller.play()
        max_duration = min(self.metadata_30fps.duration, self.metadata_24fps.duration)
        self.timeline_controller.set_position(max_duration - 0.1)
        controller.tick(1.0)
        self.assertEqual(controller.state, PlaybackState.PAUSED)
        self.assertEqual(self.timeline_controller.current_position, max_duration)

    def test_tick_does_nothing_when_not_playing(self) -> None:
        """Test tick does nothing when not playing."""
        controller = self._controller()
        initial_position = self.timeline_controller.current_position
        controller.tick(0.1)
        self.assertEqual(self.timeline_controller.current_position, initial_position)

    def test_tick_reverse_decreases_timeline_preserving_sync_offset(self) -> None:
        """Reverse tick decreases **T**; resolved instants stay **Δ** apart (unlike fps)."""
        self.timeline_controller.set_sync_offset(5)
        self.timeline_controller.set_position(5.0)
        offset_ticks = self.timeline_controller.get_sync_offset_ticks()
        controller = self._controller()
        controller.play_reverse()
        before_ticks = self.timeline_controller.get_master_position_ticks()
        controller.tick(0.1)
        self.assertLess(self.timeline_controller.get_master_position_ticks(), before_ticks)
        self.assertEqual(self.timeline_controller.get_sync_offset_ticks(), offset_ticks)
        time_delta = (
            self.timeline_controller.get_resolved_time_video2() - self.timeline_controller.get_resolved_time_video1()
        )
        self.assertAlmostEqual(time_delta, master_ticks_to_seconds(offset_ticks), places=9)
        self.assertEqual(
            self.timeline_controller.get_resolved_pts_ticks_video1(),
            presentation_pts_ticks_from_seconds(
                self.timeline_controller.get_resolved_time_video1(),
                self.metadata_30fps,
            ),
        )
        self.assertEqual(
            self.timeline_controller.get_resolved_pts_ticks_video2(),
            presentation_pts_ticks_from_seconds(
                self.timeline_controller.get_resolved_time_video2(),
                self.metadata_24fps,
            ),
        )

    def test_tick_reverse_stops_at_timeline_start(self) -> None:
        """Reverse playback clamps at the minimum timeline position and halts as PAUSED."""
        controller = self._controller()
        controller.play_reverse()
        self.timeline_controller.set_position(0.05)
        controller.tick(1.0)
        self.assertEqual(controller.state, PlaybackState.PAUSED)
        min_p, _ = self.timeline_controller.get_effective_range()
        self.assertEqual(self.timeline_controller.current_position, min_p)

    def test_switch_reverse_to_forward_while_playing_no_timeline_jump(self) -> None:
        """Toggle direction during PLAYING keeps the current timeline instant."""
        controller = self._controller()
        controller.play_reverse()
        self.timeline_controller.set_position(3.0)
        anchor = self.timeline_controller.current_position
        controller.play_forward()
        self.assertEqual(controller.state, PlaybackState.PLAYING)
        self.assertEqual(controller.playback_direction, PlaybackDirection.FORWARD)
        self.assertEqual(self.timeline_controller.current_position, anchor)

    def test_playback_speed_applies_to_reverse_tick(self) -> None:
        """Reverse tick magnitude scales with playback_speed like forward."""
        controller = self._controller()
        controller.set_playback_speed(2.0)
        controller.play_reverse()
        self.timeline_controller.set_position(5.0)
        controller.tick(0.1)
        self.assertAlmostEqual(self.timeline_controller.current_position, 5.0 - 0.2, places=5)

    def test_pause_then_play_resumes_reverse_direction(self) -> None:
        """Space-style resume keeps playback_direction after reverse play."""
        controller = self._controller()
        controller.play_reverse()
        controller.pause()
        controller.play()
        self.assertEqual(controller.playback_direction, PlaybackDirection.REVERSE)
        self.assertEqual(controller.state, PlaybackState.PLAYING)

    def test_stop_resets_playback_direction_to_forward(self) -> None:
        controller = self._controller()
        controller.play_reverse()
        controller.stop()
        self.assertEqual(controller.playback_direction, PlaybackDirection.FORWARD)

    def test_play_forward_with_limit_pauses_after_timeline_elapsed(self) -> None:
        """Timed forward play pauses once tick deltas × playback_speed reach the limit."""
        controller = self._controller()
        self.timeline_controller.set_position(1.0)
        controller.play_forward(limit_seconds=0.2)
        self.assertEqual(controller.state, PlaybackState.PLAYING)
        controller.tick(0.1)
        self.assertEqual(controller.state, PlaybackState.PLAYING)
        controller.tick(0.1)
        self.assertEqual(controller.state, PlaybackState.PAUSED)
        self.assertIsNone(controller._play_limit_timeline_seconds)

    def test_play_reverse_with_limit_pauses_after_timeline_elapsed(self) -> None:
        controller = self._controller()
        self.timeline_controller.set_position(5.0)
        controller.play_reverse(limit_seconds=0.15)
        controller.tick(0.1)
        self.assertEqual(controller.state, PlaybackState.PLAYING)
        controller.tick(0.05)
        self.assertEqual(controller.state, PlaybackState.PAUSED)

    def test_play_signed_negative_limit_uses_reverse_then_pauses(self) -> None:
        controller = self._controller()
        self.timeline_controller.set_position(3.0)
        controller.play(limit_seconds=-0.1)
        self.assertEqual(controller.playback_direction, PlaybackDirection.REVERSE)
        controller.tick(0.1)
        self.assertEqual(controller.state, PlaybackState.PAUSED)

    def test_play_without_limit_does_not_auto_pause_before_timeline_end(self) -> None:
        controller = self._controller()
        self.timeline_controller.set_position(1.0)
        controller.play()
        controller.tick(0.5)
        self.assertEqual(controller.state, PlaybackState.PLAYING)
        self.assertIsNone(controller._play_limit_timeline_seconds)

    def test_timed_play_respects_playback_speed(self) -> None:
        """Limit counts timeline seconds (delta × speed), not raw wall delta alone."""
        controller = self._controller()
        controller.set_playback_speed(2.0)
        self.timeline_controller.set_position(2.0)
        controller.play_forward(limit_seconds=0.2)
        controller.tick(0.05)
        self.assertEqual(controller.state, PlaybackState.PLAYING)
        controller.tick(0.05)
        self.assertEqual(controller.state, PlaybackState.PAUSED)

    def test_manual_pause_clears_timed_play_limit(self) -> None:
        controller = self._controller()
        controller.play_forward(limit_seconds=10.0)
        controller.pause()
        self.assertIsNone(controller._play_limit_timeline_seconds)
        controller.play()
        controller.tick(0.2)
        self.assertEqual(controller.state, PlaybackState.PLAYING)

    def test_play_forward_limit_validation(self) -> None:
        controller = self._controller()
        with self.assertRaises(ValueError):
            controller.play_forward(limit_seconds=0.0)
        with self.assertRaises(ValueError):
            controller.play_forward(limit_seconds=-1.0)
        with self.assertRaises(ValueError):
            controller.play(limit_seconds=0.0)

    def test_shutdown_quiesces_without_resetting_timeline_or_requesting_frames(self) -> None:
        controller = self._controller()
        self.timeline_controller.set_position(2.0)
        controller.play_reverse()
        self.frame_cache_video1.request_committed.reset_mock()
        self.frame_cache_video2.request_committed.reset_mock()

        controller.shutdown()

        self.assertEqual(controller.state, PlaybackState.STOPPED)
        self.assertEqual(controller.playback_direction, PlaybackDirection.FORWARD)
        self.assertEqual(self.timeline_controller.current_position, 2.0)
        self.frame_cache_video1.request_committed.assert_not_called()
        self.frame_cache_video2.request_committed.assert_not_called()


class TestPlaybackControllerGoalDelivery(unittest.TestCase):
    """Goal-state L2 delivery: paired seek paint, lattice step, modes, placeholders, prefetch."""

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
        self.timeline_controller = TimelineController(self.metadata_30fps, self.metadata_24fps)
        self.decoder_video1 = MagicMock(spec=VideoDecoder)
        self.decoder_video1.metadata = self.metadata_30fps
        self.decoder_video2 = MagicMock(spec=VideoDecoder)
        self.decoder_video2.metadata = self.metadata_24fps
        self.frame_cache_video1 = MagicMock(spec=FrameCache)
        self.frame_cache_video2 = MagicMock(spec=FrameCache)
        wire_frame_cache_playback_fetch(self.frame_cache_video1, self.frame_cache_video2)
        self.error_handler = MagicMock(spec=ErrorHandler)
        self.callbacks: list[tuple[FrameResult, FrameResult]] = []

    def _controller(self, *, with_callback: bool = True, video2: bool = True) -> PlaybackController:
        return PlaybackController(
            self.timeline_controller,
            self.decoder_video1,
            self.decoder_video2 if video2 else None,
            self.frame_cache_video1,
            self.frame_cache_video2,
            self.error_handler,
            frame_callback=(lambda r1, r2, *_: self.callbacks.append((r1, r2))) if with_callback else None,
        )

    @staticmethod
    def _result(key: int, *, next_pts: Optional[int] = None, prev_pts: Optional[int] = None) -> FrameResult:
        return FrameResult(
            frame=np.zeros((4, 4, 3), dtype=np.uint8),
            status=FrameRequestStatus.SUCCESS,
            presentation_key=key,
            next_presentation_pts=next_pts,
            prev_presentation_pts=prev_pts,
        )

    def test_attach_decoder_called_once_per_cache(self) -> None:
        self._controller()
        self.frame_cache_video1.attach_decoder.assert_called_once_with(self.decoder_video1)
        self.frame_cache_video2.attach_decoder.assert_called_once_with(self.decoder_video2)

    def test_deliver_at_targets_committed_paints_both_panes_once(self) -> None:
        controller = self._controller()
        controller.deliver_at_targets(DeliveryMode.COMMITTED, 1000, 2000)
        self.frame_cache_video1.request_committed.assert_called_once_with(1000, lattice_target=False)
        self.frame_cache_video2.request_committed.assert_called_once_with(2000, lattice_target=False)
        self.frame_cache_video1.request_preview.assert_not_called()
        self.assertEqual(len(self.callbacks), 1)

    def test_deliver_at_targets_preview_uses_request_preview(self) -> None:
        controller = self._controller()
        controller.deliver_at_targets(DeliveryMode.PREVIEW, 1000, 2000)
        self.frame_cache_video1.request_preview.assert_called_once_with(1000)
        self.frame_cache_video2.request_preview.assert_called_once_with(2000)
        self.frame_cache_video1.request_committed.assert_not_called()

    def test_deliver_at_targets_preview_cancels_prefetch_without_background_prefill(self) -> None:
        """Scrub drag (PREVIEW): cancel in-flight prefetch; no background prefill submission."""
        controller = self._controller()
        self.frame_cache_video1.cancel_prefetch.reset_mock()
        self.frame_cache_video2.cancel_prefetch.reset_mock()
        self.frame_cache_video1.start_background_prefetch.reset_mock()
        controller.deliver_at_targets(DeliveryMode.PREVIEW, 1000, 2000)
        self.frame_cache_video1.cancel_prefetch.assert_called_once()
        self.frame_cache_video2.cancel_prefetch.assert_called_once()
        self.frame_cache_video1.start_background_prefetch.assert_not_called()
        self.frame_cache_video2.start_background_prefetch.assert_not_called()

    def test_deliver_at_targets_single_video_emits_placeholder(self) -> None:
        controller = self._controller(video2=False)
        controller.deliver_at_targets(DeliveryMode.COMMITTED, 1000, 2000)
        self.frame_cache_video1.request_committed.assert_called_once_with(1000, lattice_target=False)
        self.assertEqual(len(self.callbacks), 1)
        _, placeholder_v2 = self.callbacks[0]
        self.assertIsNone(placeholder_v2.frame)

    def test_deliver_at_targets_clamps_negative_target(self) -> None:
        controller = self._controller()
        controller.deliver_at_targets(DeliveryMode.COMMITTED, -50, -10)
        self.frame_cache_video1.request_committed.assert_called_once_with(0, lattice_target=False)
        self.frame_cache_video2.request_committed.assert_called_once_with(0, lattice_target=False)

    def test_cache_presentation_key_error_routes_to_error_handler(self) -> None:
        controller = self._controller()
        cache_error = InvalidPresentationKeyError("target_pts_ticks must be >= 0, got -1")
        self.frame_cache_video1.request_committed.side_effect = cache_error
        self.error_handler.handle_error = MagicMock()
        controller.deliver_at_targets(DeliveryMode.COMMITTED, 1000, 2000)
        self.error_handler.handle_error.assert_called_once()
        self.assertIn("video 1", str(self.error_handler.handle_error.call_args[0][0]))

    def test_prefetch_not_submitted_when_stopped(self) -> None:
        controller = self._controller()
        controller.deliver_current(DeliveryMode.COMMITTED)
        self.frame_cache_video1.start_background_prefetch.assert_not_called()

    def test_prefetch_forward_strategy_while_playing_forward(self) -> None:
        controller = self._controller()
        self.frame_cache_video1.start_background_prefetch.reset_mock()
        controller.play_forward()
        strategy = self.frame_cache_video1.start_background_prefetch.call_args[0][0]
        self.assertEqual(strategy._mode, PrefillMode.FORWARD)

    def test_prefetch_bidirectional_strategy_while_paused(self) -> None:
        controller = self._controller()
        controller.play()
        controller.pause()
        self.frame_cache_video1.start_background_prefetch.reset_mock()
        controller.deliver_current(DeliveryMode.COMMITTED)
        strategy = self.frame_cache_video1.start_background_prefetch.call_args[0][0]
        self.assertEqual(strategy._mode, PrefillMode.BIDIRECTIONAL)

    def test_scrub_while_playing_prefill_mode_sequence(self) -> None:
        """PLAYING → scrub drag (preview, no prefill) → release (bidirectional) → resume (forward)."""
        controller = self._controller()
        controller.play_forward()
        self.frame_cache_video1.start_background_prefetch.reset_mock()
        controller.pause()
        target_v1, target_v2 = self.timeline_controller.get_target_pts_ticks()
        self.frame_cache_video1.request_committed.reset_mock()
        self.frame_cache_video1.request_preview.reset_mock()
        controller.deliver_at_targets(DeliveryMode.PREVIEW, target_v1, target_v2)
        self.frame_cache_video1.start_background_prefetch.assert_not_called()
        self.frame_cache_video1.request_preview.assert_called()
        self.frame_cache_video1.request_committed.assert_not_called()
        self.frame_cache_video1.start_background_prefetch.reset_mock()
        controller.deliver_current(DeliveryMode.COMMITTED)
        bidirectional = self.frame_cache_video1.start_background_prefetch.call_args[0][0]
        self.assertEqual(bidirectional._mode, PrefillMode.BIDIRECTIONAL)
        self.frame_cache_video1.start_background_prefetch.reset_mock()
        controller.play_forward()
        forward = self.frame_cache_video1.start_background_prefetch.call_args[0][0]
        self.assertEqual(forward._mode, PrefillMode.FORWARD)

    def test_lattice_step_forward_targets_next_presentation_pts(self) -> None:
        controller = self._controller()
        self.timeline_controller.set_position(1.0)
        cur = self.timeline_controller.get_resolved_pts_ticks_video1()
        step = nominal_frame_period_pts_ticks(self.metadata_30fps)
        next_pts = cur + step
        controller._last_result_video1 = self._result(cur, next_pts=next_pts)
        self.frame_cache_video1.request_committed = MagicMock(side_effect=lambda t, **_: self._result(t))
        self.frame_cache_video2.request_committed = MagicMock(side_effect=lambda t, **_: self._result(t))
        before_ticks = self.timeline_controller.get_master_position_ticks()
        controller.frame_step_forward()
        self.frame_cache_video1.request_committed.assert_called_once_with(next_pts, lattice_target=True)
        self.assertGreater(self.timeline_controller.get_master_position_ticks(), before_ticks)

    def test_lattice_step_reconciles_master_from_delivered_pts(self) -> None:
        controller = self._controller()
        self.timeline_controller.set_position(1.0)
        cur = self.timeline_controller.get_resolved_pts_ticks_video1()
        delivered = cur + 2 * nominal_frame_period_pts_ticks(self.metadata_30fps)
        controller._last_result_video1 = self._result(cur, next_pts=cur + 1)
        self.frame_cache_video1.request_committed = MagicMock(return_value=self._result(delivered))
        self.frame_cache_video2.request_committed = MagicMock(side_effect=lambda t, **_: self._result(t))
        controller.frame_step_forward()
        self.assertEqual(
            self.timeline_controller.get_master_position_ticks(),
            self.timeline_controller.master_ticks_from_video1_pts(delivered),
        )

    def test_step_issues_exactly_one_request_per_stream_acyclic(self) -> None:
        controller = self._controller()
        self.timeline_controller.set_position(1.0)
        self.frame_cache_video1.request_committed = MagicMock(side_effect=lambda t, **_: self._result(t))
        self.frame_cache_video2.request_committed = MagicMock(side_effect=lambda t, **_: self._result(t))
        controller.frame_step_forward()
        self.assertEqual(self.frame_cache_video1.request_committed.call_count, 1)
        self.assertEqual(self.frame_cache_video2.request_committed.call_count, 1)


class TestPlaybackControllerBP6HappyPath(unittest.TestCase):
    """BP6 L2 happy path: seek-class paired delivery, play tick cadence, stop/load, paused Δ."""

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
        self.timeline_controller = TimelineController(self.metadata_30fps, self.metadata_24fps)
        self.decoder_video1 = MagicMock(spec=VideoDecoder)
        self.decoder_video1.metadata = self.metadata_30fps
        self.decoder_video2 = MagicMock(spec=VideoDecoder)
        self.decoder_video2.metadata = self.metadata_24fps
        self.frame_cache_video1 = MagicMock(spec=FrameCache)
        self.frame_cache_video2 = MagicMock(spec=FrameCache)
        wire_frame_cache_playback_fetch(self.frame_cache_video1, self.frame_cache_video2)
        self.error_handler = MagicMock(spec=ErrorHandler)
        self.callbacks: list[tuple[FrameResult, FrameResult, float, int, float, int]] = []

    def _controller(self, *, video2: bool = True) -> PlaybackController:
        return PlaybackController(
            self.timeline_controller,
            self.decoder_video1,
            self.decoder_video2 if video2 else None,
            self.frame_cache_video1,
            self.frame_cache_video2,
            self.error_handler,
            frame_callback=lambda r1, r2, t1, f1, t2, f2: self.callbacks.append((r1, r2, t1, f1, t2, f2)),
        )

    @staticmethod
    def _result(key: int, *, next_pts: Optional[int] = None, prev_pts: Optional[int] = None) -> FrameResult:
        return FrameResult(
            frame=np.zeros((4, 4, 3), dtype=np.uint8),
            status=FrameRequestStatus.SUCCESS,
            presentation_key=key,
            next_presentation_pts=next_pts,
            prev_presentation_pts=prev_pts,
        )

    def test_deliver_current_uses_timeline_target_pts_ticks(self) -> None:
        controller = self._controller()
        self.timeline_controller.set_position(2.0)
        self.timeline_controller.set_sync_offset(3)
        expected_v1, expected_v2 = self.timeline_controller.get_target_pts_ticks()

        controller.deliver_current(DeliveryMode.COMMITTED)

        self.frame_cache_video1.request_committed.assert_called_once_with(expected_v1, lattice_target=False)
        self.frame_cache_video2.request_committed.assert_called_once_with(expected_v2, lattice_target=False)
        self.assertEqual(len(self.callbacks), 1)

    def test_play_from_stopped_delivers_once_then_tick_skips_redundant_fetch(self) -> None:
        controller = self._controller()
        controller.play()
        self.assertEqual(self.frame_cache_video1.request_committed.call_count, 1)
        self.assertEqual(len(self.callbacks), 1)

        v1_pts = self.timeline_controller.get_resolved_pts_ticks_video1()
        v2_pts = self.timeline_controller.get_resolved_pts_ticks_video2()
        controller._last_result_video1 = self._result(v1_pts, next_pts=v1_pts + 10_000)
        controller._last_result_video2 = self._result(v2_pts, next_pts=v2_pts + 10_000)
        self.frame_cache_video1.request_committed.reset_mock()
        self.frame_cache_video2.request_committed.reset_mock()
        self.callbacks.clear()

        period_s = master_ticks_to_seconds(seconds_to_master_ticks(1.0 / self.metadata_30fps.fps))
        controller.tick(period_s)

        self.frame_cache_video1.request_committed.assert_not_called()
        self.frame_cache_video2.request_committed.assert_not_called()
        self.assertEqual(len(self.callbacks), 0)

    def test_resume_from_paused_does_not_redeliver(self) -> None:
        controller = self._controller()
        controller.play()
        controller.pause()
        self.frame_cache_video1.request_committed.reset_mock()
        self.frame_cache_video2.request_committed.reset_mock()
        self.callbacks.clear()

        controller.play()

        self.frame_cache_video1.request_committed.assert_not_called()
        self.frame_cache_video2.request_committed.assert_not_called()
        self.assertEqual(len(self.callbacks), 0)

    def test_stop_resets_timeline_delivers_at_start_without_cache_invalidate(self) -> None:
        controller = self._controller()
        self.timeline_controller.set_position(3.0)
        self.frame_cache_video1.invalidate = MagicMock()
        self.frame_cache_video2.invalidate = MagicMock()
        self.frame_cache_video1.request_committed.reset_mock()
        self.frame_cache_video2.request_committed.reset_mock()
        self.frame_cache_video1.cancel_prefetch.reset_mock()
        self.frame_cache_video2.cancel_prefetch.reset_mock()

        controller.stop()

        self.assertEqual(self.timeline_controller.current_position, 0.0)
        self.assertEqual(controller.state, PlaybackState.STOPPED)
        self.frame_cache_video1.cancel_prefetch.assert_called_once()
        self.frame_cache_video2.cancel_prefetch.assert_called_once()
        self.frame_cache_video1.invalidate.assert_not_called()
        self.frame_cache_video2.invalidate.assert_not_called()
        start_v1, start_v2 = self.timeline_controller.get_target_pts_ticks()
        self.frame_cache_video1.request_committed.assert_called_once_with(start_v1, lattice_target=False)
        self.frame_cache_video2.request_committed.assert_called_once_with(start_v2, lattice_target=False)

    def test_paused_sync_offset_change_refreshes_via_paired_delivery(self) -> None:
        controller = self._controller()
        self.timeline_controller.set_position(2.0)
        controller.play()
        controller.pause()
        v1_before = self.timeline_controller.get_resolved_pts_ticks_video1()
        self.frame_cache_video1.request_committed.reset_mock()
        self.frame_cache_video2.request_committed.reset_mock()
        self.callbacks.clear()

        self.timeline_controller.increment_sync_offset()
        controller.refresh_on_sync_offset_change()

        self.assertEqual(self.timeline_controller.get_resolved_pts_ticks_video1(), v1_before)
        expected_v1, expected_v2 = self.timeline_controller.get_target_pts_ticks()
        self.frame_cache_video1.request_committed.assert_called_once_with(expected_v1, lattice_target=False)
        self.frame_cache_video2.request_committed.assert_called_once_with(expected_v2, lattice_target=False)
        self.assertNotEqual(expected_v1, expected_v2)
        self.assertEqual(len(self.callbacks), 1)

    def test_sync_offset_change_while_playing_does_not_refresh(self) -> None:
        controller = self._controller()
        controller.play()
        self.frame_cache_video1.request_committed.reset_mock()
        self.frame_cache_video2.request_committed.reset_mock()

        self.timeline_controller.increment_sync_offset()
        controller.refresh_on_sync_offset_change()

        self.frame_cache_video1.request_committed.assert_not_called()
        self.frame_cache_video2.request_committed.assert_not_called()

    def test_tick_skips_fetch_and_callback_when_neither_stream_crosses_lattice(self) -> None:
        controller = self._controller()
        self.timeline_controller.set_position(1.0)
        v1_pts = self.timeline_controller.get_resolved_pts_ticks_video1()
        v2_pts = self.timeline_controller.get_resolved_pts_ticks_video2()
        controller.state = PlaybackState.PLAYING
        controller._last_result_video1 = self._result(v1_pts, next_pts=v1_pts + 10_000)
        controller._last_result_video2 = self._result(v2_pts, next_pts=v2_pts + 10_000)
        self.frame_cache_video1.request_committed.reset_mock()
        self.frame_cache_video2.request_committed.reset_mock()
        self.callbacks.clear()

        period_s = master_ticks_to_seconds(seconds_to_master_ticks(1.0 / self.metadata_30fps.fps))
        controller.tick(period_s)

        self.frame_cache_video1.request_committed.assert_not_called()
        self.frame_cache_video2.request_committed.assert_not_called()
        self.assertEqual(len(self.callbacks), 0)

    def test_tick_fetches_only_streams_that_cross_lattice_unlike_fps(self) -> None:
        """Unlike-fps play: one stream may repeat last package while the other fetches (single paired callback)."""
        controller = self._controller()
        self.timeline_controller.set_position(1.0)
        v1_pts = self.timeline_controller.get_resolved_pts_ticks_video1()
        v2_pts = self.timeline_controller.get_resolved_pts_ticks_video2()
        v1_step = nominal_frame_period_pts_ticks(self.metadata_30fps)
        controller.state = PlaybackState.PLAYING
        controller._last_result_video1 = self._result(v1_pts, next_pts=v1_pts + 10 * v1_step)
        # Same master **T** advance moves both streams by the same PTS delta when time_base matches;
        # set V2's next neighbour just below the post-tick target so only V2 crosses the lattice.
        period_s = master_ticks_to_seconds(seconds_to_master_ticks(1.0 / self.metadata_30fps.fps))
        v2_target_after_tick = presentation_pts_ticks_from_seconds(
            self.timeline_controller.get_resolved_time_video2() + period_s,
            self.metadata_24fps,
        )
        controller._last_result_video2 = self._result(v2_pts, next_pts=v2_target_after_tick - 1)
        self.frame_cache_video1.request_committed.reset_mock()
        self.frame_cache_video2.request_committed.reset_mock()
        self.callbacks.clear()

        controller.tick(period_s)

        self.frame_cache_video1.request_committed.assert_not_called()
        self.frame_cache_video2.request_committed.assert_called_once()
        self.assertEqual(len(self.callbacks), 1)
        callback_v1, callback_v2, *_ = self.callbacks[0]
        self.assertEqual(callback_v1.presentation_key, v1_pts)
        self.assertGreater(callback_v2.presentation_key, v2_pts)

    def test_tick_requests_stream_when_target_passes_last_key_without_next_neighbour(self) -> None:
        controller = self._controller()
        self.timeline_controller.set_position(1.0)
        v1_pts = self.timeline_controller.get_resolved_pts_ticks_video1()
        controller.state = PlaybackState.PLAYING
        controller._last_result_video1 = self._result(v1_pts, next_pts=None)
        controller._last_result_video2 = self._result(
            self.timeline_controller.get_resolved_pts_ticks_video2(), next_pts=None
        )
        self.frame_cache_video1.request_committed.reset_mock()
        self.callbacks.clear()

        period_s = master_ticks_to_seconds(seconds_to_master_ticks(1.0 / self.metadata_30fps.fps))
        controller.tick(period_s)

        self.frame_cache_video1.request_committed.assert_called_once()

    def test_deliver_current_preview_is_seek_class_keyframes_only(self) -> None:
        controller = self._controller()
        self.timeline_controller.set_position(1.5)
        expected_v1, expected_v2 = self.timeline_controller.get_target_pts_ticks()

        controller.deliver_current(DeliveryMode.PREVIEW)

        self.frame_cache_video1.request_preview.assert_called_once_with(expected_v1)
        self.frame_cache_video2.request_preview.assert_called_once_with(expected_v2)
        self.frame_cache_video1.request_committed.assert_not_called()
        self.assertEqual(len(self.callbacks), 1)

    def test_frame_step_submits_prefetch_after_delivery(self) -> None:
        controller = self._controller()
        controller.play()
        controller.pause()
        self.frame_cache_video1.start_background_prefetch.reset_mock()
        self.frame_cache_video2.start_background_prefetch.reset_mock()

        controller.frame_step_forward()

        self.frame_cache_video1.start_background_prefetch.assert_called_once()
        self.frame_cache_video2.start_background_prefetch.assert_called_once()

    def test_paired_callback_includes_per_pane_presentation_keys(self) -> None:
        """Panes can no-op paint when presentation_key matches the on-screen picture."""
        controller = self._controller()
        controller.deliver_current()
        r1, r2, _, pts1, _, pts2 = self.callbacks[0]
        self.assertGreaterEqual(r1.presentation_key, 0)
        self.assertGreaterEqual(r2.presentation_key, 0)
        self.assertEqual(pts1, r1.presentation_key)
        self.assertEqual(pts2, r2.presentation_key)


class _LatticeStepFixture(unittest.TestCase):
    """Shared unlike-fps timeline + mock caches for BP7 lattice-step tests."""

    metadata_30fps: VideoMetadata
    metadata_24fps: VideoMetadata
    timeline_controller: TimelineController
    frame_cache_video1: MagicMock
    frame_cache_video2: MagicMock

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
        self.timeline_controller = TimelineController(self.metadata_30fps, self.metadata_24fps)
        self.decoder_video1 = MagicMock(spec=VideoDecoder)
        self.decoder_video1.metadata = self.metadata_30fps
        self.decoder_video2 = MagicMock(spec=VideoDecoder)
        self.decoder_video2.metadata = self.metadata_24fps
        self.frame_cache_video1 = MagicMock(spec=FrameCache)
        self.frame_cache_video2 = MagicMock(spec=FrameCache)
        wire_frame_cache_playback_fetch(self.frame_cache_video1, self.frame_cache_video2)
        self.error_handler = MagicMock(spec=ErrorHandler)
        self.callbacks: list[tuple[FrameResult, FrameResult]] = []

    def _effective_midpoint_seconds(self) -> float:
        min_s, max_s = self.timeline_controller.get_effective_range()
        return (min_s + max_s) / 2.0

    def _controller(self) -> PlaybackController:
        return PlaybackController(
            self.timeline_controller,
            self.decoder_video1,
            self.decoder_video2,
            self.frame_cache_video1,
            self.frame_cache_video2,
            self.error_handler,
            frame_callback=lambda r1, r2, *_: self.callbacks.append((r1, r2)),
        )

    @staticmethod
    def _result(
        key: int,
        *,
        next_pts: Optional[int] = None,
        prev_pts: Optional[int] = None,
    ) -> FrameResult:
        return FrameResult(
            frame=np.zeros((4, 4, 3), dtype=np.uint8),
            status=FrameRequestStatus.SUCCESS,
            presentation_key=key,
            resolved_presentation_time_seconds=key * 0.001,
            next_presentation_pts=next_pts,
            prev_presentation_pts=prev_pts,
        )

    def _seed_lattice_at_midpoint(self, controller: PlaybackController) -> int:
        """Deliver at midpoint and return V1 PTS for lattice chaining."""
        self.timeline_controller.set_position(self._effective_midpoint_seconds())
        controller.play()
        controller.pause()
        v1_pts = self.timeline_controller.get_resolved_pts_ticks_video1()
        step = nominal_frame_period_pts_ticks(self.metadata_30fps)
        controller._last_result_video1 = self._result(v1_pts, next_pts=v1_pts + step, prev_pts=max(0, v1_pts - step))
        controller._last_result_video2 = self._result(
            self.timeline_controller.get_resolved_pts_ticks_video2(),
            next_pts=None,
            prev_pts=None,
        )
        return v1_pts


class TestPlaybackControllerBP7LatticeStep(_LatticeStepFixture):
    """BP7 happy path: lattice-led frame step (L0+L1+L2 headless)."""

    def test_lattice_forward_step_targets_next_pts_with_lattice_target(self) -> None:
        controller = self._controller()
        v1_pts = self._seed_lattice_at_midpoint(controller)
        next_pts = v1_pts + nominal_frame_period_pts_ticks(self.metadata_30fps)
        self.frame_cache_video1.request_committed.reset_mock()
        self.frame_cache_video2.request_committed.reset_mock()

        controller.frame_step_forward()

        self.frame_cache_video1.request_committed.assert_called_once_with(next_pts, lattice_target=True)
        self.frame_cache_video2.request_committed.assert_called_once()
        self.assertTrue(self.frame_cache_video2.request_committed.call_args.kwargs.get("lattice_target", False))

    def test_lattice_backward_step_targets_prev_pts(self) -> None:
        controller = self._controller()
        v1_pts = self._seed_lattice_at_midpoint(controller)
        prev_pts = max(0, v1_pts - nominal_frame_period_pts_ticks(self.metadata_30fps))
        self.frame_cache_video1.request_committed.reset_mock()

        controller.frame_step_backward()

        self.frame_cache_video1.request_committed.assert_called_once_with(prev_pts, lattice_target=True)

    def test_forward_step_derives_v2_at_timeline_plus_delta(self) -> None:
        controller = self._controller()
        self.timeline_controller.set_sync_offset(5)
        v1_pts = self._seed_lattice_at_midpoint(controller)
        self.frame_cache_video1.request_committed = MagicMock(
            side_effect=lambda t, **_: self._result(t, next_pts=t + 33)
        )
        self.frame_cache_video2.request_committed = MagicMock(side_effect=lambda t, **_: self._result(t))

        controller.frame_step_forward()

        expected_v2 = self.timeline_controller.get_resolved_pts_ticks_video2()
        self.frame_cache_video2.request_committed.assert_called_once_with(expected_v2, lattice_target=True)
        self.assertNotEqual(
            self.frame_cache_video1.request_committed.call_args.args[0],
            expected_v2,
        )

    def test_forward_step_monotonic_presentation_keys_and_master_t(self) -> None:
        """Forward steps must not decrease V1 presentation_key or master **T** (no backward flash)."""
        controller = self._controller()
        v1_pts = self._seed_lattice_at_midpoint(controller)
        step = nominal_frame_period_pts_ticks(self.metadata_30fps)
        self.frame_cache_video1.request_committed = MagicMock(
            side_effect=lambda t, **_: self._result(t, next_pts=t + step)
        )
        self.frame_cache_video2.request_committed = MagicMock(side_effect=lambda t, **_: self._result(t))

        prev_key = v1_pts
        prev_ticks = self.timeline_controller.get_master_position_ticks()
        for i in range(3):
            cur = v1_pts + step * i
            controller._last_result_video1 = self._result(cur, next_pts=cur + step)
            controller.frame_step_forward()
            r1, _ = self.callbacks[-1]
            self.assertGreaterEqual(r1.presentation_key, prev_key)
            self.assertGreaterEqual(self.timeline_controller.get_master_position_ticks(), prev_ticks)
            prev_key = r1.presentation_key
            prev_ticks = self.timeline_controller.get_master_position_ticks()

    def test_fallback_step_without_lattice_neighbours_uses_frame_period(self) -> None:
        controller = self._controller()
        self.timeline_controller.set_position(self._effective_midpoint_seconds())
        controller.play()
        controller.pause()
        controller._last_result_video1 = None
        controller._last_result_video2 = None
        before_ticks = self.timeline_controller.get_master_position_ticks()
        expected_target = self.timeline_controller.step_target_pts_video1(reverse=False)
        self.frame_cache_video1.request_committed.reset_mock()
        self.frame_cache_video2.request_committed.reset_mock()

        controller.frame_step_forward()

        self.frame_cache_video1.request_committed.assert_called_once_with(expected_target, lattice_target=True)
        self.assertGreater(self.timeline_controller.get_master_position_ticks(), before_ticks)
        self.assertEqual(
            self.timeline_controller.get_master_position_ticks(),
            self.timeline_controller.master_ticks_from_video1_pts(expected_target),
        )

    def test_forward_step_ignores_stale_prev_when_stepping_forward(self) -> None:
        controller = self._controller()
        v1_pts = self._seed_lattice_at_midpoint(controller)
        next_pts = v1_pts + nominal_frame_period_pts_ticks(self.metadata_30fps)
        controller._last_result_video1 = self._result(
            v1_pts,
            next_pts=next_pts,
            prev_pts=0,
        )
        self.frame_cache_video1.request_committed.reset_mock()

        controller.frame_step_forward()

        self.frame_cache_video1.request_committed.assert_called_once_with(next_pts, lattice_target=True)

    def test_batch_backward_steps_decrease_master_t_from_midpoint(self) -> None:
        controller = self._controller()
        v1_pts = self._seed_lattice_at_midpoint(controller)
        step = nominal_frame_period_pts_ticks(self.metadata_30fps)
        self.frame_cache_video1.request_committed = MagicMock(
            side_effect=lambda t, **_: self._result(t, prev_pts=max(0, t - step), next_pts=t + step)
        )
        self.frame_cache_video2.request_committed = MagicMock(side_effect=lambda t, **_: self._result(t))
        start_ticks = self.timeline_controller.get_master_position_ticks()

        for i in range(3):
            cur = v1_pts - step * i
            controller._last_result_video1 = self._result(cur, prev_pts=max(0, cur - step), next_pts=cur + step)
            controller.frame_step_backward()

        self.assertLess(self.timeline_controller.get_master_position_ticks(), start_ticks)

    def test_step_reconcile_updates_master_once_from_delivered_v1_pts(self) -> None:
        controller = self._controller()
        self._seed_lattice_at_midpoint(controller)
        delivered = self.timeline_controller.get_resolved_pts_ticks_video1() + 2 * nominal_frame_period_pts_ticks(
            self.metadata_30fps
        )
        self.frame_cache_video1.request_committed = MagicMock(return_value=self._result(delivered))
        self.frame_cache_video2.request_committed = MagicMock(side_effect=lambda t, **_: self._result(t))

        controller.frame_step_forward()

        self.assertEqual(
            self.timeline_controller.get_master_position_ticks(),
            self.timeline_controller.master_ticks_from_video1_pts(delivered),
        )
        self.assertEqual(self.frame_cache_video1.request_committed.call_count, 1)


class TestApplicationBP7Step(_LatticeStepFixture):
    """BP7: Application / REPL step dispatches to PlaybackController lattice path (no wx)."""

    def setUp(self) -> None:
        super().setUp()
        self.application = Application(
            settings_manager=MagicMock(spec=SettingsManager),
            error_handler=self.error_handler,
        )
        self.application.timeline_controller = self.timeline_controller
        self.application.metadata_video1 = self.metadata_30fps
        self.application.metadata_video2 = self.metadata_24fps
        self.application.decoder_video1 = self.decoder_video1
        self.application.decoder_video2 = self.decoder_video2
        self.application.frame_cache_video1 = self.frame_cache_video1
        self.application.frame_cache_video2 = self.frame_cache_video2
        self.application.playback_controller = self._controller()
        self.application.control_panel = MagicMock()
        self.timeline_slider = MagicMock()
        self.application.control_panel.timeline_slider = self.timeline_slider

    def test_execute_script_step_one_issues_lattice_committed_request(self) -> None:
        controller = self.application.playback_controller
        assert controller is not None
        self._seed_lattice_at_midpoint(controller)
        self.frame_cache_video1.request_committed.reset_mock()
        self.frame_cache_video2.request_committed.reset_mock()

        result = self.application.execute_script_command("step 1")

        self.assertTrue(str(result).startswith("OK:"))
        self.assertEqual(self.frame_cache_video1.request_committed.call_count, 1)
        self.assertTrue(self.frame_cache_video1.request_committed.call_args.kwargs.get("lattice_target", False))
        self.timeline_slider.update_position.assert_called()

    def test_execute_script_step_two_issues_two_committed_requests(self) -> None:
        controller = self.application.playback_controller
        assert controller is not None
        v1_pts = self._seed_lattice_at_midpoint(controller)
        step = nominal_frame_period_pts_ticks(self.metadata_30fps)
        self.frame_cache_video1.request_committed = MagicMock(
            side_effect=lambda t, **_: self._result(t, next_pts=t + step, prev_pts=max(0, t - step))
        )
        self.frame_cache_video2.request_committed = MagicMock(side_effect=lambda t, **_: self._result(t))

        result = self.application.execute_script_command("step 2")

        self.assertTrue(str(result).startswith("OK:"))
        self.assertEqual(self.frame_cache_video1.request_committed.call_count, 2)
        self.assertEqual(self.frame_cache_video2.request_committed.call_count, 2)


class TestPlaybackControllerAvi640LatticeStepGoalState(unittest.TestCase):
    """Goal state (L2): lattice-led frame step on real AVI decoder + cache stacks."""

    def setUp(self) -> None:
        from tests.real_media_avi640 import avi640_metadata, require_avi640

        require_avi640(self)
        self.metadata = avi640_metadata()
        self.timeline_controller = TimelineController(self.metadata, self.metadata)
        self.decoder_video1 = VideoDecoder(self.metadata)
        self.decoder_video2 = VideoDecoder(self.metadata)
        self.frame_cache_video1 = FrameCache(max_memory_mb=100)
        self.frame_cache_video2 = FrameCache(max_memory_mb=100)
        self.error_handler = MagicMock(spec=ErrorHandler)
        self.callbacks: list[tuple[FrameResult, FrameResult]] = []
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
        from tests.real_media_avi640 import close_stack

        close_stack(self.decoder_video1, self.frame_cache_video1)
        close_stack(self.decoder_video2, self.frame_cache_video2)

    def test_deliver_at_timeline_zero_then_forward_steps_monotonic_presentation_keys(self) -> None:
        from tests.real_media_avi640 import assert_values_non_decreasing

        self.controller.deliver_current()
        self.assertTrue(self.callbacks)

        keys = [self.callbacks[0][0].presentation_key]
        for _ in range(12):
            self.controller.frame_step_forward()
            self.assertTrue(self.callbacks)
            r1, _ = self.callbacks[-1]
            keys.append(r1.presentation_key)

        assert_values_non_decreasing(self, keys, label="presentation_key (overlay Frame: PTS)")

    def test_forward_step_delivers_requested_lattice_neighbour_pts(self) -> None:
        """Each forward step must paint the exact ``next_presentation_pts`` from the prior package."""
        self.controller.deliver_current()
        r1, _ = self.callbacks[-1]
        expected = r1.next_presentation_pts
        self.assertIsNotNone(expected)

        self.controller.frame_step_forward()
        delivered, _ = self.callbacks[-1]

        self.assertEqual(delivered.presentation_key, expected)

    def test_stream_open_overlay_presentation_key_is_anchor_not_prefetch_watermark(self) -> None:
        """At T=0, Frame: PTS must reflect the delivered picture, not a high prefetch key."""
        self.controller.deliver_current()
        r1, _ = self.callbacks[-1]
        self.assertEqual(r1.status, FrameRequestStatus.SUCCESS)
        self.assertLess(
            r1.presentation_key,
            110,
            msg="stream-open presentation_key should be anchor PTS, not a high prefetch key",
        )


class TestPlaybackControllerBP7bStepLatticeGoalState(unittest.TestCase):
    """BP7b goal state: step lattice on real stacks (skipped until implementation)."""

    def setUp(self) -> None:
        from tests.real_media_avi640 import avi640_metadata, require_avi640

        require_avi640(self)
        self.metadata = avi640_metadata()
        self.timeline_controller = TimelineController(self.metadata, self.metadata)
        self.decoder_video1 = VideoDecoder(self.metadata)
        self.decoder_video2 = VideoDecoder(self.metadata)
        self.frame_cache_video1 = FrameCache(max_memory_mb=100)
        self.frame_cache_video2 = FrameCache(max_memory_mb=100)
        self.error_handler = MagicMock(spec=ErrorHandler)
        self.callbacks: list[tuple[FrameResult, FrameResult]] = []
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
        from tests.real_media_avi640 import close_stack

        close_stack(self.decoder_video1, self.frame_cache_video1)
        close_stack(self.decoder_video2, self.frame_cache_video2)

    @unittest.skip("requires-BP7b")
    def test_first_forward_step_presentation_key_is_one_on_pair_a(self) -> None:
        self.controller.deliver_current()
        self.controller.frame_step_forward()
        r1, _ = self.callbacks[-1]
        self.assertEqual(r1.presentation_key, 1)
