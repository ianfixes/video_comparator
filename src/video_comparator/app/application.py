"""Main application class.

API tiers (Phase 4R):
- **Continuous playback:** ``_on_playback_timer`` is the only path that advances master **T**
  during ``PLAYING``; it calls ``PlaybackController.tick(delta)`` only (no
  ``TimelineController.set_position`` / ``set_master_position_ticks`` on the timer path).
- **Discrete navigation:** frame-step and ±10 s seek handlers update **T** via
  ``PlaybackController`` frame-step or ``set_master_position_ticks`` (keyboard seek); slider
  changes convert to ticks at the UI boundary then ``PlaybackController.deliver_current`` (committed).
- **Display refresh:** after any position change, timeline slider ``update_position`` reads
  authoritative ticks through ``current_position`` (float shim for wx slider ms).

Responsibilities:
- Bootstrap the application
- Wire dependencies between subsystems
- Manage global event loop
- Handle top-level menu/toolbars
- Manage quitting lifecycle
"""

import time
from pathlib import Path
from typing import TYPE_CHECKING, Callable, Dict, List, Optional, Union
from unittest.mock import MagicMock

import numpy as np
import wx

from video_comparator.app.main_frame import MainFrame
from video_comparator.app.play_perf import PlayPerfRecorder
from video_comparator.cache.frame_cache import FrameCache, print_framedebug
from video_comparator.common.types import LayoutOrientation, PlaybackDirection, PlaybackState, ScalingMode
from video_comparator.config.settings import Settings
from video_comparator.config.settings_manager import SettingsManager
from video_comparator.decode.video_decoder import VideoDecoder
from video_comparator.errors.error_handler import ErrorHandler
from video_comparator.input.shortcut_manager import ShortcutManager
from video_comparator.media.media_loader import MediaLoader
from video_comparator.media.video_metadata import VideoMetadata
from video_comparator.playback.playback_controller import DeliveryMode, PlaybackController
from video_comparator.render.scaling_calculator import ScalingCalculator
from video_comparator.render.video_pane import VideoPane


class ReplPlayPending:
    """Sentinel: timed ``play`` started; ScriptRepl polls and prints the response later."""


REPL_PLAY_PENDING = ReplPlayPending()
ReplCommandResult = Union[str, ReplPlayPending]
from video_comparator.sync.timeline_controller import TimelineController
from video_comparator.sync.timeline_ticks import seconds_to_master_ticks
from video_comparator.ui.controls import ControlPanel
from video_comparator.ui.layout_manager import LayoutManager

if TYPE_CHECKING:
    from video_comparator.cache.frame_result import FrameResult


class Application:
    """Main application entry point and dependency container."""

    def __init__(
        self,
        settings_manager: SettingsManager,
        error_handler: ErrorHandler,
        initial_video_paths: Optional[List[Path]] = None,
        initial_sync_offset_frames: int = 0,
    ) -> None:
        """Initialize application with required dependencies.

        Args:
            settings_manager: Settings manager for loading/saving configuration
            error_handler: Error handler for displaying errors
            initial_video_paths: Optional list of paths (max 2) to load on launch; first=video1, second=video2
            initial_sync_offset_frames: Initial sync offset for video 2 in frames
        """
        self.settings_manager: SettingsManager = settings_manager
        self.error_handler: ErrorHandler = error_handler
        self._initial_video_paths: List[Path] = list(initial_video_paths)[:2] if initial_video_paths else []
        self._initial_sync_offset_frames: int = initial_sync_offset_frames
        self.app: Optional[wx.App] = None
        self.main_frame: Optional[MainFrame] = None

        self.scaling_calculator: ScalingCalculator = ScalingCalculator()
        self.video_pane1: Optional[VideoPane] = None
        self.video_pane2: Optional[VideoPane] = None
        self.layout_manager: Optional[LayoutManager] = None
        self.timeline_controller: Optional[TimelineController] = None
        self.playback_controller: Optional[PlaybackController] = None
        self.control_panel: Optional[ControlPanel] = None
        self.shortcut_manager: Optional[ShortcutManager] = None

        self.decoder_video1: Optional[VideoDecoder] = None
        self.decoder_video2: Optional[VideoDecoder] = None
        self.frame_cache_video1: Optional[FrameCache] = None
        self.frame_cache_video2: Optional[FrameCache] = None

        self.metadata_video1: Optional[VideoMetadata] = None
        self.metadata_video2: Optional[VideoMetadata] = None

        self.media_loader: MediaLoader = MediaLoader(error_handler)
        self._playback_timer: Optional[wx.Timer] = None
        self._last_tick_time: float = 0.0
        self._is_shutting_down: bool = False
        self._script_repl_enabled: bool = False
        self._repl_timed_play_deadline: Optional[float] = None
        self._scrub_resume_direction: Optional[PlaybackDirection] = None
        self._repl_timed_play_limit_seconds: Optional[float] = None
        self._repl_play_perf = PlayPerfRecorder()

    def initialize(self) -> None:
        """Initialize the application and create all subsystems."""
        if self.app is None:
            self.app = wx.App(False)

        settings = self.settings_manager.load()

        self._create_main_frame_early()
        self._create_video_panes()
        self._create_layout_manager(settings)
        self._create_controllers(settings)
        self._create_control_panel()
        self._create_shortcut_manager()
        self._finalize_main_frame()

    def _create_main_frame_early(self) -> None:
        """Create MainFrame early so it can serve as parent for child widgets.

        MainFrame is created with temporary/dummy components initially,
        then properly configured in _finalize_main_frame().
        """
        if self.app is None:
            raise RuntimeError("wx.App must be initialized before creating main frame")

        from video_comparator.common.types import LayoutOrientation, ScalingMode
        from video_comparator.input.shortcut_manager import ShortcutManager
        from video_comparator.ui.controls import ControlPanel
        from video_comparator.ui.layout_manager import LayoutManager

        dummy_layout_manager = LayoutManager(
            MagicMock(), MagicMock(), LayoutOrientation.HORIZONTAL, ScalingMode.INDEPENDENT
        )
        dummy_control_panel = MagicMock(spec=ControlPanel)
        dummy_shortcut_manager = MagicMock(spec=ShortcutManager)

        self.main_frame = MainFrame(
            layout_manager=dummy_layout_manager,
            control_panel=dummy_control_panel,
            shortcut_manager=dummy_shortcut_manager,
            on_close_request=self._on_main_frame_close,
            defer_layout=True,
        )

    def _create_video_panes(self) -> None:
        """Create video pane widgets."""
        if self.app is None:
            raise RuntimeError("wx.App must be initialized before creating video panes")
        if self.main_frame is None:
            raise RuntimeError("MainFrame must be created before creating video panes")

        self.video_pane1 = VideoPane(self.main_frame, self.scaling_calculator)
        self.video_pane2 = VideoPane(self.main_frame, self.scaling_calculator)

    def _create_layout_manager(self, settings: Settings) -> None:
        """Create layout manager with video panes.

        Args:
            settings: Application settings
        """
        if self.video_pane1 is None or self.video_pane2 is None:
            raise RuntimeError("Video panes must be created before layout manager")

        self.layout_manager = LayoutManager(
            self.video_pane1,
            self.video_pane2,
            orientation=settings.layout_orientation,
            scaling_mode=settings.scaling_mode,
        )

    def _create_controllers(self, settings: Settings) -> None:
        """Create timeline and playback controllers.

        Args:
            settings: Application settings
        """
        if self.metadata_video1 is None or self.metadata_video2 is None:
            self.metadata_video1 = self._create_placeholder_metadata()
            self.metadata_video2 = self._create_placeholder_metadata()

        self.timeline_controller = TimelineController(self.metadata_video1, self.metadata_video2)

        if self.decoder_video1 is None or self.decoder_video2 is None:
            self.decoder_video1 = None
            self.decoder_video2 = None

        if self.frame_cache_video1 is None:
            self.frame_cache_video1 = FrameCache(max_memory_mb=100)
        if self.frame_cache_video2 is None:
            self.frame_cache_video2 = FrameCache(max_memory_mb=100)

        if self.decoder_video1 is not None and self.decoder_video2 is not None:
            self.playback_controller = PlaybackController(
                timeline_controller=self.timeline_controller,
                decoder_video1=self.decoder_video1,
                decoder_video2=self.decoder_video2,
                frame_cache_video1=self.frame_cache_video1,
                frame_cache_video2=self.frame_cache_video2,
                error_handler=self.error_handler,
                frame_callback=self._on_frames_ready,
            )

    def _create_control_panel(self) -> None:
        """Create control panel widget."""
        if self.video_pane1 is None or self.video_pane2 is None:
            raise RuntimeError("Video panes must be created before control panel")

        if self.timeline_controller is None:
            raise RuntimeError("Timeline controller must be created before control panel")

        if self.app is None:
            raise RuntimeError("wx.App must be initialized before creating control panel")
        if self.main_frame is None:
            raise RuntimeError("MainFrame must be created before creating control panel")

        if self.playback_controller is not None:
            self.control_panel = ControlPanel(
                parent=self.main_frame,
                playback_controller=self.playback_controller,
                timeline_controller=self.timeline_controller,
                video_pane1=self.video_pane1,
                video_pane2=self.video_pane2,
                on_timeline_scrub_drag=self._on_timeline_scrub_drag,
                on_timeline_scrub_release=self._on_timeline_scrub_release,
                on_sync_offset_changed=self._on_sync_offset_changed,
            )
        else:
            from video_comparator.common.types import PlaybackState

            mock_playback_controller = MagicMock()
            mock_playback_controller.state = PlaybackState.STOPPED
            self.control_panel = ControlPanel(
                parent=self.main_frame,
                playback_controller=mock_playback_controller,
                timeline_controller=self.timeline_controller,
                video_pane1=self.video_pane1,
                video_pane2=self.video_pane2,
                on_timeline_scrub_drag=self._on_timeline_scrub_drag,
                on_timeline_scrub_release=self._on_timeline_scrub_release,
                on_sync_offset_changed=self._on_sync_offset_changed,
            )

    def _create_shortcut_manager(self) -> None:
        """Create shortcut manager with command handlers."""
        command_handlers: Dict[str, Callable] = {}

        command_handlers["play_pause"] = self._handle_play_pause
        command_handlers["play_pause_reverse"] = self._handle_play_pause_reverse
        command_handlers["play_forward"] = self._handle_play_forward
        command_handlers["play_reverse"] = self._handle_play_reverse
        command_handlers["stop"] = self._handle_stop
        command_handlers["step_forward"] = self._handle_step_forward
        command_handlers["step_backward"] = self._handle_step_backward

        if self.timeline_controller is not None:
            command_handlers["seek_backward_10s"] = self._handle_seek_backward_10s
            command_handlers["seek_forward_10s"] = self._handle_seek_forward_10s
            command_handlers["sync_nudge_forward"] = self._handle_sync_nudge_forward
            command_handlers["sync_nudge_backward"] = self._handle_sync_nudge_backward

        if self.layout_manager is not None:
            command_handlers["toggle_layout"] = self._handle_toggle_layout
            command_handlers["toggle_scaling"] = self._handle_toggle_scaling

        if self.video_pane1 is not None and self.video_pane2 is not None:
            command_handlers["zoom_in"] = self._handle_zoom_in
            command_handlers["zoom_out"] = self._handle_zoom_out
            command_handlers["zoom_reset"] = self._handle_zoom_reset

        settings = self.settings_manager.get_settings()
        custom_bindings = None
        if settings.shortcut_overrides:
            from video_comparator.input.shortcut_manager import KeyBinding

            custom_bindings = {}
            for command, binding_dict in settings.shortcut_overrides.items():
                custom_bindings[command] = KeyBinding(**binding_dict)

        self.shortcut_manager = ShortcutManager(
            command_handlers=command_handlers,
            custom_bindings=custom_bindings,
        )

    def _finalize_main_frame(self) -> None:
        """Finalize MainFrame setup with all components and show it."""
        if self.layout_manager is None:
            raise RuntimeError("Layout manager must be created before finalizing main frame")
        if self.control_panel is None:
            raise RuntimeError("Control panel must be created before finalizing main frame")
        if self.shortcut_manager is None:
            raise RuntimeError("Shortcut manager must be created before finalizing main frame")
        if self.main_frame is None:
            raise RuntimeError("MainFrame must be created before finalizing")

        self.main_frame.layout_manager = self.layout_manager
        self.main_frame.control_panel = self.control_panel
        self.main_frame.shortcut_manager = self.shortcut_manager
        self.main_frame.on_close_request = self._on_main_frame_close

        self.main_frame.update_layout()
        self.error_handler.parent_window = self.main_frame

        self.main_frame.set_menu_handlers(
            on_open_video_1=self._handle_open_video_1,
            on_open_video_2=self._handle_open_video_2,
            on_close_videos=self._handle_close_videos,
            on_toggle_layout=self._handle_toggle_layout,
            on_toggle_scaling=self._handle_toggle_scaling,
        )
        if self.video_pane1 is not None:
            self.video_pane1.set_on_request_open_file(self._handle_open_video_1)
            self.video_pane1.set_on_files_dropped(lambda paths: self._handle_dropped_path_for_slot(1, Path(paths[0])))
            self.video_pane1.set_on_zoom_changed(self._handle_zoom_ui_update)
            self.video_pane1.SetToolTip("Video 1 — drop a file here or use File → Open Video 1")
        if self.video_pane2 is not None:
            self.video_pane2.set_on_request_open_file(self._handle_open_video_2)
            self.video_pane2.set_on_files_dropped(lambda paths: self._handle_dropped_path_for_slot(2, Path(paths[0])))
            self.video_pane2.set_on_zoom_changed(self._handle_zoom_ui_update)
            self.video_pane2.SetToolTip("Video 2 — drop a file here or use File → Open Video 2")

        self._update_control_panel_load_state()
        self._create_playback_timer()
        self.main_frame.Show()
        self._request_main_window_foreground()
        self._load_initial_videos()

    def _request_main_window_foreground(self) -> None:
        """Request foreground activation after the main frame is shown.

        ``Show()`` alone is often insufficient on macOS/Linux for stacking order and
        focus; wxWidgets recommends ``Raise()`` with a deferred raise via
        ``RaiseLater()`` when the toolkit provides it, otherwise ``wx.CallAfter(Raise)``.
        The OS may still refuse activation
        (e.g. launch from certain terminals or background contexts).
        """
        frame = self.main_frame
        if frame is None:
            return
        frame.Raise()
        raise_later = getattr(frame, "RaiseLater", None)
        if callable(raise_later):
            raise_later()
        else:
            wx.CallAfter(frame.Raise)

    def _load_initial_videos(self) -> None:
        """Load videos from command-line paths if any were provided."""
        for i, path in enumerate(self._initial_video_paths):
            slot = i + 1
            self._load_video_path_for_slot(slot, path)
        self._apply_initial_sync_offset()

    def _load_video_path_for_slot(self, slot: int, path: Path) -> None:
        """Load a filesystem video path into a slot using shared load/apply flow."""
        metadata = self.media_loader.load_video_file_from_path(path)
        if metadata is not None:
            self._apply_loaded_video(slot, metadata)

    def _apply_initial_sync_offset(self) -> None:
        """Apply startup sync offset and refresh UI/frames."""
        if self.timeline_controller is None:
            return
        self.timeline_controller.set_sync_offset(self._initial_sync_offset_frames)
        if self.control_panel is not None:
            self.control_panel.sync_controls.update_offset()
            if self.control_panel.timeline_slider is not None:
                self.control_panel.timeline_slider.update_range_after_sync_offset_change()
        if self._initial_sync_offset_frames != 0:
            self._on_sync_offset_changed()

    def _create_placeholder_metadata(self) -> VideoMetadata:
        """Create placeholder metadata for initial state (no video loaded).

        Duration and total_frames are 0 so timeline range is (0, 0) until a
        video is loaded; when one is loaded, range is that video's duration.
        """
        return VideoMetadata(
            file_path=None,
            duration=0.0,
            fps=1.0,
            width=1920,
            height=1080,
            pixel_format="yuv420p",
            total_frames=0,
            time_base=1.0,
        )

    def _on_frames_ready(
        self,
        result_video1: "FrameResult",
        result_video2: "FrameResult",
        time_v1: float,
        frame_v1: int,
        time_v2: float,
        frame_v2: int,
    ) -> None:
        """Handle frame callback from playback controller.

        Defers pane updates to the next event loop iteration via wx.CallAfter so
        that Refresh() is processed correctly (avoids blank panes when called from
        timer or step handlers).

        Args:
            result_video1: FrameResult for video 1
            result_video2: FrameResult for video 2
            time_v1: Resolved time for video 1 (seconds)
            frame_v1: Resolved frame index for video 1
            time_v2: Resolved time for video 2 (seconds)
            frame_v2: Resolved frame index for video 2
        """
        has1 = result_video1.frame is not None
        has2 = result_video2.frame is not None
        if self._repl_play_perf.is_active():
            if has1 and has2:
                self._repl_play_perf.record_delivery(
                    frame_v1=frame_v1,
                    frame_v2=frame_v2,
                    time_v1=time_v1,
                    time_v2=time_v2,
                )
            else:
                self._repl_play_perf.record_discard(
                    frame_v1=frame_v1,
                    frame_v2=frame_v2,
                    status_v1=result_video1.status.name,
                    status_v2=result_video2.status.name,
                )
        print_framedebug(
            "Application: frames_ready received frame_v1=%d frame_v2=%d "
            "has_frame1=%s has_frame2=%s status1=%s status2=%s"
            % (
                frame_v1,
                frame_v2,
                has1,
                has2,
                result_video1.status.name,
                result_video2.status.name,
            )
        )
        if not has1 or not has2:
            print_framedebug(
                "Application: frame discarded before render (missing): " "video1=%s video2=%s" % (not has1, not has2)
            )
        frame1 = result_video1.frame.copy() if result_video1.frame is not None else None
        frame2 = result_video2.frame.copy() if result_video2.frame is not None else None
        wx.CallAfter(
            self._apply_frames_to_panes,
            frame1,
            frame2,
            time_v1,
            frame_v1,
            time_v2,
            frame_v2,
        )

    def _apply_frames_to_panes(
        self,
        frame1: Optional[np.ndarray],
        frame2: Optional[np.ndarray],
        time_v1: float,
        frame_v1: int,
        time_v2: float,
        frame_v2: int,
    ) -> None:
        """Set frame data and playback info on video panes (must run on main thread)."""
        shape1 = frame1.shape if frame1 is not None else None
        shape2 = frame2.shape if frame2 is not None else None
        print_framedebug(
            "Application: rendering to panes frame_v1=%d frame_v2=%d "
            "pane1=%s pane2=%s" % (frame_v1, frame_v2, shape1, shape2)
        )
        if self.video_pane1 is not None:
            self.video_pane1.set_frame(frame1)
            self.video_pane1.set_playback_info(time_v1, frame_v1)
        if self.video_pane2 is not None:
            self.video_pane2.set_frame(frame2)
            self.video_pane2.set_playback_info(time_v2, frame_v2)

    def _on_timeline_scrub_drag(self) -> None:
        """Slider thumb drag: preview keyframes at intent **T**; pause play without moving **T**."""
        if self.playback_controller is None or self.timeline_controller is None:
            return
        if self._scrub_resume_direction is None and self.playback_controller.state == PlaybackState.PLAYING:
            self._scrub_resume_direction = self.playback_controller.playback_direction
            self.playback_controller.pause()
        target_v1, target_v2 = self.timeline_controller.get_target_pts_ticks()
        self.playback_controller.deliver_at_targets(DeliveryMode.PREVIEW, target_v1, target_v2)

    def _on_timeline_scrub_release(self) -> None:
        """Slider release or click-jump: committed frame-accurate delivery at intent **T**."""
        if self.playback_controller is None:
            return
        resume_direction = self._scrub_resume_direction
        self._scrub_resume_direction = None
        self.playback_controller.deliver_current(DeliveryMode.COMMITTED)
        if resume_direction is not None:
            if resume_direction == PlaybackDirection.REVERSE:
                self.playback_controller.play_reverse()
            else:
                self.playback_controller.play_forward()
        if self.control_panel is not None:
            self.control_panel.update_button_states()

    def _on_timeline_position_changed(self) -> None:
        """Committed seek at current intent **T** (±10 s, REPL seek, legacy slider hook)."""
        self._on_timeline_scrub_release()

    def _on_sync_offset_changed(self) -> None:
        """Called when user changes sync offset (slider or ±1). Refresh timeline UI and frames when not playing."""
        if self.timeline_controller is None:
            return
        if self.control_panel is not None and self.control_panel.timeline_slider is not None:
            self.control_panel.timeline_slider.update_range_after_sync_offset_change()
        if self.playback_controller is None:
            return
        if self.playback_controller.state != PlaybackState.PLAYING:
            self.playback_controller.refresh_on_sync_offset_change()

    def _create_playback_timer(self) -> None:
        """Create and bind the playback advance timer (call tick when playing)."""
        if self.main_frame is None or not isinstance(self.main_frame, wx.EvtHandler):
            return
        self._playback_timer = wx.Timer(self.main_frame)
        self.main_frame.Bind(wx.EVT_TIMER, self._on_playback_timer, self._playback_timer)

    def _on_main_frame_close(self, event: wx.CloseEvent) -> None:
        """Close handler that guarantees timers/threads are stopped before frame destroy."""
        self.shutdown()
        event.Skip()

    def _on_playback_timer(self, event: wx.TimerEvent) -> None:
        """Advance continuous playback via ``PlaybackController.tick`` only.

        Does not call ``TimelineController.set_position`` directly; ``tick`` updates master **T**
        in tick space and delivers per-stream committed pictures when lattice boundaries cross.
        Refreshes the timeline slider from the controller after each tick.
        """
        if self.playback_controller is None:
            return
        if self.playback_controller.state != PlaybackState.PLAYING:
            # Drop stale baseline while paused/stopped so resume does not
            # apply elapsed wall-clock pause time as playback delta.
            self._last_tick_time = 0.0
            return
        now = time.perf_counter()
        timeline = self.timeline_controller
        record_perf = self._repl_play_perf.is_active() and timeline is not None
        before_ticks = 0
        if record_perf:
            assert timeline is not None
            before_ticks = timeline.get_master_position_ticks()
        wall_delta = (now - self._last_tick_time) if self._last_tick_time > 0 else 0.0
        handler_start = now
        if self._last_tick_time > 0:
            delta = now - self._last_tick_time
            if timeline is not None and timeline.metadata_video1.fps > 0:
                # Cap wall-clock delta so a slow decode cannot advance **T** by many frames at once.
                max_delta = 1.0 / timeline.metadata_video1.fps
                if delta > max_delta:
                    delta = max_delta
            self.playback_controller.tick(delta)
        handler_ms = (time.perf_counter() - handler_start) * 1000.0
        if record_perf and timeline is not None:
            after_ticks = timeline.get_master_position_ticks()
            self._repl_play_perf.record_tick(
                wall_delta=wall_delta,
                handler_ms=handler_ms,
                advanced=after_ticks != before_ticks,
                master_ticks=after_ticks,
            )
        self._last_tick_time = now
        if self.control_panel is not None and self.control_panel.timeline_slider is not None:
            self.control_panel.timeline_slider.update_position()
        if self.control_panel is not None:
            self.control_panel.update_button_states()

    def _handle_play_pause(self) -> None:
        """Space: pause when playing; unpause always forward; stopped → forward play (Specification §5)."""
        if self.playback_controller is None:
            return
        if self.playback_controller.state == PlaybackState.PLAYING:
            self.playback_controller.pause()
        else:
            self.playback_controller.play_forward()
        if self.control_panel is not None:
            self.control_panel.update_button_states()

    def _handle_play_pause_reverse(self) -> None:
        """Shift+Space: pause when playing; otherwise reverse unpause/reverse start."""
        if self.playback_controller is None:
            return
        pc = self.playback_controller
        if pc.state == PlaybackState.PLAYING:
            pc.pause()
        else:
            pc.play_reverse()
        if self.control_panel is not None:
            self.control_panel.update_button_states()

    def _handle_seek_backward_10s(self) -> None:
        """Seek timeline −10 seconds (clamped)."""
        self._seek_timeline_seconds(-10.0)

    def _handle_seek_forward_10s(self) -> None:
        """Seek timeline +10 seconds (clamped)."""
        self._seek_timeline_seconds(10.0)

    def _seek_timeline_seconds(self, delta_seconds: float) -> None:
        """Apply a signed timeline jump in master tick space; refresh slider + frames."""
        if self.timeline_controller is None:
            return
        min_ticks, max_ticks = self.timeline_controller.get_effective_range_ticks()
        if max_ticks <= min_ticks:
            return
        cur_ticks = self.timeline_controller.get_master_position_ticks()
        new_ticks = max(min_ticks, min(cur_ticks + seconds_to_master_ticks(delta_seconds), max_ticks))
        if new_ticks == cur_ticks:
            return
        self.timeline_controller.set_master_position_ticks(new_ticks)
        if self.control_panel is not None and self.control_panel.timeline_slider is not None:
            self.control_panel.timeline_slider.update_position()
        self._on_timeline_position_changed()
        if self.control_panel is not None:
            self.control_panel.update_button_states()

    def _handle_play_forward(self) -> None:
        """Start or switch to forward play."""
        if self.playback_controller is None:
            return
        self.playback_controller.play_forward()
        if self.control_panel is not None:
            self.control_panel.update_button_states()

    def _handle_play_reverse(self) -> None:
        """Start or switch to reverse play."""
        if self.playback_controller is None:
            return
        self.playback_controller.play_reverse()
        if self.control_panel is not None:
            self.control_panel.update_button_states()

    def _stop_and_rewind_to_start(self) -> None:
        """Stop playback, set T=0, sync slider, refresh panes (no cache invalidate)."""
        if self.playback_controller is None:
            return
        for cache in (self.frame_cache_video1, self.frame_cache_video2):
            if cache is not None:
                cache.cancel_prefetch()
        self.playback_controller.stop()
        if self.control_panel is not None and self.control_panel.timeline_slider is not None:
            self.control_panel.timeline_slider.update_position()
        if self.control_panel is not None:
            self.control_panel.update_button_states()

    def _handle_stop(self) -> None:
        """Handle stop command (UI Stop, Ctrl+S)."""
        self._stop_and_rewind_to_start()

    def _handle_step_forward(self) -> None:
        """Handle step forward command."""
        if self.playback_controller is None:
            return
        self.playback_controller.frame_step_forward()
        if self.control_panel is not None and self.control_panel.timeline_slider is not None:
            self.control_panel.timeline_slider.update_position()
        if self.control_panel is not None:
            self.control_panel.update_button_states()

    def _handle_step_backward(self) -> None:
        """Handle step backward command."""
        if self.playback_controller is None:
            return
        self.playback_controller.frame_step_backward()
        if self.control_panel is not None and self.control_panel.timeline_slider is not None:
            self.control_panel.timeline_slider.update_position()
        if self.control_panel is not None:
            self.control_panel.update_button_states()

    def _handle_toggle_layout(self) -> None:
        """Handle toggle layout command."""
        if self.layout_manager is None:
            return
        self.layout_manager.toggle_orientation()
        if self.main_frame is not None:
            self.main_frame.update_layout()

    def _handle_zoom_in(self) -> None:
        """Handle zoom in command."""
        if self.video_pane1 is None or self.video_pane2 is None:
            return
        zf = VideoPane.ZOOM_STEP_FACTOR
        self.video_pane1.zoom_at_video_center(zf)
        self.video_pane2.zoom_at_video_center(zf)
        if self.control_panel is not None:
            self.control_panel.zoom_controls.update_zoom_display()

    def _handle_zoom_out(self) -> None:
        """Handle zoom out command."""
        if self.video_pane1 is None or self.video_pane2 is None:
            return
        zf = 1.0 / VideoPane.ZOOM_STEP_FACTOR
        self.video_pane1.zoom_at_video_center(zf)
        self.video_pane2.zoom_at_video_center(zf)
        if self.control_panel is not None:
            self.control_panel.zoom_controls.update_zoom_display()

    def _handle_zoom_reset(self) -> None:
        """Handle zoom reset command."""
        if self.video_pane1 is None or self.video_pane2 is None:
            return
        self.video_pane1.reset_zoom_pan()
        self.video_pane2.reset_zoom_pan()
        if self.control_panel is not None:
            self.control_panel.zoom_controls.update_zoom_display()

    def _handle_zoom_ui_update(self) -> None:
        """Refresh zoom labels after pane-driven zoom changes (e.g. mouse wheel)."""
        if self.control_panel is not None:
            self.control_panel.zoom_controls.update_zoom_display()

    def _handle_toggle_scaling(self) -> None:
        """Handle toggle scaling mode command."""
        if self.layout_manager is None:
            return
        self.layout_manager.toggle_scaling_mode()

    def _update_control_panel_load_state(self) -> None:
        """Update control panel play/sync enabled state from current video load state."""
        if self.control_panel is None:
            return
        has_v1 = self.metadata_video1 is not None and self.metadata_video1.file_path is not None
        has_v2 = self.metadata_video2 is not None and self.metadata_video2.file_path is not None
        self.control_panel.update_load_state(has_v1, has_v2)

    def _handle_open_video_1(self) -> None:
        """Open file chooser and load video 1."""
        if self.main_frame is None:
            return
        metadata = self.media_loader.load_video_file(self.main_frame)
        if metadata is None:
            return
        self._apply_loaded_video(1, metadata)

    def _handle_open_video_2(self) -> None:
        """Open file chooser and load video 2."""
        if self.main_frame is None:
            return
        metadata = self.media_loader.load_video_file(self.main_frame)
        if metadata is None:
            return
        self._apply_loaded_video(2, metadata)

    def _handle_close_videos(self) -> None:
        """Unload both videos and restore startup-equivalent UI/controller state."""
        if self.playback_controller is not None:
            self.playback_controller.stop()
            self.playback_controller.shutdown()
            self.playback_controller = None

        if self.frame_cache_video1 is not None:
            self.frame_cache_video1.prepare_for_decoder_close()
        if self.decoder_video1 is not None:
            self.decoder_video1.close()
            self.decoder_video1 = None
        if self.frame_cache_video1 is not None:
            self.frame_cache_video1.invalidate()

        if self.frame_cache_video2 is not None:
            self.frame_cache_video2.prepare_for_decoder_close()
        if self.decoder_video2 is not None:
            self.decoder_video2.close()
            self.decoder_video2 = None
        if self.frame_cache_video2 is not None:
            self.frame_cache_video2.invalidate()

        placeholder1 = self._create_placeholder_metadata()
        placeholder2 = self._create_placeholder_metadata()
        self.metadata_video1 = placeholder1
        self.metadata_video2 = placeholder2

        if self.timeline_controller is not None:
            self.timeline_controller.set_metadata_video1(placeholder1)
            self.timeline_controller.set_metadata_video2(placeholder2)
            self.timeline_controller.set_sync_offset(0)
            self.timeline_controller.set_position(0.0)

        if self.video_pane1 is not None:
            self.video_pane1.set_metadata(None)
            self.video_pane1.set_frame(None)
            self.video_pane1.set_playback_info(0.0, 0)
            self.video_pane1.reset_zoom_pan()
        if self.video_pane2 is not None:
            self.video_pane2.set_metadata(None)
            self.video_pane2.set_frame(None)
            self.video_pane2.set_playback_info(0.0, 0)
            self.video_pane2.reset_zoom_pan()

        if self.control_panel is not None:
            self.control_panel.update_load_state(False, False)
            if self.control_panel.timeline_slider is not None:
                self.control_panel.timeline_slider.update_range()
                self.control_panel.timeline_slider.update_position()
            self.control_panel.sync_controls.update_offset()
            self.control_panel.zoom_controls.update_zoom_display()

        self._last_tick_time = 0.0

    def _handle_dropped_path_for_slot(self, slot: int, path: Path) -> None:
        """Load a video from a dropped filesystem path (same pipeline as File → Open)."""
        if slot not in (1, 2):
            return
        if not self.media_loader.is_plausible_video_path(path):
            self.error_handler.handle_error(ValueError(f"Not a supported video file type: {path.name}"))
            return
        self._load_video_path_for_slot(slot, path)

    def _apply_loaded_video(self, slot: int, metadata: VideoMetadata) -> None:
        """Apply loaded metadata to the given slot (1 or 2) and update decoders/caches/UI."""
        from video_comparator.decode.video_decoder import VideoDecoder

        if metadata.file_path is None:
            return
        if self.timeline_controller is None or self.frame_cache_video1 is None or self.frame_cache_video2 is None:
            return

        if slot == 1:
            if self.frame_cache_video1 is not None:
                self.frame_cache_video1.prepare_for_decoder_close()
            if self.decoder_video1 is not None:
                self.decoder_video1.close()
            if self.frame_cache_video1 is not None:
                self.frame_cache_video1.invalidate()
            self.metadata_video1 = metadata
            self.decoder_video1 = VideoDecoder(metadata)
            if self.frame_cache_video1 is None:
                self.frame_cache_video1 = FrameCache(max_memory_mb=100)
            else:
                self.frame_cache_video1.invalidate()
            self.timeline_controller.set_metadata_video1(metadata)
            if self.video_pane1 is not None:
                self.video_pane1.set_metadata(metadata)
        else:
            if self.frame_cache_video2 is not None:
                self.frame_cache_video2.prepare_for_decoder_close()
            if self.decoder_video2 is not None:
                self.decoder_video2.close()
            if self.frame_cache_video2 is not None:
                self.frame_cache_video2.invalidate()
            self.metadata_video2 = metadata
            self.decoder_video2 = VideoDecoder(metadata)
            if self.frame_cache_video2 is None:
                self.frame_cache_video2 = FrameCache(max_memory_mb=100)
            else:
                self.frame_cache_video2.invalidate()
            self.timeline_controller.set_metadata_video2(metadata)
            if self.video_pane2 is not None:
                self.video_pane2.set_metadata(metadata)

        if self.control_panel is not None and self.control_panel.timeline_slider is not None:
            self.control_panel.timeline_slider.update_range()

        self._reset_zoom_for_loaded_slot(slot)

        if (
            self.decoder_video1 is not None or self.decoder_video2 is not None
        ) and self.timeline_controller is not None:
            self.playback_controller = PlaybackController(
                timeline_controller=self.timeline_controller,
                decoder_video1=self.decoder_video1,
                decoder_video2=self.decoder_video2,
                frame_cache_video1=self.frame_cache_video1,
                frame_cache_video2=self.frame_cache_video2,
                error_handler=self.error_handler,
                frame_callback=self._on_frames_ready,
            )
            if self.control_panel is not None:
                self.control_panel.set_playback_controller(self.playback_controller)
            self.timeline_controller.set_position(0.0)
            self.playback_controller.deliver_current()
            if self.control_panel is not None and self.control_panel.timeline_slider is not None:
                self.control_panel.timeline_slider.update_position()

        self._update_control_panel_load_state()
        if self.main_frame is not None and self.layout_manager is not None:
            self.layout_manager.update_layout(
                self.main_frame.GetClientSize().GetWidth(),
                self.main_frame.GetClientSize().GetHeight(),
            )

    def _reset_zoom_for_loaded_slot(self, slot: int) -> None:
        """Reset zoom/pan for the pane that received a new file; mirror to both when zoom is synchronized."""
        if slot not in (1, 2):
            return
        if self.video_pane1 is None or self.video_pane2 is None:
            return
        synchronized = True
        if self.control_panel is not None:
            synchronized = self.control_panel.zoom_controls.synchronized
        if slot == 1:
            self.video_pane1.reset_zoom_pan()
            if synchronized:
                self.video_pane2.reset_zoom_pan()
        else:
            self.video_pane2.reset_zoom_pan()
            if synchronized:
                self.video_pane1.reset_zoom_pan()
        if self.control_panel is not None:
            self.control_panel.zoom_controls.update_zoom_display()

    def _handle_sync_nudge_forward(self) -> None:
        """Handle sync nudge forward command."""
        if self.timeline_controller is None:
            return
        if self.control_panel is None or not self.control_panel.sync_controls.offset_slider.IsEnabled():
            return
        self.timeline_controller.increment_sync_offset()
        if self.control_panel is not None:
            self.control_panel.sync_controls.update_offset()
        self._on_sync_offset_changed()

    def _handle_sync_nudge_backward(self) -> None:
        """Handle sync nudge backward command."""
        if self.timeline_controller is None:
            return
        if self.control_panel is None or not self.control_panel.sync_controls.offset_slider.IsEnabled():
            return
        self.timeline_controller.decrement_sync_offset()
        if self.control_panel is not None:
            self.control_panel.sync_controls.update_offset()
        self._on_sync_offset_changed()

    def enable_script_repl(self) -> None:
        """Enable stdin REPL (call before ``run()``). Commands run on the GUI thread."""
        self._script_repl_enabled = True

    def start_scripted_testing_mode(self) -> None:
        """Start the playback timer without entering ``MainLoop`` (integration tests)."""
        if self._playback_timer is not None:
            self._playback_timer.Start(33)
            self._last_tick_time = 0.0

    def stop_scripted_testing_mode(self) -> None:
        """Stop the playback timer after scripted integration tests."""
        if self._playback_timer is not None:
            self._playback_timer.Stop()
            self._last_tick_time = 0.0

    def drain_pending_events(self, seconds: float) -> None:
        """Process wx events for up to ``seconds`` (load, decode callbacks, timer ticks)."""
        if self.app is None:
            return
        deadline = time.monotonic() + max(seconds, 0.0)
        while time.monotonic() < deadline:
            self.app.ProcessPendingEvents()
            time.sleep(0.02)

    def is_repl_timed_play_pending(self) -> bool:
        """True while a REPL ``play`` awaits auto-pause (playback timer must run)."""
        return self._repl_timed_play_deadline is not None

    def poll_repl_timed_play(self) -> Optional[str]:
        """When timed ``play`` finishes or times out, return the REPL line; else ``None``."""
        if self._repl_timed_play_deadline is None:
            return None
        limit_seconds = self._repl_timed_play_limit_seconds or 0.0
        if time.monotonic() > self._repl_timed_play_deadline:
            self._repl_play_perf.discard()
            self._clear_repl_timed_play()
            return f"ERR: play {limit_seconds}s did not finish within allotted time"
        if self.playback_controller is not None and self.playback_controller.state == PlaybackState.PLAYING:
            return None
        return self._repl_finish_timed_play_response()

    def _repl_finish_timed_play_response(self) -> str:
        self._repl_process_pending_events()
        events = self._repl_play_perf.stop()
        self._clear_repl_timed_play()
        lines = [f"OK: {self._repl_status_summary()}", self._repl_play_perf.format_line(events)]
        return "\n".join(lines)

    def execute_script_command(self, line: str) -> ReplCommandResult:
        """Execute one REPL line (must run on the main/GUI thread).

        Returns:
            Immediate ``OK``/``ERR`` text, or ``REPL_PLAY_PENDING`` for timed ``play``.
        """
        from video_comparator.app.script_repl import ReplParseError, parse_repl_line

        try:
            command = parse_repl_line(line)
        except ReplParseError as exc:
            return f"ERR: {exc}"
        if command is None:
            return "OK: (ignored)"
        if command.name == "info":
            self._repl_process_pending_events()
            return self._repl_info()
        if command.name == "quit":
            return self._repl_quit()
        try:
            if not self._has_loaded_video_for_repl():
                return "ERR: no video loaded"
            if command.name == "stop":
                self._repl_stop()
            elif command.name == "step":
                self._repl_step(int(command.numeric_arg))  # type: ignore[arg-type]
            elif command.name == "play":
                self._repl_start_timed_play(float(command.numeric_arg))  # type: ignore[arg-type]
                return REPL_PLAY_PENDING
            elif command.name == "offset-relative":
                self._repl_offset_relative(int(command.numeric_arg))  # type: ignore[arg-type]
            elif command.name == "offset-absolute":
                self._repl_offset_absolute(int(command.numeric_arg))  # type: ignore[arg-type]
            elif command.name == "seek-relative":
                self._seek_timeline_seconds(float(command.numeric_arg))  # type: ignore[arg-type]
            elif command.name == "seek-absolute":
                self._repl_seek_absolute(float(command.numeric_arg))  # type: ignore[arg-type]
            else:
                return f"ERR: unhandled command {command.name!r}"
        except Exception as exc:
            return f"ERR: {exc}"
        self._repl_process_pending_events()
        return f"OK: {self._repl_status_summary()}"

    def _repl_process_pending_events(self) -> None:
        """Run pending wx callbacks (e.g. ``CallAfter`` pane updates) before REPL status/info."""
        if self.app is not None:
            for _ in range(50):
                self.app.ProcessPendingEvents()

    def _has_loaded_video_for_repl(self) -> bool:
        has_v1 = self.metadata_video1 is not None and self.metadata_video1.file_path is not None
        has_v2 = self.metadata_video2 is not None and self.metadata_video2.file_path is not None
        return has_v1 or has_v2

    def _repl_info(self) -> str:
        """Report pane overlay text and control-panel slider/label state."""
        lines = ["OK:"]
        if self.control_panel is not None:
            ts = self.control_panel.timeline_slider
            slider_ms = ts.slider.GetValue()
            lines.append(f"timeline_slider_ms={slider_ms}")
            lines.append(f"timeline_label={ts.position_label.GetLabel()!r}")
            sync = self.control_panel.sync_controls
            lines.append(f"offset_slider_frames={sync.offset_slider.GetValue()}")
            lines.append(f"offset_label={sync.offset_label.GetLabel()!r}")
        else:
            lines.append("timeline=(no control panel)")
            lines.append("offset=(no control panel)")
        lines.append("video1:")
        lines.extend(f"  {row}" for row in self._repl_pane_overlay_lines(self.video_pane1))
        lines.append("video2:")
        lines.extend(f"  {row}" for row in self._repl_pane_overlay_lines(self.video_pane2))
        if self.playback_controller is not None:
            lines.append(f"playback_state={self.playback_controller.state.name}")
        return "\n".join(lines)

    @staticmethod
    def _repl_pane_overlay_lines(pane: Optional[VideoPane]) -> list[str]:
        if pane is None:
            return ["(no pane)"]
        return pane.get_overlay_lines()

    @staticmethod
    def _repl_committed_frame_display(pane: Optional[VideoPane]) -> str:
        if pane is None:
            return "?"
        index = pane.get_committed_presentation_key()
        return "?" if index is None else str(index)

    def _repl_status_summary(self) -> str:
        if self.timeline_controller is None:
            return "intent_T=? committed_f1=? committed_f2=? sync=? state=?"
        t = self.timeline_controller.current_position
        f1 = self._repl_committed_frame_display(self.video_pane1)
        f2 = self._repl_committed_frame_display(self.video_pane2)
        sync = self.timeline_controller.sync_offset_frames
        state = self.playback_controller.state.name if self.playback_controller is not None else "?"
        return f"intent_T={t:.3f} committed_f1={f1} committed_f2={f2} sync={sync} state={state}"

    def _repl_step(self, frame_count: int) -> None:
        if frame_count == 0 or self.playback_controller is None:
            return
        forward = frame_count > 0
        steps = abs(frame_count)
        for _ in range(steps):
            if forward:
                self._handle_step_forward()
            else:
                self._handle_step_backward()

    def _repl_start_timed_play(self, limit_seconds: float) -> None:
        """Start timed play; ScriptRepl polls ``poll_repl_timed_play`` (does not block GUI)."""
        if self.playback_controller is None:
            raise RuntimeError("playback controller not initialized")
        if limit_seconds == 0.0:
            raise ValueError("play requires non-zero seconds")
        self._repl_play_perf.start()
        self.playback_controller.play(limit_seconds=limit_seconds)
        if self.control_panel is not None:
            self.control_panel.update_button_states()
        try:
            speed = max(float(self.playback_controller.playback_speed), 0.01)
        except (TypeError, ValueError):
            speed = 1.0
        self._repl_timed_play_limit_seconds = abs(limit_seconds)
        # Timeline play advances one frame period per timer tick; allow several seconds of wall
        # time per second of timeline so slow GOP decodes can still reach the limit and pause.
        wall_budget = (self._repl_timed_play_limit_seconds / speed) * 8.0 + 8.0
        self._repl_timed_play_deadline = time.monotonic() + wall_budget

    def _clear_repl_timed_play(self) -> None:
        self._repl_timed_play_deadline = None
        self._repl_timed_play_limit_seconds = None

    def _repl_quit(self) -> str:
        """Exit the application main loop (REPL and scripted manual tests)."""
        if self.app is not None:
            wx.CallAfter(self._exit_main_loop_for_repl)
        return "OK: quitting"

    def _exit_main_loop_for_repl(self) -> None:
        if self.app is not None:
            self.app.ExitMainLoop()

    def _repl_offset_relative(self, frame_delta: int) -> None:
        if frame_delta == 0 or self.timeline_controller is None:
            return
        if self.control_panel is None or not self.control_panel.sync_controls.offset_slider.IsEnabled():
            raise RuntimeError("sync offset controls disabled (need two videos)")
        for _ in range(abs(frame_delta)):
            if frame_delta > 0:
                self._handle_sync_nudge_forward()
            else:
                self._handle_sync_nudge_backward()

    def _repl_offset_absolute(self, offset_frames: int) -> None:
        if self.timeline_controller is None:
            return
        if self.control_panel is None or not self.control_panel.sync_controls.offset_slider.IsEnabled():
            raise RuntimeError("sync offset controls disabled (need two videos)")
        self.timeline_controller.set_sync_offset(offset_frames)
        self.control_panel.sync_controls.update_offset()
        self._on_sync_offset_changed()

    def _repl_seek_absolute(self, position_seconds: float) -> None:
        if self.timeline_controller is None:
            return
        if position_seconds < 0.0:
            raise ValueError("seek-absolute requires position >= 0")
        self.timeline_controller.set_position(position_seconds)
        if self.control_panel is not None and self.control_panel.timeline_slider is not None:
            self.control_panel.timeline_slider.update_position()
        self._on_timeline_position_changed()
        if self.control_panel is not None:
            self.control_panel.update_button_states()

    def _repl_stop(self) -> None:
        """REPL stop — same as UI Stop (Specification §5 / §14)."""
        self._stop_and_rewind_to_start()

    def run(self) -> int:
        """Run the application main event loop.

        Returns:
            Exit code (0 for success)
        """
        if self.app is None:
            raise RuntimeError("wx.App must be initialized before running application")

        if self._playback_timer is not None:
            self._playback_timer.Start(33)
        if self._script_repl_enabled and self.main_frame is not None:
            import sys

            from video_comparator.app.script_repl import ScriptRepl

            ScriptRepl(self, sys.stdin).start()
        self.app.MainLoop()
        return 0

    def shutdown(self) -> None:
        """Shutdown the application and cleanup resources."""
        if self._is_shutting_down:
            return
        self._is_shutting_down = True
        self._clear_repl_timed_play()

        if self._playback_timer is not None:
            self._playback_timer.Stop()
            if self.main_frame is not None:
                self.main_frame.Unbind(wx.EVT_TIMER, handler=self._on_playback_timer, source=self._playback_timer)
            self._playback_timer = None
        if self.playback_controller is not None:
            self.playback_controller.shutdown()

        if self.frame_cache_video1 is not None:
            self.frame_cache_video1.close()
        if self.frame_cache_video2 is not None:
            self.frame_cache_video2.close()

        if self.decoder_video1 is not None:
            self.decoder_video1.close()
        if self.decoder_video2 is not None:
            self.decoder_video2.close()

        settings = self.settings_manager.get_settings()
        self.settings_manager.save()
