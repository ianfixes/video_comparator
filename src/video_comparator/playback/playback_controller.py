"""Playback and stepping controller (L2).

- **State machine:** ``play`` / ``play_forward`` / ``play_reverse`` / ``pause`` / ``stop`` /
  ``shutdown`` — ``PlaybackState`` and ``PlaybackDirection``.
- **Seek-class delivery:** ``deliver_at_targets`` / ``deliver_current`` issue both streams'
  ``request_committed`` / ``request_preview`` at explicit PTS targets and **paired paint**.
- **Frame step (PTS-first):** ``frame_step_forward`` / ``frame_step_backward`` choose video 1's
  target from the last package's **step lattice** neighbour, propagate **T**, derive video 2 at **T + Δ**,
  cancel prefetch, request both committed pictures, paint per-pane, then reconcile **T** once.
- **Continuous playback:** ``tick(delta_time)`` advances **T** in master ticks; per-stream
  ``request_committed`` when the target PTS crosses the playhead segment; **per-pane paint**.
- **Prefetch:** ``Optional[PrefillStrategy]`` per cache, submitted by ``_submit_prefetch`` per
  playback state after step/seek.
"""

from enum import Enum, auto
from typing import Callable, Optional, Tuple

from video_comparator.cache.frame_cache import (
    CacheCapacityError,
    FrameCache,
    InvalidPresentationKeyError,
    print_framedebug,
)
from video_comparator.cache.frame_result import FrameResult
from video_comparator.cache.prefill_strategy import PowerOfTwoPrefillStrategy, PrefillMode
from video_comparator.common.types import FrameRequestStatus, PlaybackDirection, PlaybackState
from video_comparator.decode.video_decoder import VideoDecoder
from video_comparator.errors.error_handler import ErrorHandler
from video_comparator.sync.presentation_ticks import nominal_frame_period_pts_ticks
from video_comparator.sync.timeline_controller import TimelineController
from video_comparator.sync.timeline_ticks import seconds_to_master_ticks


class DeliveryMode(Enum):
    """Frame-delivery fidelity for :meth:`PlaybackController.deliver_at_targets`.

    ``COMMITTED`` is frame-accurate (fills the KDS to the target); ``PREVIEW`` is keyframes-only
    (slider drag) and never fills a KDS.
    """

    PREVIEW = auto()
    COMMITTED = auto()


class PlaybackError(Exception):
    """Base exception for playback controller errors."""


class PlaybackStateError(PlaybackError):
    """Raised when an invalid playback state transition is attempted."""


class SynchronizationError(PlaybackError):
    """Raised when video synchronization fails."""


class PlaybackController:
    """Controls video playback and frame stepping."""

    def __init__(
        self,
        timeline_controller: TimelineController,
        decoder_video1: Optional[VideoDecoder],
        decoder_video2: Optional[VideoDecoder],
        frame_cache_video1: FrameCache,
        frame_cache_video2: FrameCache,
        error_handler: ErrorHandler,
        frame_callback: Optional[Callable[[FrameResult, FrameResult, float, int, float, int], None]] = None,
    ) -> None:
        """Initialize playback controller with timeline, decoders, and caches.

        At least one of decoder_video1 or decoder_video2 must be non-None for single- or dual-video playback.

        Args:
            timeline_controller: Timeline controller for position and sync management
            decoder_video1: Decoder for the first video (None if only video 2 loaded)
            decoder_video2: Decoder for the second video (None if only video 1 loaded)
            frame_cache_video1: Frame cache for the first video
            frame_cache_video2: Frame cache for the second video
            error_handler: Error handler for displaying errors
            frame_callback: Optional callback(result_v1, result_v2, time_v1, frame_v1, time_v2, frame_v2) when frames are ready
        """
        self.timeline_controller: TimelineController = timeline_controller
        self.decoder_video1: Optional[VideoDecoder] = decoder_video1
        self.decoder_video2: Optional[VideoDecoder] = decoder_video2
        self.frame_cache_video1: FrameCache = frame_cache_video1
        self.frame_cache_video2: FrameCache = frame_cache_video2
        self.error_handler: ErrorHandler = error_handler
        self.frame_callback: Optional[
            Callable[[FrameResult, FrameResult, float, int, float, int], None]
        ] = frame_callback
        # Bind each cache to its decoder once so committed/preview/prefetch requests can decode (L3).
        if decoder_video1 is not None:
            frame_cache_video1.attach_decoder(decoder_video1)
        if decoder_video2 is not None:
            frame_cache_video2.attach_decoder(decoder_video2)
        self.state: PlaybackState = PlaybackState.STOPPED
        self.playback_direction: PlaybackDirection = PlaybackDirection.FORWARD
        self.playback_speed: float = 1.0
        self._last_position_ticks: int = -1

        self._play_limit_timeline_seconds: Optional[float] = None
        self._play_limit_elapsed_timeline_seconds: float = 0.0
        self._play_limit_start_ticks: int = 0
        # Last package per stream feeds step-lattice-led frame step (next/prev_presentation_pts).
        self._last_result_video1: Optional[FrameResult] = None
        self._last_result_video2: Optional[FrameResult] = None

    def play(self, limit_seconds: Optional[float] = None) -> None:
        """Start or resume playback.

        From STOPPED, direction is forward unless ``limit_seconds`` is negative (reverse timed play).
        From PAUSED, the previous playback direction is kept.

        Args:
            limit_seconds: If set, pause automatically after this much **timeline** time elapses
                (sum of ``tick`` deltas × ``playback_speed``). Negative values select reverse
                play and use ``abs(limit_seconds)`` as the duration. ``None`` means no limit.
        """
        if limit_seconds is not None:
            if limit_seconds == 0:
                raise ValueError("limit_seconds must be non-zero when set")
            if limit_seconds < 0:
                self.playback_direction = PlaybackDirection.REVERSE
                limit_seconds = abs(limit_seconds)
            elif self.state == PlaybackState.STOPPED:
                self.playback_direction = PlaybackDirection.FORWARD
        elif self.state == PlaybackState.STOPPED:
            self.playback_direction = PlaybackDirection.FORWARD
        self._arm_play_limit(limit_seconds)
        self._transition_to_playing()

    def play_forward(self, limit_seconds: Optional[float] = None) -> None:
        """Play forward; if already playing in reverse, switches direction without moving the timeline.

        Args:
            limit_seconds: If set, pause after this much timeline time (must be > 0).
        """
        if limit_seconds is not None:
            if limit_seconds <= 0:
                raise ValueError("limit_seconds must be positive for play_forward")
            self._arm_play_limit(limit_seconds)
        else:
            self._clear_play_limit()
        self.playback_direction = PlaybackDirection.FORWARD
        self._transition_to_playing()

    def play_reverse(self, limit_seconds: Optional[float] = None) -> None:
        """Play in reverse; if already playing forward, switches direction without moving the timeline.

        Args:
            limit_seconds: If set, pause after this much timeline time (must be > 0).
        """
        if limit_seconds is not None:
            if limit_seconds <= 0:
                raise ValueError("limit_seconds must be positive for play_reverse")
            self._arm_play_limit(limit_seconds)
        else:
            self._clear_play_limit()
        self.playback_direction = PlaybackDirection.REVERSE
        self._transition_to_playing()

    def _transition_to_playing(self) -> None:
        """Enter PLAYING from STOPPED or PAUSED, or keep PLAYING (e.g. after direction change)."""
        if self.state == PlaybackState.STOPPED:
            self.state = PlaybackState.PLAYING
            self._last_position_ticks = -1
            self.deliver_current()
        elif self.state == PlaybackState.PAUSED:
            self.state = PlaybackState.PLAYING
            self._submit_prefetch()
        elif self.state == PlaybackState.PLAYING:
            pass
        else:
            raise PlaybackStateError(f"Invalid state transition from {self.state} to PLAYING")

    def pause(self) -> None:
        """Pause playback."""
        self._clear_play_limit()
        if self.state == PlaybackState.PLAYING:
            self.state = PlaybackState.PAUSED
        elif self.state == PlaybackState.PAUSED:
            pass
        else:
            raise PlaybackStateError(f"Invalid state transition from {self.state} to PAUSED")

    def stop(self) -> None:
        """Stop playback and reset master timeline to start (T = 0). Idempotent."""
        self._clear_play_limit()
        self.state = PlaybackState.STOPPED
        self.playback_direction = PlaybackDirection.FORWARD
        self.timeline_controller.set_position(0.0)
        self.frame_cache_video1.cancel_prefetch()
        self.frame_cache_video2.cancel_prefetch()
        self.deliver_current()

    def shutdown(self) -> None:
        """Quiesce playback state for application teardown without requesting frames."""
        self._clear_play_limit()
        self.state = PlaybackState.STOPPED
        self.playback_direction = PlaybackDirection.FORWARD
        self._last_position_ticks = -1

    def _arm_play_limit(self, limit_seconds: Optional[float]) -> None:
        """Start (or restart) timed-play countdown in timeline seconds."""
        if limit_seconds is None:
            self._clear_play_limit()
            return
        if limit_seconds <= 0:
            raise ValueError(f"limit_seconds must be > 0, got {limit_seconds}")
        self._play_limit_timeline_seconds = limit_seconds
        self._play_limit_elapsed_timeline_seconds = 0.0
        self._play_limit_start_ticks = self.timeline_controller.get_master_position_ticks()

    def _clear_play_limit(self) -> None:
        self._play_limit_timeline_seconds = None
        self._play_limit_elapsed_timeline_seconds = 0.0
        self._play_limit_start_ticks = 0

    def _maybe_pause_on_play_limit(self, delta_time: float) -> None:
        """Pause when timed play has consumed its timeline-duration budget."""
        if self._play_limit_timeline_seconds is None:
            return
        self._play_limit_elapsed_timeline_seconds += delta_time * self.playback_speed
        if self._play_limit_elapsed_timeline_seconds >= self._play_limit_timeline_seconds:
            self._clear_play_limit()
            if self.state == PlaybackState.PLAYING:
                self.pause()

    def _get_max_duration(self) -> float:
        """Return effective max timeline duration (handles one or two videos)."""
        _, max_position = self.timeline_controller.get_effective_range()
        return max_position

    def frame_step_forward(self) -> None:
        """Step forward one presentation picture per stream (master **T** advances one frame period)."""
        self._frame_step(reverse=False)

    def frame_step_backward(self) -> None:
        """Step backward one presentation picture per stream."""
        self._frame_step(reverse=True)

    def _frame_step(self, *, reverse: bool) -> None:
        """Lattice-led ±1 presentation step (per-pane paint, single **T** reconcile, acyclic).

        Chooses video 1's target from the last delivered package's lattice neighbour, propagates
        master **T**, derives video 2 at **T + Δ**, cancels prefetch, requests both committed
        pictures, paints, then reconciles **T** once from video 1's delivered PTS — never
        re-fetching afterward (acyclic rule).
        """
        before = self.timeline_controller.get_master_position_ticks()
        min_ticks, max_ticks = self.timeline_controller.get_effective_range_ticks()
        if (reverse and before <= min_ticks) or (not reverse and before >= max_ticks):
            return
        last_v1 = self._last_result_video1
        target_v1 = self.timeline_controller.step_target_pts_video1(
            reverse=reverse,
            next_pts=last_v1.next_presentation_pts if last_v1 is not None else None,
            prev_pts=last_v1.prev_presentation_pts if last_v1 is not None else None,
        )
        self.timeline_controller.propagate_master_from_video1_pts(target_v1)
        _, target_v2 = self.timeline_controller.get_target_pts_ticks()
        print_framedebug(
            "Step %s requested: ticks %d -> %d"
            % ("backward" if reverse else "forward", before, self.timeline_controller.get_master_position_ticks())
        )
        self.frame_cache_video1.cancel_prefetch()
        self.frame_cache_video2.cancel_prefetch()
        result_v1 = self._request_stream(1, target_v1, DeliveryMode.COMMITTED, lattice_target=True)
        result_v2 = self._request_stream(2, target_v2, DeliveryMode.COMMITTED, lattice_target=True)
        self._invoke_frame_callback(result_v1, result_v2)
        if result_v1.presentation_key >= 0:
            self.timeline_controller.reconcile_master_from_video1_pts(result_v1.presentation_key)
        self._last_position_ticks = self.timeline_controller.get_master_position_ticks()
        self._submit_prefetch()

    def deliver_at_targets(self, mode: DeliveryMode, target_pts_v1: int, target_pts_v2: int) -> None:
        """Seek-class paired delivery: request both streams at explicit PTS targets and paint together.

        COMMITTED is frame-accurate; PREVIEW is keyframes-only (slider drag). A missing-stream pane
        receives an empty placeholder so the paired paint still fires for the present stream.
        """
        if mode is DeliveryMode.PREVIEW:
            self.frame_cache_video1.cancel_prefetch()
            self.frame_cache_video2.cancel_prefetch()
        result_v1 = self._request_stream(1, target_pts_v1, mode)
        result_v2 = self._request_stream(2, target_pts_v2, mode)
        self._invoke_frame_callback(result_v1, result_v2)
        if mode is not DeliveryMode.PREVIEW:
            self._submit_prefetch()

    def deliver_current(self, mode: DeliveryMode = DeliveryMode.COMMITTED) -> None:
        """Paired delivery at the current (**T**, **Δ**) PTS targets (seek / ±10s / load / stop / paused-Δ)."""
        target_v1, target_v2 = self.timeline_controller.get_target_pts_ticks()
        self._last_position_ticks = self.timeline_controller.get_master_position_ticks()
        self.deliver_at_targets(mode, target_v1, target_v2)

    def refresh_on_sync_offset_change(self) -> None:
        """Committed paired delivery after paused **Δ** change (video 2 at **T + Δ**; video 1 at **T**).

        No-op while **PLAYING** — sync offset applies on the next play tick only (Spec §5).
        """
        if self.state == PlaybackState.PLAYING:
            return
        self.deliver_current(DeliveryMode.COMMITTED)

    def _request_stream(
        self,
        video_id: int,
        target_pts_ticks: int,
        mode: DeliveryMode,
        *,
        lattice_target: bool = False,
    ) -> FrameResult:
        """Request one stream's picture at ``target_pts_ticks`` (COMMITTED frame-accurate / PREVIEW keyframe).

        Returns an empty SUCCESS placeholder when that stream has no decoder (single-video panes).
        """
        if video_id == 1:
            cache, decoder = self.frame_cache_video1, self.decoder_video1
        else:
            cache, decoder = self.frame_cache_video2, self.decoder_video2
        if decoder is None:
            return FrameResult(frame=None, status=FrameRequestStatus.SUCCESS)
        target = max(0, target_pts_ticks)
        try:
            if mode is DeliveryMode.PREVIEW:
                return cache.request_preview(target)
            return cache.request_committed(target, lattice_target=lattice_target)
        except (InvalidPresentationKeyError, CacheCapacityError) as error:
            return FrameResult(
                frame=None,
                status=FrameRequestStatus.OUT_OF_RANGE,
                error=error,
                presentation_key=target,
            )

    def _prefetch_mode_for_state(self) -> Optional[PrefillMode]:
        """Background prefill direction per playback state (None for STOPPED / no prefetch)."""
        if self.state == PlaybackState.STOPPED:
            return None
        if self.state == PlaybackState.PAUSED:
            return PrefillMode.BIDIRECTIONAL
        return PrefillMode.FORWARD if self.playback_direction == PlaybackDirection.FORWARD else PrefillMode.REVERSE

    def _submit_prefetch(self) -> None:
        """(Re)submit background goal-state prefetch for both streams per playback state.

        Non-blocking: each cache skips while a prior burst is in flight and re-anchors from the
        current playhead on the next submission. UI committed requests preempt via ``cancel_prefetch``.
        """
        mode = self._prefetch_mode_for_state()
        if mode is None:
            return
        target_v1, target_v2 = self.timeline_controller.get_target_pts_ticks()
        last_v1, last_v2 = self._last_result_video1, self._last_result_video2
        self._start_stream_prefetch(self.frame_cache_video1, self.decoder_video1, target_v1, mode, last_v1)
        self._start_stream_prefetch(self.frame_cache_video2, self.decoder_video2, target_v2, mode, last_v2)

    def _start_stream_prefetch(
        self,
        cache: FrameCache,
        decoder: Optional[VideoDecoder],
        anchor_pts: int,
        mode: PrefillMode,
        last_result: Optional[FrameResult],
    ) -> None:
        if decoder is None:
            return
        strategy = PowerOfTwoPrefillStrategy(
            max(0, anchor_pts),
            nominal_frame_period_pts_ticks(decoder.metadata),
            mode,
            next_pts=last_result.next_presentation_pts if last_result is not None else None,
            prev_pts=last_result.prev_presentation_pts if last_result is not None else None,
        )
        cache.start_background_prefetch(strategy, decoder)

    def _stream_needs_tick_delivery(
        self,
        last: Optional[FrameResult],
        target_pts: int,
        *,
        forward: bool,
    ) -> bool:
        """True when ``target_pts`` crosses the last package's lattice neighbour in play direction."""
        if last is None or last.presentation_key < 0:
            return True
        if forward:
            next_pts = last.next_presentation_pts
            if next_pts is None:
                return target_pts > last.presentation_key
            return target_pts >= next_pts
        prev_pts = last.prev_presentation_pts
        if prev_pts is None:
            return target_pts < last.presentation_key
        return target_pts <= prev_pts

    def _placeholder_result(self) -> FrameResult:
        return FrameResult(frame=None, status=FrameRequestStatus.SUCCESS)

    def tick(self, delta_time: float) -> None:
        """Advance playback by ``delta_time`` seconds in master tick space.

        Called periodically from the UI timer while ``PLAYING``. Converts elapsed time to
        integer master ticks once, clamps to ``get_effective_range_ticks()``, and halts at the
        boundary by entering ``PAUSED`` (not ``STOPPED``). When a stream's target PTS crosses
        its lattice, issues ``request_committed`` for that stream and paints (unchanged streams
        reuse the last package).

        Args:
            delta_time: Time elapsed since last tick in seconds
        """
        if self.state != PlaybackState.PLAYING:
            return

        min_ticks, max_ticks = self.timeline_controller.get_effective_range_ticks()
        current_ticks = self.timeline_controller.get_master_position_ticks()
        step_ticks = seconds_to_master_ticks(delta_time * self.playback_speed)
        forward = self.playback_direction == PlaybackDirection.FORWARD

        if forward:
            new_ticks = current_ticks + step_ticks
            if self._play_limit_timeline_seconds is not None:
                cap_ticks = self._play_limit_start_ticks + seconds_to_master_ticks(self._play_limit_timeline_seconds)
                if new_ticks > cap_ticks:
                    new_ticks = cap_ticks
            if new_ticks >= max_ticks:
                new_ticks = max_ticks
                self.state = PlaybackState.PAUSED
        else:
            new_ticks = current_ticks - step_ticks
            if self._play_limit_timeline_seconds is not None:
                cap_ticks = self._play_limit_start_ticks - seconds_to_master_ticks(self._play_limit_timeline_seconds)
                if new_ticks < cap_ticks:
                    new_ticks = cap_ticks
            if new_ticks <= min_ticks:
                new_ticks = min_ticks
                self.state = PlaybackState.PAUSED

        self.timeline_controller.set_master_position_ticks(new_ticks)
        self._last_position_ticks = new_ticks
        self._maybe_pause_on_play_limit(delta_time)

        target_v1, target_v2 = self.timeline_controller.get_target_pts_ticks()
        needs_v1 = self._stream_needs_tick_delivery(self._last_result_video1, target_v1, forward=forward)
        needs_v2 = self._stream_needs_tick_delivery(self._last_result_video2, target_v2, forward=forward)
        if not needs_v1 and not needs_v2:
            return

        result_v1 = (
            self._request_stream(1, target_v1, DeliveryMode.COMMITTED)
            if needs_v1
            else (self._last_result_video1 or self._placeholder_result())
        )
        result_v2 = (
            self._request_stream(2, target_v2, DeliveryMode.COMMITTED)
            if needs_v2
            else (self._last_result_video2 or self._placeholder_result())
        )
        self._invoke_frame_callback(result_v1, result_v2)
        self._submit_prefetch()

    def _invoke_frame_callback(self, result_v1: FrameResult, result_v2: FrameResult) -> None:
        """Record the last package per stream (lattice step) and paint from package metadata only."""
        if result_v1.presentation_key >= 0:
            self._last_result_video1 = result_v1
        if result_v2.presentation_key >= 0:
            self._last_result_video2 = result_v2
        for video_id, result in ((1, result_v1), (2, result_v2)):
            if result.status != FrameRequestStatus.SUCCESS and result.error is not None:
                self.error_handler.handle_error(self._annotate_error_with_video_context(video_id, result.error))
        if self.frame_callback is None:
            return
        time_v1, frame_v1 = self._overlay_from_package(result_v1)
        time_v2, frame_v2 = self._overlay_from_package(result_v2)
        self.frame_callback(result_v1, result_v2, time_v1, frame_v1, time_v2, frame_v2)

    def _overlay_from_package(self, result: FrameResult) -> Tuple[float, int]:
        """Overlay (time seconds, presentation PTS key) from the delivered package only."""
        time_s = (
            result.resolved_presentation_time_seconds if result.resolved_presentation_time_seconds is not None else 0.0
        )
        return time_s, result.presentation_key

    def _annotate_error_with_video_context(self, video_id: int, error: Exception) -> Exception:
        """Attach decoder identity context (video slot and file) to frame errors."""
        decoder = self.decoder_video1 if video_id == 1 else self.decoder_video2
        file_path = None
        if decoder is not None and decoder.metadata.file_path is not None:
            file_path = decoder.metadata.file_path.name
        decoder_label = f"video {video_id}"
        if file_path is not None:
            decoder_label = f"{decoder_label} ({file_path})"
        annotated_message = f"{decoder_label}: {error}"
        try:
            return error.__class__(annotated_message)
        except Exception:
            return Exception(annotated_message)

    def set_playback_speed(self, speed: float) -> None:
        """Set playback speed multiplier.

        Args:
            speed: Playback speed (1.0 = normal, 2.0 = 2x, 0.5 = 0.5x, etc.)
        """
        if speed <= 0:
            raise ValueError(f"Playback speed must be > 0, got {speed}")
        self.playback_speed = speed
