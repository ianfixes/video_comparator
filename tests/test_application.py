"""Unit tests for Application class."""

import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

import wx

from video_comparator.app.application import Application
from video_comparator.common.types import PlaybackDirection, PlaybackState
from video_comparator.config.settings_manager import SettingsManager
from video_comparator.errors.error_handler import ErrorHandler
from video_comparator.media.video_metadata import VideoMetadata
from video_comparator.sync.timeline_controller import TimelineController
from video_comparator.sync.timeline_ticks import seconds_to_master_ticks


class TestApplication(unittest.TestCase):
    """Test cases for Application class."""

    def setUp(self) -> None:
        """Set up test fixtures."""
        self.settings_manager = MagicMock(spec=SettingsManager)
        self.settings_manager.load.return_value = MagicMock(
            layout_orientation=MagicMock(),
            scaling_mode=MagicMock(),
            shortcut_overrides={},
        )
        self.settings_manager.get_settings.return_value = MagicMock(shortcut_overrides={})
        self.error_handler = MagicMock(spec=ErrorHandler)
        self.error_handler.parent_window = None

    def tearDown(self) -> None:
        """Clean up test fixtures."""
        if hasattr(self, "app") and self.app is not None:
            try:
                self.app.Destroy()
            except Exception:
                pass

    def test_initialization(self) -> None:
        """Test Application initialization."""
        app = Application(
            settings_manager=self.settings_manager,
            error_handler=self.error_handler,
        )
        self.assertEqual(app.settings_manager, self.settings_manager)
        self.assertEqual(app.error_handler, self.error_handler)
        self.assertIsNone(app.main_frame)

    def test_dependency_wiring_creates_all_subsystems(self) -> None:
        """Test dependency wiring creates all subsystems."""
        with patch("video_comparator.app.application.wx.App") as mock_app_class:
            mock_app = MagicMock()
            mock_app_class.return_value = mock_app
            app = Application(
                settings_manager=self.settings_manager,
                error_handler=self.error_handler,
            )
            mock_video_pane = MagicMock()
            mock_layout_manager = MagicMock()
            mock_timeline_controller = MagicMock()
            with patch("video_comparator.app.application.VideoPane", return_value=mock_video_pane), patch(
                "video_comparator.app.application.LayoutManager", return_value=mock_layout_manager
            ), patch(
                "video_comparator.app.application.TimelineController", return_value=mock_timeline_controller
            ), patch(
                "video_comparator.app.application.PlaybackController"
            ), patch(
                "video_comparator.app.application.ControlPanel"
            ), patch(
                "video_comparator.app.application.ShortcutManager"
            ), patch(
                "video_comparator.app.application.MainFrame"
            ), patch(
                "video_comparator.app.application.wx.Panel"
            ):
                app.initialize()
                self.assertIsNotNone(app.video_pane1)
                self.assertIsNotNone(app.video_pane2)
                self.assertIsNotNone(app.layout_manager)
                self.assertIsNotNone(app.timeline_controller)

    def test_main_frame_is_created_and_shown(self) -> None:
        """Test MainFrame is created and shown."""
        with patch("video_comparator.app.application.wx.App") as mock_app_class:
            mock_app = MagicMock()
            mock_app_class.return_value = mock_app
            app = Application(
                settings_manager=self.settings_manager,
                error_handler=self.error_handler,
            )
            mock_main_frame = MagicMock()
            mock_video_pane = MagicMock()
            with patch("video_comparator.app.application.VideoPane", return_value=mock_video_pane), patch(
                "video_comparator.app.application.LayoutManager"
            ), patch("video_comparator.app.application.TimelineController"), patch(
                "video_comparator.app.application.PlaybackController"
            ), patch(
                "video_comparator.app.application.ControlPanel"
            ), patch(
                "video_comparator.app.application.ShortcutManager"
            ), patch(
                "video_comparator.app.application.MainFrame", return_value=mock_main_frame
            ), patch(
                "video_comparator.app.application.wx.Panel"
            ), patch.object(
                mock_video_pane, "Reparent"
            ):
                app.initialize()
                self.assertEqual(app.main_frame, mock_main_frame)
                mock_main_frame.Show.assert_called_once()
                mock_main_frame.Raise.assert_called_once()
                mock_main_frame.RaiseLater.assert_called_once()

    def test_request_main_window_foreground_uses_raise_later_when_available(self) -> None:
        """Deferred Raise via RaiseLater when the toolkit provides it."""
        app = Application(settings_manager=self.settings_manager, error_handler=self.error_handler)

        class _FrameWithRaiseLater:
            def __init__(self) -> None:
                self.raise_calls = 0
                self.raise_later_calls = 0

            def Raise(self) -> None:
                self.raise_calls += 1

            def RaiseLater(self) -> None:
                self.raise_later_calls += 1

        frame = _FrameWithRaiseLater()
        app.main_frame = frame  # type: ignore[assignment]
        with patch("video_comparator.app.application.wx.CallAfter") as mock_call_after:
            app._request_main_window_foreground()
        self.assertEqual(frame.raise_calls, 1)
        self.assertEqual(frame.raise_later_calls, 1)
        mock_call_after.assert_not_called()

    def test_request_main_window_foreground_falls_back_to_call_after_without_raise_later(self) -> None:
        """Older wx builds without RaiseLater still get a deferred Raise via wx.CallAfter."""
        app = Application(settings_manager=self.settings_manager, error_handler=self.error_handler)

        class _FrameNoRaiseLater:
            def Raise(self) -> None:
                pass

        frame = _FrameNoRaiseLater()
        app.main_frame = frame  # type: ignore[assignment]
        with patch("video_comparator.app.application.wx.CallAfter") as mock_call_after:
            app._request_main_window_foreground()
        mock_call_after.assert_called_once()
        args, _kwargs = mock_call_after.call_args
        self.assertEqual(args[0], frame.Raise)

    def test_application_can_start_without_loading_media(self) -> None:
        """Test application can start without loading media (smoke test)."""
        with patch("video_comparator.app.application.wx.App") as mock_app_class:
            mock_app = MagicMock()
            mock_app_class.return_value = mock_app
            app = Application(
                settings_manager=self.settings_manager,
                error_handler=self.error_handler,
            )
            mock_video_pane = MagicMock()
            with patch("video_comparator.app.application.VideoPane", return_value=mock_video_pane), patch(
                "video_comparator.app.application.LayoutManager"
            ), patch("video_comparator.app.application.TimelineController"), patch(
                "video_comparator.app.application.PlaybackController"
            ), patch(
                "video_comparator.app.application.ControlPanel"
            ), patch(
                "video_comparator.app.application.ShortcutManager"
            ), patch(
                "video_comparator.app.application.MainFrame"
            ), patch(
                "video_comparator.app.application.wx.Panel"
            ), patch.object(
                mock_video_pane, "Reparent"
            ):
                app.initialize()
                self.assertIsNotNone(app.main_frame)

    def test_application_shutdown_cleanup(self) -> None:
        """Test application shutdown cleanup."""
        with patch("video_comparator.app.application.wx.App") as mock_app_class:
            mock_app = MagicMock()
            mock_app_class.return_value = mock_app
            app = Application(
                settings_manager=self.settings_manager,
                error_handler=self.error_handler,
            )
            app.frame_cache_video1 = MagicMock()
            app.frame_cache_video2 = MagicMock()
            app.decoder_video1 = MagicMock()
            app.decoder_video2 = MagicMock()
            app.playback_controller = MagicMock()

            app.shutdown()

            app.frame_cache_video1.close.assert_called_once()
            app.frame_cache_video2.close.assert_called_once()
            app.decoder_video1.close.assert_called_once()
            app.decoder_video2.close.assert_called_once()
            app.playback_controller.shutdown.assert_called_once()
            self.settings_manager.save.assert_called_once()

    def test_main_frame_close_handler_calls_shutdown_and_skips(self) -> None:
        """Close callback should run orderly shutdown before allowing frame destruction."""
        app = Application(settings_manager=self.settings_manager, error_handler=self.error_handler)
        event = MagicMock(spec=wx.CloseEvent)

        with patch.object(app, "shutdown") as mock_shutdown:
            app._on_main_frame_close(event)
        mock_shutdown.assert_called_once()
        event.Skip.assert_called_once()

    def test_shutdown_unbinds_timer_and_is_idempotent(self) -> None:
        """Repeated shutdown should not double-stop resources or leave timer callbacks bound."""
        app = Application(settings_manager=self.settings_manager, error_handler=self.error_handler)
        app.main_frame = MagicMock()
        app._playback_timer = MagicMock()
        app.playback_controller = MagicMock()
        app.frame_cache_video1 = MagicMock()
        app.frame_cache_video2 = MagicMock()
        app.decoder_video1 = MagicMock()
        app.decoder_video2 = MagicMock()

        app.shutdown()
        app.shutdown()

        app.main_frame.Unbind.assert_called_once()
        app.playback_controller.shutdown.assert_called_once()

    def test_settings_loading_on_startup(self) -> None:
        """Test settings loading on startup."""
        with patch("video_comparator.app.application.wx.App") as mock_app_class:
            mock_app = MagicMock()
            mock_app_class.return_value = mock_app
            app = Application(
                settings_manager=self.settings_manager,
                error_handler=self.error_handler,
            )
            mock_video_pane = MagicMock()
            with patch("video_comparator.app.application.VideoPane", return_value=mock_video_pane), patch(
                "video_comparator.app.application.LayoutManager"
            ), patch("video_comparator.app.application.TimelineController"), patch(
                "video_comparator.app.application.PlaybackController"
            ), patch(
                "video_comparator.app.application.ControlPanel"
            ), patch(
                "video_comparator.app.application.ShortcutManager"
            ), patch(
                "video_comparator.app.application.MainFrame"
            ), patch(
                "video_comparator.app.application.wx.Panel"
            ), patch.object(
                mock_video_pane, "Reparent"
            ):
                app.initialize()
                self.settings_manager.load.assert_called_once()

    def test_shortcuts_include_play_and_step_even_without_playback_controller(self) -> None:
        """Shortcut handlers should always be registered; handlers themselves no-op until controller exists."""
        app = Application(settings_manager=self.settings_manager, error_handler=self.error_handler)
        app.playback_controller = None
        app.timeline_controller = MagicMock()
        app.layout_manager = MagicMock()
        app.video_pane1 = MagicMock()
        app.video_pane2 = MagicMock()

        with patch("video_comparator.app.application.ShortcutManager") as mock_shortcut_manager:
            app._create_shortcut_manager()

        self.assertTrue(mock_shortcut_manager.called)
        kwargs = mock_shortcut_manager.call_args.kwargs
        handlers = kwargs["command_handlers"]
        self.assertIn("play_pause", handlers)
        self.assertIn("play_pause_reverse", handlers)
        self.assertIn("step_forward", handlers)
        self.assertIn("step_backward", handlers)

    def test_error_handling_integration(self) -> None:
        """Test error handling integration."""
        with patch("video_comparator.app.application.wx.App") as mock_app_class:
            mock_app = MagicMock()
            mock_app_class.return_value = mock_app
            app = Application(
                settings_manager=self.settings_manager,
                error_handler=self.error_handler,
            )
            mock_video_pane = MagicMock()
            mock_main_frame = MagicMock()
            with patch("video_comparator.app.application.VideoPane", return_value=mock_video_pane), patch(
                "video_comparator.app.application.LayoutManager"
            ), patch("video_comparator.app.application.TimelineController"), patch(
                "video_comparator.app.application.PlaybackController"
            ), patch(
                "video_comparator.app.application.ControlPanel"
            ), patch(
                "video_comparator.app.application.ShortcutManager"
            ), patch(
                "video_comparator.app.application.MainFrame", return_value=mock_main_frame
            ), patch(
                "video_comparator.app.application.wx.Panel"
            ), patch.object(
                mock_video_pane, "Reparent"
            ):
                app.initialize()
                self.assertEqual(self.error_handler.parent_window, mock_main_frame)

    def test_initialization_never_creates_panel_without_parent(self) -> None:
        """Test that initialization never creates wx.Panel with None as parent (macOS requirement).

        This test exposes the bug where wx.Panel(None) is called, which causes
        an assertion error on macOS. The test verifies that all Panel creations
        have a valid parent (not None).
        """
        with patch("video_comparator.app.application.wx.App") as mock_app_class:
            mock_app = MagicMock()
            mock_app_class.return_value = mock_app
            app = Application(
                settings_manager=self.settings_manager,
                error_handler=self.error_handler,
            )

            panel_calls = []

            def track_panel_calls(*args, **kwargs):
                """Track all wx.Panel calls to verify parent is never None."""
                panel_calls.append((args, kwargs))
                if args and args[0] is None:
                    raise AssertionError(
                        "wx.Panel was called with None as parent, which causes "
                        "assertion error on macOS. All panels must have a valid parent."
                    )
                return MagicMock()

            mock_video_pane = MagicMock()
            mock_control_panel_widget = MagicMock()
            mock_control_panel = MagicMock()
            mock_control_panel.get_panel.return_value = mock_control_panel_widget

            with patch("video_comparator.app.application.VideoPane", return_value=mock_video_pane), patch(
                "video_comparator.app.application.LayoutManager"
            ), patch("video_comparator.app.application.TimelineController"), patch(
                "video_comparator.app.application.PlaybackController"
            ), patch(
                "video_comparator.app.application.ControlPanel", return_value=mock_control_panel
            ), patch(
                "video_comparator.app.application.ShortcutManager"
            ), patch(
                "video_comparator.app.application.MainFrame"
            ), patch(
                "video_comparator.app.application.wx.Panel", side_effect=track_panel_calls
            ), patch.object(
                mock_video_pane, "Reparent"
            ), patch.object(
                mock_control_panel_widget, "Reparent"
            ):
                app.initialize()

            # Verify that if any Panel was created, it was never with None as parent
            for args, kwargs in panel_calls:
                if args:
                    self.assertIsNotNone(
                        args[0],
                        "wx.Panel was called with None as parent. " "On macOS, all windows must have a valid parent.",
                    )

    def test_on_sync_offset_changed_no_timeline_controller(self) -> None:
        """_on_sync_offset_changed is a no-op without a timeline controller."""
        app = Application(settings_manager=self.settings_manager, error_handler=self.error_handler)
        app.timeline_controller = None
        app._on_sync_offset_changed()

    def test_on_sync_offset_changed_requests_frames_when_not_playing(self) -> None:
        """When paused/stopped, sync offset change requests frames at current position."""
        app = Application(settings_manager=self.settings_manager, error_handler=self.error_handler)
        meta1 = VideoMetadata(
            file_path=Path("/a.mp4"),
            duration=10.0,
            fps=30.0,
            width=1920,
            height=1080,
            pixel_format="yuv420p",
            total_frames=300,
            time_base=0.001,
        )
        meta2 = VideoMetadata(
            file_path=Path("/b.mp4"),
            duration=10.0,
            fps=24.0,
            width=1920,
            height=1080,
            pixel_format="yuv420p",
            total_frames=240,
            time_base=0.001,
        )
        app.timeline_controller = TimelineController(meta1, meta2)
        mock_pc = MagicMock()
        mock_pc.state = PlaybackState.PAUSED
        app.playback_controller = mock_pc
        mock_cp = MagicMock()
        mock_cp.timeline_slider = MagicMock()
        app.control_panel = mock_cp

        app._on_sync_offset_changed()

        mock_cp.timeline_slider.update_range_after_sync_offset_change.assert_called_once()
        mock_pc.refresh_on_sync_offset_change.assert_called_once()

    def test_on_sync_offset_changed_skips_frame_request_when_playing(self) -> None:
        """When playing, sync offset change updates timeline UI but does not request frames immediately."""
        app = Application(settings_manager=self.settings_manager, error_handler=self.error_handler)
        meta1 = VideoMetadata(
            file_path=Path("/a.mp4"),
            duration=10.0,
            fps=30.0,
            width=1920,
            height=1080,
            pixel_format="yuv420p",
            total_frames=300,
            time_base=0.001,
        )
        meta2 = VideoMetadata(
            file_path=Path("/b.mp4"),
            duration=10.0,
            fps=24.0,
            width=1920,
            height=1080,
            pixel_format="yuv420p",
            total_frames=240,
            time_base=0.001,
        )
        app.timeline_controller = TimelineController(meta1, meta2)
        mock_pc = MagicMock()
        mock_pc.state = PlaybackState.PLAYING
        app.playback_controller = mock_pc
        mock_cp = MagicMock()
        mock_cp.timeline_slider = MagicMock()
        app.control_panel = mock_cp

        app._on_sync_offset_changed()

        mock_cp.timeline_slider.update_range_after_sync_offset_change.assert_called_once()
        mock_pc.deliver_current.assert_not_called()

    def test_handle_play_pause_unpause_uses_play_forward(self) -> None:
        """Space from paused/stopped uses play_forward(), not play(), so unpause is always forward."""
        app = Application(settings_manager=self.settings_manager, error_handler=self.error_handler)
        mock_pc = MagicMock()
        mock_pc.state = PlaybackState.PAUSED
        app.playback_controller = mock_pc
        app.control_panel = MagicMock()

        app._handle_play_pause()

        mock_pc.play_forward.assert_called_once()
        mock_pc.play.assert_not_called()

    def test_handle_play_pause_when_playing_pauses(self) -> None:
        app = Application(settings_manager=self.settings_manager, error_handler=self.error_handler)
        mock_pc = MagicMock()
        mock_pc.state = PlaybackState.PLAYING
        app.playback_controller = mock_pc
        app.control_panel = MagicMock()

        app._handle_play_pause()

        mock_pc.pause.assert_called_once()

    def test_handle_play_pause_reverse_when_paused_calls_play_reverse(self) -> None:
        app = Application(settings_manager=self.settings_manager, error_handler=self.error_handler)
        mock_pc = MagicMock()
        mock_pc.state = PlaybackState.PAUSED
        app.playback_controller = mock_pc
        app.control_panel = MagicMock()

        app._handle_play_pause_reverse()

        mock_pc.play_reverse.assert_called_once()

    def test_handle_play_pause_reverse_when_playing_forward_pauses(self) -> None:
        app = Application(settings_manager=self.settings_manager, error_handler=self.error_handler)
        mock_pc = MagicMock()
        mock_pc.state = PlaybackState.PLAYING
        mock_pc.playback_direction = PlaybackDirection.FORWARD
        app.playback_controller = mock_pc
        app.control_panel = MagicMock()

        app._handle_play_pause_reverse()

        mock_pc.pause.assert_called_once()

    def test_handle_play_pause_reverse_when_playing_reverse_pauses(self) -> None:
        app = Application(settings_manager=self.settings_manager, error_handler=self.error_handler)
        mock_pc = MagicMock()
        mock_pc.state = PlaybackState.PLAYING
        mock_pc.playback_direction = PlaybackDirection.REVERSE
        app.playback_controller = mock_pc
        app.control_panel = MagicMock()

        app._handle_play_pause_reverse()

        mock_pc.pause.assert_called_once()

    def test_seek_timeline_seconds_updates_position_and_requests_frames(self) -> None:
        app = Application(settings_manager=self.settings_manager, error_handler=self.error_handler)
        meta1 = VideoMetadata(
            file_path=Path("/a.mp4"),
            duration=30.0,
            fps=30.0,
            width=1920,
            height=1080,
            pixel_format="yuv420p",
            total_frames=900,
            time_base=0.001,
        )
        meta2 = VideoMetadata(
            file_path=Path("/b.mp4"),
            duration=30.0,
            fps=30.0,
            width=1920,
            height=1080,
            pixel_format="yuv420p",
            total_frames=900,
            time_base=0.001,
        )
        app.timeline_controller = TimelineController(meta1, meta2)
        app.timeline_controller.set_position(15.0)
        mock_pc = MagicMock()
        app.playback_controller = mock_pc
        mock_cp = MagicMock()
        mock_cp.timeline_slider = MagicMock()
        app.control_panel = mock_cp

        app._seek_timeline_seconds(-10.0)

        self.assertAlmostEqual(app.timeline_controller.current_position, 5.0)
        mock_cp.timeline_slider.update_position.assert_called_once()
        mock_pc.deliver_current.assert_called_once()

    def test_keyboard_step_forward_updates_timeline_label_position(self) -> None:
        app = Application(settings_manager=self.settings_manager, error_handler=self.error_handler)
        app.playback_controller = MagicMock()
        mock_cp = MagicMock()
        mock_cp.timeline_slider = MagicMock()
        app.control_panel = mock_cp

        app._handle_step_forward()

        app.playback_controller.frame_step_forward.assert_called_once()
        mock_cp.timeline_slider.update_position.assert_called_once()

    def test_keyboard_step_backward_updates_timeline_label_position(self) -> None:
        app = Application(settings_manager=self.settings_manager, error_handler=self.error_handler)
        app.playback_controller = MagicMock()
        mock_cp = MagicMock()
        mock_cp.timeline_slider = MagicMock()
        app.control_panel = mock_cp

        app._handle_step_backward()

        app.playback_controller.frame_step_backward.assert_called_once()
        mock_cp.timeline_slider.update_position.assert_called_once()

    def test_sync_nudge_forward_ignored_when_sync_slider_disabled(self) -> None:
        app = Application(settings_manager=self.settings_manager, error_handler=self.error_handler)
        meta1 = VideoMetadata(
            file_path=Path("/a.mp4"),
            duration=10.0,
            fps=30.0,
            width=1920,
            height=1080,
            pixel_format="yuv420p",
            total_frames=300,
            time_base=0.001,
        )
        meta2 = VideoMetadata(
            file_path=Path("/b.mp4"),
            duration=10.0,
            fps=30.0,
            width=1920,
            height=1080,
            pixel_format="yuv420p",
            total_frames=300,
            time_base=0.001,
        )
        app.timeline_controller = TimelineController(meta1, meta2)
        mock_cp = MagicMock()
        mock_cp.sync_controls.offset_slider.IsEnabled.return_value = False
        app.control_panel = mock_cp
        off0 = app.timeline_controller.sync_offset_frames

        app._handle_sync_nudge_forward()

        self.assertEqual(app.timeline_controller.sync_offset_frames, off0)

    def test_dropped_path_rejects_bad_extension(self) -> None:
        """Drag-drop handler does not load files with non-video extensions."""
        app = Application(settings_manager=self.settings_manager, error_handler=self.error_handler)
        app.media_loader = MagicMock()
        app.media_loader.is_plausible_video_path.return_value = False
        app._handle_dropped_path_for_slot(1, Path("/tmp/x.txt"))
        app.media_loader.load_video_file_from_path.assert_not_called()
        self.error_handler.handle_error.assert_called_once()
        err = self.error_handler.handle_error.call_args[0][0]
        self.assertIsInstance(err, ValueError)

    def test_dropped_path_applies_loaded_video_like_open_menu(self) -> None:
        """Successful drop uses the same apply path as File → Open."""
        app = Application(settings_manager=self.settings_manager, error_handler=self.error_handler)
        meta = VideoMetadata(
            file_path=Path("/v.mp4"),
            duration=1.0,
            fps=30.0,
            width=640,
            height=480,
            pixel_format="yuv420p",
            total_frames=30,
            time_base=0.001,
        )
        app.media_loader = MagicMock()
        app.media_loader.is_plausible_video_path.return_value = True
        app.media_loader.load_video_file_from_path.return_value = meta
        with patch.object(app, "_apply_loaded_video") as mock_apply:
            app._handle_dropped_path_for_slot(2, Path("/v.mp4"))
        mock_apply.assert_called_once_with(2, meta)
        app.media_loader.load_video_file_from_path.assert_called_once_with(Path("/v.mp4"))

    def test_dropped_path_invalid_slot_is_noop(self) -> None:
        """Unknown slot does not touch the media loader."""
        app = Application(settings_manager=self.settings_manager, error_handler=self.error_handler)
        app.media_loader = MagicMock()
        app._handle_dropped_path_for_slot(99, Path("/v.mp4"))
        app.media_loader.is_plausible_video_path.assert_not_called()

    def test_initialize_wires_drop_handlers_on_video_panes(self) -> None:
        """Startup registers file-drop callbacks and tooltips on each pane."""
        with patch("video_comparator.app.application.wx.App") as mock_app_class:
            mock_app = MagicMock()
            mock_app_class.return_value = mock_app
            app = Application(
                settings_manager=self.settings_manager,
                error_handler=self.error_handler,
            )
            mock_video_pane = MagicMock()
            with patch("video_comparator.app.application.VideoPane", return_value=mock_video_pane), patch(
                "video_comparator.app.application.LayoutManager"
            ), patch("video_comparator.app.application.TimelineController"), patch(
                "video_comparator.app.application.PlaybackController"
            ), patch(
                "video_comparator.app.application.ControlPanel"
            ), patch(
                "video_comparator.app.application.ShortcutManager"
            ), patch(
                "video_comparator.app.application.MainFrame"
            ), patch(
                "video_comparator.app.application.wx.Panel"
            ), patch.object(
                mock_video_pane, "Reparent"
            ):
                app.initialize()
        self.assertEqual(mock_video_pane.set_on_files_dropped.call_count, 2)
        self.assertEqual(mock_video_pane.set_on_zoom_changed.call_count, 2)
        self.assertEqual(mock_video_pane.SetToolTip.call_count, 2)

    def test_handle_zoom_ui_update_refreshes_zoom_label(self) -> None:
        """Pane-driven zoom changes refresh the control panel zoom label."""
        app = Application(settings_manager=self.settings_manager, error_handler=self.error_handler)
        app.control_panel = MagicMock()
        app.control_panel.zoom_controls = MagicMock()

        app._handle_zoom_ui_update()

        app.control_panel.zoom_controls.update_zoom_display.assert_called_once()

    def test_apply_loaded_video_resets_zoom_on_both_panes_when_synchronized(self) -> None:
        """Loading into one pane resets zoom on both panes when zoom controls are synchronized."""
        app = Application(settings_manager=self.settings_manager, error_handler=self.error_handler)
        meta = VideoMetadata(
            file_path=Path("/a.mp4"),
            duration=1.0,
            fps=30.0,
            width=640,
            height=480,
            pixel_format="yuv420p",
            total_frames=30,
            time_base=1.0 / 30.0,
        )
        app.timeline_controller = MagicMock()
        app.frame_cache_video1 = MagicMock()
        app.frame_cache_video2 = MagicMock()
        app.decoder_video1 = None
        app.decoder_video2 = None
        mock_pane1 = MagicMock()
        mock_pane2 = MagicMock()
        app.video_pane1 = mock_pane1
        app.video_pane2 = mock_pane2
        mock_zc = MagicMock()
        mock_zc.synchronized = True
        app.control_panel = MagicMock()
        app.control_panel.timeline_slider = MagicMock()
        app.control_panel.zoom_controls = mock_zc
        app.main_frame = MagicMock()
        app.layout_manager = MagicMock()

        with patch("video_comparator.decode.video_decoder.VideoDecoder"), patch(
            "video_comparator.app.application.PlaybackController"
        ):
            app._apply_loaded_video(1, meta)

        mock_pane1.reset_zoom_pan.assert_called_once()
        mock_pane2.reset_zoom_pan.assert_called_once()
        mock_zc.update_zoom_display.assert_called()

    def test_apply_loaded_video_resets_zoom_loaded_pane_only_when_independent(self) -> None:
        """Independent zoom: only the pane that received the file gets reset_zoom_pan."""
        app = Application(settings_manager=self.settings_manager, error_handler=self.error_handler)
        meta = VideoMetadata(
            file_path=Path("/b.mp4"),
            duration=1.0,
            fps=30.0,
            width=640,
            height=480,
            pixel_format="yuv420p",
            total_frames=30,
            time_base=1.0 / 30.0,
        )
        app.timeline_controller = MagicMock()
        app.frame_cache_video1 = MagicMock()
        app.frame_cache_video2 = MagicMock()
        app.decoder_video1 = None
        app.decoder_video2 = None
        mock_pane1 = MagicMock()
        mock_pane2 = MagicMock()
        app.video_pane1 = mock_pane1
        app.video_pane2 = mock_pane2
        mock_zc = MagicMock()
        mock_zc.synchronized = False
        app.control_panel = MagicMock()
        app.control_panel.timeline_slider = MagicMock()
        app.control_panel.zoom_controls = mock_zc
        app.main_frame = MagicMock()
        app.layout_manager = MagicMock()

        with patch("video_comparator.decode.video_decoder.VideoDecoder"), patch(
            "video_comparator.app.application.PlaybackController"
        ):
            app._apply_loaded_video(2, meta)

        mock_pane1.reset_zoom_pan.assert_not_called()
        mock_pane2.reset_zoom_pan.assert_called_once()
        mock_zc.update_zoom_display.assert_called()

    def test_handle_close_videos_resets_to_startup_state(self) -> None:
        """Close Videos restores blank panes with timeline/sync reset to zero."""
        app = Application(settings_manager=self.settings_manager, error_handler=self.error_handler)
        meta_loaded = VideoMetadata(
            file_path=Path("/loaded.mp4"),
            duration=5.0,
            fps=25.0,
            width=1280,
            height=720,
            pixel_format="yuv420p",
            total_frames=125,
            time_base=0.04,
        )
        app.metadata_video1 = meta_loaded
        app.metadata_video2 = meta_loaded
        app.timeline_controller = TimelineController(meta_loaded, meta_loaded)
        app.timeline_controller.set_sync_offset(12)
        app.timeline_controller.set_position(1.0)

        app.playback_controller = MagicMock()
        app.decoder_video1 = MagicMock()
        app.decoder_video2 = MagicMock()
        app.frame_cache_video1 = MagicMock()
        app.frame_cache_video2 = MagicMock()
        app.video_pane1 = MagicMock()
        app.video_pane2 = MagicMock()
        app.control_panel = MagicMock()
        app.control_panel.timeline_slider = MagicMock()
        app.control_panel.sync_controls = MagicMock()
        app.control_panel.zoom_controls = MagicMock()

        app._handle_close_videos()

        self.assertEqual(app.timeline_controller.current_position, 0.0)
        self.assertEqual(app.timeline_controller.sync_offset_frames, 0)
        self.assertIsNone(app.playback_controller)
        app.video_pane1.set_metadata.assert_called_once_with(None)
        app.video_pane2.set_metadata.assert_called_once_with(None)
        app.video_pane1.set_frame.assert_called_once_with(None)
        app.video_pane2.set_frame.assert_called_once_with(None)
        app.control_panel.update_load_state.assert_called_once_with(False, False)
        app.control_panel.sync_controls.update_offset.assert_called_once()
        app.control_panel.timeline_slider.update_range.assert_called_once()

    def test_startup_with_one_positional_video_calls_pane1_load_path(self) -> None:
        """CLI startup with one video loads slot 1."""
        app = Application(
            settings_manager=self.settings_manager,
            error_handler=self.error_handler,
            initial_video_paths=[Path("/video1.mp4")],
        )
        app.timeline_controller = MagicMock()
        app.control_panel = MagicMock()
        with patch.object(app, "_load_video_path_for_slot") as mock_load:
            with patch.object(app, "_apply_initial_sync_offset"):
                app._load_initial_videos()
        mock_load.assert_called_once_with(1, Path("/video1.mp4"))

    def test_startup_with_two_positional_videos_loads_in_argument_order(self) -> None:
        """CLI startup with two videos loads pane 1 then pane 2."""
        app = Application(
            settings_manager=self.settings_manager,
            error_handler=self.error_handler,
            initial_video_paths=[Path("/video1.mp4"), Path("/video2.mp4")],
        )
        app.timeline_controller = MagicMock()
        app.control_panel = MagicMock()
        with patch.object(app, "_load_video_path_for_slot") as mock_load:
            with patch.object(app, "_apply_initial_sync_offset"):
                app._load_initial_videos()
        self.assertEqual(
            mock_load.call_args_list,
            [
                unittest.mock.call(1, Path("/video1.mp4")),
                unittest.mock.call(2, Path("/video2.mp4")),
            ],
        )

    def test_startup_with_two_videos_and_offset_applies_sync_offset_and_updates_ui(self) -> None:
        """CLI startup applies offset to controller and sync controls before interaction."""
        app = Application(
            settings_manager=self.settings_manager,
            error_handler=self.error_handler,
            initial_video_paths=[Path("/video1.mp4"), Path("/video2.mp4")],
            initial_sync_offset_frames=-12,
        )
        app.timeline_controller = MagicMock()
        app.control_panel = MagicMock()
        app.control_panel.sync_controls = MagicMock()
        with patch.object(app, "_on_sync_offset_changed") as mock_sync_changed:
            app._apply_initial_sync_offset()
        app.timeline_controller.set_sync_offset.assert_called_once_with(-12)
        app.control_panel.sync_controls.update_offset.assert_called_once()
        mock_sync_changed.assert_called_once()

    def test_playback_timer_resets_tick_baseline_when_not_playing(self) -> None:
        """Paused/stopped timer ticks clear stale baseline to prevent resume jumps."""
        app = Application(settings_manager=self.settings_manager, error_handler=self.error_handler)
        app.playback_controller = MagicMock()
        app.playback_controller.state = PlaybackState.PAUSED
        app._last_tick_time = 123.0

        app._on_playback_timer(MagicMock())

        self.assertEqual(app._last_tick_time, 0.0)
        app.playback_controller.tick.assert_not_called()

    def test_playback_timer_resume_skips_pause_elapsed_time(self) -> None:
        """After pause, first playing timer event establishes baseline without ticking."""
        app = Application(settings_manager=self.settings_manager, error_handler=self.error_handler)
        app.playback_controller = MagicMock()
        app.control_panel = None

        app.playback_controller.state = PlaybackState.PAUSED
        app._last_tick_time = 10.0
        app._on_playback_timer(MagicMock())

        app.playback_controller.state = PlaybackState.PLAYING
        with patch(
            "video_comparator.app.application.time.perf_counter",
            side_effect=[50.0, 50.0, 50.2, 50.2],
        ):
            app._on_playback_timer(MagicMock())
            app._on_playback_timer(MagicMock())

        app.playback_controller.tick.assert_called_once()
        delta = app.playback_controller.tick.call_args[0][0]
        self.assertAlmostEqual(delta, 0.2, places=6)

    def test_playback_timer_advances_timeline_only_via_tick(self) -> None:
        """PLAYING timer events call tick only; Application does not set timeline position."""
        app = Application(settings_manager=self.settings_manager, error_handler=self.error_handler)
        app.playback_controller = MagicMock()
        app.playback_controller.state = PlaybackState.PLAYING
        app.timeline_controller = MagicMock()
        app.timeline_controller.metadata_video1 = MagicMock(fps=30.0)
        app.control_panel = MagicMock()
        app.control_panel.timeline_slider = MagicMock()
        app._last_tick_time = 1.0
        with patch("video_comparator.app.application.time.perf_counter", side_effect=[2.0, 2.0, 2.0]):
            app._on_playback_timer(MagicMock())
        app.playback_controller.tick.assert_called_once()
        app.timeline_controller.set_position.assert_not_called()
        app.timeline_controller.set_master_position_ticks.assert_not_called()
        app.playback_controller.deliver_current.assert_not_called()

    def test_seek_timeline_seconds_updates_master_ticks(self) -> None:
        """Keyboard ±10 s seek clamps in tick space then requests frames."""
        meta = VideoMetadata(
            file_path=Path("/test/video.avi"),
            duration=10.0,
            fps=30.0,
            width=1920,
            height=1080,
            pixel_format="yuv420p",
            total_frames=300,
            time_base=0.001,
        )
        timeline = TimelineController(meta, meta)
        timeline.set_position(2.0)
        app = Application(settings_manager=self.settings_manager, error_handler=self.error_handler)
        app.timeline_controller = timeline
        app.playback_controller = MagicMock()
        app.control_panel = MagicMock()
        app.control_panel.timeline_slider = MagicMock()
        with patch.object(app, "_on_timeline_position_changed") as mock_frames:
            app._seek_timeline_seconds(10.0)
        self.assertEqual(timeline.get_master_position_ticks(), seconds_to_master_ticks(10.0))
        mock_frames.assert_called_once()


class TestApplicationBP8HappyPath(unittest.TestCase):
    """BP8 L4 happy path: scrub drag/release, seconds-only label wiring, overlay from package."""

    def setUp(self) -> None:
        self.settings_manager = MagicMock(spec=SettingsManager)
        self.error_handler = MagicMock(spec=ErrorHandler)
        self.error_handler.parent_window = None
        self.app = Application(
            settings_manager=self.settings_manager,
            error_handler=self.error_handler,
        )
        meta1 = VideoMetadata(
            file_path=Path("/a.mp4"),
            duration=10.0,
            fps=30.0,
            width=1920,
            height=1080,
            pixel_format="yuv420p",
            total_frames=300,
            time_base=0.001,
        )
        meta2 = VideoMetadata(
            file_path=Path("/b.mp4"),
            duration=10.0,
            fps=24.0,
            width=1920,
            height=1080,
            pixel_format="yuv420p",
            total_frames=240,
            time_base=0.001,
        )
        self.app.timeline_controller = TimelineController(meta1, meta2)
        self.app.timeline_controller.set_position(2.0)
        self.mock_pc = MagicMock()
        self.mock_pc.state = PlaybackState.PAUSED
        self.app.playback_controller = self.mock_pc
        self.app.control_panel = MagicMock()

    def test_scrub_drag_delivers_preview_at_target_pts(self) -> None:
        self.app._on_timeline_scrub_drag()
        self.mock_pc.deliver_at_targets.assert_called_once()
        args, _ = self.mock_pc.deliver_at_targets.call_args
        from video_comparator.playback.playback_controller import DeliveryMode

        self.assertIs(args[0], DeliveryMode.PREVIEW)

    def test_scrub_release_delivers_committed(self) -> None:
        self.app._on_timeline_scrub_release()
        self.mock_pc.deliver_current.assert_called_once()
        from video_comparator.playback.playback_controller import DeliveryMode

        self.assertIs(self.mock_pc.deliver_current.call_args[0][0], DeliveryMode.COMMITTED)

    def test_scrub_while_playing_pauses_and_resumes_direction(self) -> None:
        self.mock_pc.state = PlaybackState.PLAYING
        self.mock_pc.playback_direction = PlaybackDirection.REVERSE
        self.app._on_timeline_scrub_drag()
        self.mock_pc.pause.assert_called_once()
        self.app._on_timeline_scrub_release()
        self.mock_pc.play_reverse.assert_called_once()

    def test_on_frames_ready_uses_package_overlay_metadata(self) -> None:
        import numpy as np

        from video_comparator.cache.frame_result import FrameResult
        from video_comparator.common.types import FrameRequestStatus

        pane1 = MagicMock()
        pane2 = MagicMock()
        self.app.video_pane1 = pane1
        self.app.video_pane2 = pane2
        r1 = FrameResult(
            frame=np.zeros((2, 2, 3), dtype=np.uint8),
            status=FrameRequestStatus.SUCCESS,
            presentation_key=1000,
            resolved_presentation_time_seconds=1.0,
            presentation_ordinal=30,
        )
        r2 = FrameResult(
            frame=np.zeros((2, 2, 3), dtype=np.uint8),
            status=FrameRequestStatus.SUCCESS,
            presentation_key=2000,
            resolved_presentation_time_seconds=1.5,
            presentation_ordinal=36,
        )
        with patch("video_comparator.app.application.wx.CallAfter", side_effect=lambda fn, *a: fn(*a)):
            self.app._on_frames_ready(r1, r2, 1.0, 30, 1.5, 36)

        pane1.set_playback_info.assert_called_once_with(1.0, 30)
        pane2.set_playback_info.assert_called_once_with(1.5, 36)

    def test_scrub_drag_on_real_controller_uses_preview_not_committed(self) -> None:
        """End-to-end scrub drag hits cache preview path only (no committed / no prefill)."""
        from unittest.mock import MagicMock

        from tests.frame_cache_stubs import wire_frame_cache_playback_fetch
        from video_comparator.cache.frame_cache import FrameCache
        from video_comparator.decode.video_decoder import VideoDecoder
        from video_comparator.errors.error_handler import ErrorHandler
        from video_comparator.media.video_metadata import VideoMetadata
        from video_comparator.playback.playback_controller import PlaybackController

        meta1 = VideoMetadata(
            file_path=Path("/a.mp4"),
            duration=10.0,
            fps=30.0,
            width=1920,
            height=1080,
            pixel_format="yuv420p",
            total_frames=300,
            time_base=0.001,
        )
        meta2 = VideoMetadata(
            file_path=Path("/b.mp4"),
            duration=10.0,
            fps=24.0,
            width=1920,
            height=1080,
            pixel_format="yuv420p",
            total_frames=240,
            time_base=0.001,
        )
        timeline = TimelineController(meta1, meta2)
        timeline.set_position(2.0)
        decoder1 = MagicMock(spec=VideoDecoder)
        decoder1.metadata = meta1
        decoder2 = MagicMock(spec=VideoDecoder)
        decoder2.metadata = meta2
        cache1 = MagicMock(spec=FrameCache)
        cache2 = MagicMock(spec=FrameCache)
        wire_frame_cache_playback_fetch(cache1, cache2)
        controller = PlaybackController(
            timeline,
            decoder1,
            decoder2,
            cache1,
            cache2,
            MagicMock(spec=ErrorHandler),
        )
        controller.state = PlaybackState.PAUSED
        self.app.playback_controller = controller

        self.app._on_timeline_scrub_drag()

        cache1.request_preview.assert_called_once()
        cache1.request_committed.assert_not_called()
        cache1.start_background_prefetch.assert_not_called()


class TestApplicationAvi640StepGoalState(unittest.TestCase):
    """Goal state (L4): Application step dispatches real AVI stacks with monotonic overlay ordinals."""

    def setUp(self) -> None:
        from unittest.mock import MagicMock

        from tests.real_media_avi640 import avi640_metadata, require_avi640
        from video_comparator.cache.frame_cache import FrameCache
        from video_comparator.cache.frame_result import FrameResult
        from video_comparator.common.types import FrameRequestStatus
        from video_comparator.decode.video_decoder import VideoDecoder
        from video_comparator.errors.error_handler import ErrorHandler
        from video_comparator.playback.playback_controller import PlaybackController

        require_avi640(self)
        self.settings_manager = MagicMock(spec=SettingsManager)
        self.error_handler = MagicMock(spec=ErrorHandler)
        self.metadata = avi640_metadata()
        self.timeline_controller = TimelineController(self.metadata, self.metadata)
        self.decoder_video1 = VideoDecoder(self.metadata)
        self.decoder_video2 = VideoDecoder(self.metadata)
        self.frame_cache_video1 = FrameCache(max_memory_mb=100)
        self.frame_cache_video2 = FrameCache(max_memory_mb=100)
        self.deliveries: list[tuple[FrameResult, FrameResult]] = []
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
        from tests.real_media_avi640 import close_stack

        close_stack(self.decoder_video1, self.frame_cache_video1)
        close_stack(self.decoder_video2, self.frame_cache_video2)

    def test_execute_step_from_timeline_zero_monotonic_v1_keys_and_ordinals(self) -> None:
        from tests.real_media_avi640 import assert_values_non_decreasing
        from video_comparator.common.types import FrameRequestStatus

        self.playback_controller.deliver_current()
        self.assertTrue(self.deliveries)

        keys = [self.deliveries[0][0].presentation_key]
        ordinals = [self.deliveries[0][0].presentation_ordinal]
        for _ in range(12):
            result = self.application.execute_script_command("step 1")
            self.assertTrue(str(result).startswith("OK:"), msg=str(result))
            self.assertTrue(self.deliveries)
            r1, _ = self.deliveries[-1]
            self.assertEqual(r1.status, FrameRequestStatus.SUCCESS)
            keys.append(r1.presentation_key)
            ordinals.append(r1.presentation_ordinal)

        assert_values_non_decreasing(self, keys, label="presentation_key")
        assert_values_non_decreasing(self, ordinals, label="presentation_ordinal (pane Frame: N)")

    def test_stream_open_delivery_ordinal_is_low_presentation_rank(self) -> None:
        """REPL/load path at T=0 must not surface a stale high insert ordinal in the delivery package."""
        from video_comparator.common.types import FrameRequestStatus

        self.playback_controller.deliver_current()
        r1, _ = self.deliveries[-1]
        self.assertEqual(r1.status, FrameRequestStatus.SUCCESS)
        self.assertLess(
            r1.presentation_ordinal,
            16,
            msg="stream-open Frame: N should be a low presentation rank on identical CFR pair",
        )
