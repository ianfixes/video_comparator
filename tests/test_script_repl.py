"""Unit tests for script REPL parsing and Application command dispatch."""

import io
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from video_comparator.app.application import REPL_PLAY_PENDING, Application, ReplCommandResult
from video_comparator.app.script_repl import ReplParseError, ScriptRepl, parse_repl_line
from video_comparator.common.types import PlaybackState
from video_comparator.config.settings_manager import SettingsManager
from video_comparator.errors.error_handler import ErrorHandler
from video_comparator.media.video_metadata import VideoMetadata
from video_comparator.sync.timeline_controller import TimelineController


class TestReplParser(unittest.TestCase):
    """REPL line parser (no wx)."""

    def test_parse_step_integer(self) -> None:
        cmd = parse_repl_line("step 3")
        self.assertIsNotNone(cmd)
        assert cmd is not None
        self.assertEqual(cmd.name, "step")
        self.assertEqual(cmd.numeric_arg, 3)

    def test_parse_step_negative_integer(self) -> None:
        cmd = parse_repl_line("step -2")
        assert cmd is not None
        self.assertEqual(cmd.numeric_arg, -2)

    def test_parse_play_float(self) -> None:
        cmd = parse_repl_line("play 5.0")
        assert cmd is not None
        self.assertEqual(cmd.name, "play")
        self.assertEqual(cmd.numeric_arg, 5.0)

    def test_parse_play_negative_float(self) -> None:
        cmd = parse_repl_line("play -2.5")
        assert cmd is not None
        self.assertEqual(cmd.numeric_arg, -2.5)

    def test_parse_seek_relative_float(self) -> None:
        cmd = parse_repl_line("seek-relative 10.5")
        assert cmd is not None
        self.assertEqual(cmd.numeric_arg, 10.5)

    def test_parse_seek_absolute_float(self) -> None:
        cmd = parse_repl_line("seek-absolute 12.5")
        assert cmd is not None
        self.assertEqual(cmd.numeric_arg, 12.5)

    def test_parse_offset_commands_integer(self) -> None:
        rel = parse_repl_line("offset-relative -1")
        assert rel is not None
        self.assertEqual(rel.numeric_arg, -1)
        abs_cmd = parse_repl_line("offset-absolute 4")
        assert abs_cmd is not None
        self.assertEqual(abs_cmd.numeric_arg, 4)

    def test_parse_stop(self) -> None:
        cmd = parse_repl_line("stop")
        assert cmd is not None
        self.assertEqual(cmd.name, "stop")
        self.assertIsNone(cmd.numeric_arg)

    def test_parse_info(self) -> None:
        cmd = parse_repl_line("info")
        assert cmd is not None
        self.assertEqual(cmd.name, "info")
        self.assertIsNone(cmd.numeric_arg)

    def test_parse_quit(self) -> None:
        cmd = parse_repl_line("quit")
        assert cmd is not None
        self.assertEqual(cmd.name, "quit")

    def test_blank_and_comment_ignored(self) -> None:
        self.assertIsNone(parse_repl_line(""))
        self.assertIsNone(parse_repl_line("  "))
        self.assertIsNone(parse_repl_line("# MT-01"))

    def test_play_rejects_integer_only_syntax_as_float_ok(self) -> None:
        """Bare '5' is valid float for play."""
        cmd = parse_repl_line("play 5")
        assert cmd is not None
        self.assertEqual(cmd.numeric_arg, 5.0)

    def test_step_rejects_float(self) -> None:
        with self.assertRaises(ReplParseError):
            parse_repl_line("step 1.0")

    def test_play_rejects_non_numeric(self) -> None:
        with self.assertRaises(ReplParseError):
            parse_repl_line("play x")

    def test_unknown_command(self) -> None:
        with self.assertRaises(ReplParseError):
            parse_repl_line("jump 1")

    def test_missing_argument(self) -> None:
        with self.assertRaises(ReplParseError):
            parse_repl_line("step")


def _repl_text(result: ReplCommandResult) -> str:
    assert isinstance(result, str), result
    return result


class TestApplicationScriptCommands(unittest.TestCase):
    """Application.execute_script_command with mocked subsystems."""

    def setUp(self) -> None:
        self.settings_manager = MagicMock(spec=SettingsManager)
        self.error_handler = MagicMock(spec=ErrorHandler)
        self.application = Application(
            settings_manager=self.settings_manager,
            error_handler=self.error_handler,
        )
        self.metadata = VideoMetadata(
            file_path=Path("/test/video.avi"),
            duration=10.0,
            fps=30.0,
            width=640,
            height=360,
            pixel_format="yuv420p",
            total_frames=300,
            time_base=0.001,
        )
        self.timeline_controller = TimelineController(self.metadata, self.metadata)
        self.application.timeline_controller = self.timeline_controller
        self.application.metadata_video1 = self.metadata
        self.application.metadata_video2 = self.metadata
        self.application.decoder_video1 = MagicMock()
        self.application.decoder_video2 = MagicMock()
        self.application.decoder_video1._decode_cursor_presentation_key = 5000
        self.application.decoder_video1._decode_cursor_presentation_key = 100
        self.mock_cache1 = MagicMock()
        self.mock_cache2 = MagicMock()
        self.application.frame_cache_video1 = self.mock_cache1
        self.application.frame_cache_video2 = self.mock_cache2
        self.mock_playback = MagicMock()
        self.mock_playback.state = PlaybackState.STOPPED
        self.mock_playback.playback_speed = 1.0
        self.application.playback_controller = self.mock_playback
        self.application.control_panel = MagicMock()
        self.application.control_panel.sync_controls.offset_slider.IsEnabled.return_value = True
        self.application.control_panel.timeline_slider = MagicMock()

    def test_no_video_loaded_error(self) -> None:
        self.application.metadata_video1 = None
        self.application.metadata_video2 = None
        result = _repl_text(self.application.execute_script_command("step 1"))
        self.assertTrue(result.startswith("ERR: no video loaded"))

    def test_repl_step_forward_calls_handler(self) -> None:
        with patch.object(self.application, "_handle_step_forward") as mock_step:
            result = _repl_text(self.application.execute_script_command("step 2"))
        self.assertEqual(mock_step.call_count, 2)
        self.assertTrue(result.startswith("OK:"))

    def test_repl_play_signed_limit(self) -> None:
        result = self.application.execute_script_command("play -1.5")
        self.mock_playback.play.assert_called_once_with(limit_seconds=-1.5)
        self.assertIs(result, REPL_PLAY_PENDING)
        self.mock_playback.state = PlaybackState.PAUSED
        done = self.application.poll_repl_timed_play()
        assert done is not None
        self.assertTrue(done.startswith("OK:"))

    def test_repl_play_zero_rejected(self) -> None:
        result = _repl_text(self.application.execute_script_command("play 0.0"))
        self.assertTrue(result.startswith("ERR:"))

    def test_repl_stop_rewinds_and_refreshes_without_cache_invalidate(self) -> None:
        result = _repl_text(self.application.execute_script_command("stop"))
        self.mock_playback.stop.assert_called_once()
        self.mock_cache1.invalidate.assert_not_called()
        self.mock_cache2.invalidate.assert_not_called()
        self.mock_cache1.cancel_prefetch.assert_called_once()
        self.mock_cache2.cancel_prefetch.assert_called_once()
        self.assertTrue(result.startswith("OK:"))

    def test_repl_seek_absolute(self) -> None:
        with patch.object(self.application, "_on_timeline_scrub_release") as mock_release:
            result = _repl_text(self.application.execute_script_command("seek-absolute 2.5"))
        self.assertAlmostEqual(self.timeline_controller.current_position, 2.5, places=5)
        mock_release.assert_called_once()
        self.assertTrue(result.startswith("OK:"))

    def test_repl_offset_absolute(self) -> None:
        with patch.object(self.timeline_controller, "set_sync_offset") as mock_set:
            result = _repl_text(self.application.execute_script_command("offset-absolute 3"))
        mock_set.assert_called_once_with(3)
        self.assertTrue(result.startswith("OK:"))

    def test_repl_parse_error(self) -> None:
        result = _repl_text(self.application.execute_script_command("nope 1"))
        self.assertTrue(result.startswith("ERR:"))

    def test_repl_info_reports_overlays_and_sliders(self) -> None:
        self.application.metadata_video1 = None
        self.application.metadata_video2 = None
        mock_ts = MagicMock()
        mock_ts.slider.GetValue.return_value = 5000
        mock_ts.position_label.GetLabel.return_value = "00:00:05.000"
        mock_sync = MagicMock()
        mock_sync.offset_slider.GetValue.return_value = 3
        mock_sync.offset_label.GetLabel.return_value = "Offset: +3 frames"
        mock_panel = MagicMock()
        mock_panel.timeline_slider = mock_ts
        mock_panel.sync_controls = mock_sync
        self.application.control_panel = mock_panel
        mock_pane1 = MagicMock()
        mock_pane1.get_overlay_lines.return_value = ["File: a.avi", "Time: 1.0s / Frame: 10"]
        mock_pane2 = MagicMock()
        mock_pane2.get_overlay_lines.return_value = ["(no video loaded)"]
        self.application.video_pane1 = mock_pane1
        self.application.video_pane2 = mock_pane2

        result = _repl_text(self.application.execute_script_command("info"))

        self.assertTrue(result.startswith("OK:"))
        self.assertIn("timeline_slider_ms=5000", result)
        self.assertIn("offset_slider_frames=3", result)
        self.assertIn("File: a.avi", result)
        self.assertIn("(no video loaded)", result)

    def test_repl_quit_schedules_main_loop_exit(self) -> None:
        import wx

        mock_app = MagicMock()
        self.application.app = mock_app
        with patch.object(wx, "CallAfter", side_effect=lambda fn, *args, **kwargs: fn(*args, **kwargs)):
            result = _repl_text(self.application.execute_script_command("quit"))
        self.assertEqual(result, "OK: quitting")
        mock_app.ExitMainLoop.assert_called_once()

    def test_repl_play_defers_response_until_not_playing(self) -> None:
        self.mock_playback.state = PlaybackState.PLAYING
        result = self.application.execute_script_command("play 0.5")
        self.assertIs(result, REPL_PLAY_PENDING)
        self.mock_playback.play.assert_called_once_with(limit_seconds=0.5)
        self.assertIsNone(self.application.poll_repl_timed_play())
        self.mock_playback.state = PlaybackState.PAUSED
        done = self.application.poll_repl_timed_play()
        assert done is not None
        self.assertTrue(done.startswith("OK:"))

    def test_script_repl_queues_stdin_during_timed_play(self) -> None:
        import wx

        play_pending = {"active": False}

        app = MagicMock()
        app.main_frame = MagicMock(spec=wx.EvtHandler)
        app.is_repl_timed_play_pending.side_effect = lambda: play_pending["active"]

        def _execute(line: str) -> ReplCommandResult:
            if line == "play 1.0":
                play_pending["active"] = True
                return REPL_PLAY_PENDING
            return "OK: step done"

        def _poll() -> str:
            play_pending["active"] = False
            return "OK: intent_T=1.000 committed_f1=0 committed_f2=0 sync=0 state=PAUSED"

        app.execute_script_command.side_effect = _execute
        app.poll_repl_timed_play.side_effect = _poll

        repl = ScriptRepl(app, io.StringIO(""), poll_ms=50)
        repl._queue.put("play 1.0")
        repl._queue.put("step 1")

        with patch.object(wx, "Timer") as mock_timer_cls:
            mock_timer = MagicMock()
            mock_timer_cls.return_value = mock_timer
            repl.start()
            repl._on_timer(MagicMock())

        app.execute_script_command.assert_called_once_with("play 1.0")
        app.poll_repl_timed_play.assert_not_called()
        self.assertTrue(play_pending["active"])

        repl._on_timer(MagicMock())
        app.poll_repl_timed_play.assert_called_once()
        self.assertFalse(play_pending["active"])

        repl._on_timer(MagicMock())
        app.execute_script_command.assert_any_call("step 1")
        self.assertEqual(app.execute_script_command.call_count, 2)

    def test_repl_info_without_loaded_video(self) -> None:
        """info does not require loaded media."""
        self.application.metadata_video1 = None
        self.application.metadata_video2 = None
        self.application.control_panel = None
        self.application.video_pane1 = None
        self.application.video_pane2 = None
        result = _repl_text(self.application.execute_script_command("info"))
        self.assertTrue(result.startswith("OK:"))
        self.assertIn("(no control panel)", result)

    def test_first_forward_step_frame_not_prefetch_cursor(self) -> None:
        """One step → committed_f1=1 in summary, not prefetch-cursor jump to 10."""
        mock_pane1 = MagicMock()
        mock_pane1.get_committed_presentation_key.return_value = 1
        mock_pane2 = MagicMock()
        mock_pane2.get_committed_presentation_key.return_value = 1
        self.application.video_pane1 = mock_pane1
        self.application.video_pane2 = mock_pane2

        def _advance_one_frame() -> None:
            self.timeline_controller.set_position(0.033)

        with patch.object(self.application, "_handle_step_forward", side_effect=_advance_one_frame):
            result = _repl_text(self.application.execute_script_command("step 1"))

        self.assertIn("committed_f1=1", result)
        self.assertNotIn("committed_f1=10", result)

    def test_repl_status_summary_uses_committed_pane_frames(self) -> None:
        """One-line summary uses pane overlay indices, not CFR-at-T shims."""
        self.timeline_controller.set_position(0.033)
        mock_pane1 = MagicMock()
        mock_pane1.get_committed_presentation_key.return_value = 1
        mock_pane2 = MagicMock()
        mock_pane2.get_committed_presentation_key.return_value = 1
        self.application.video_pane1 = mock_pane1
        self.application.video_pane2 = mock_pane2

        summary = self.application._repl_status_summary()

        self.assertIn("intent_T=0.033", summary)
        self.assertIn("committed_f1=1", summary)
        self.assertIn("committed_f2=1", summary)
        mock_pane1.get_committed_presentation_key.assert_called()
        mock_pane2.get_committed_presentation_key.assert_called()

    def test_info_checkpoint_pane_times_from_committed_package(self) -> None:
        """Checkpoint: intent chrome from slider; pane Time/Frame from committed packages (**T** vs **T + Δ**)."""
        self.timeline_controller.set_position(1.0)
        self.timeline_controller.set_sync_offset(5)
        mock_ts = MagicMock()
        mock_ts.slider.GetValue.return_value = 1000
        mock_ts.position_label.GetLabel.return_value = "00:00:01.000"
        mock_panel = MagicMock()
        mock_panel.timeline_slider = mock_ts
        mock_panel.sync_controls.offset_slider.GetValue.return_value = 5
        mock_panel.sync_controls.offset_label.GetLabel.return_value = "Offset: +5 frames"
        self.application.control_panel = mock_panel
        mock_pane1 = MagicMock()
        mock_pane1.get_overlay_lines.return_value = ["Time: 1.000s / Frame: 30"]
        mock_pane2 = MagicMock()
        mock_pane2.get_overlay_lines.return_value = ["Time: 1.167s / Frame: 28"]
        self.application.video_pane1 = mock_pane1
        self.application.video_pane2 = mock_pane2

        result = _repl_text(self.application.execute_script_command("info"))

        self.assertIn("timeline_slider_ms=1000", result)
        self.assertIn("timeline_label='00:00:01.000'", result)
        self.assertNotIn("Frame 30 (V1)", result)
        self.assertIn("Time: 1.000s / Frame: 30", result)
        self.assertIn("Time: 1.167s / Frame: 28", result)

    def test_repl_seek_relative_committed_delivery(self) -> None:
        self.timeline_controller.set_position(5.0)
        with patch.object(self.application, "_seek_timeline_seconds") as mock_seek:
            result = _repl_text(self.application.execute_script_command("seek-relative -2.0"))
        mock_seek.assert_called_once_with(-2.0)
        self.assertTrue(result.startswith("OK:"))

    def test_repl_seek_absolute_uses_committed_scrub_release(self) -> None:
        with patch.object(self.application, "_on_timeline_scrub_release") as mock_release:
            result = _repl_text(self.application.execute_script_command("seek-absolute 2.5"))
        mock_release.assert_called_once()
        self.assertAlmostEqual(self.timeline_controller.current_position, 2.5, places=5)
        self.assertTrue(result.startswith("OK:"))

    def test_repl_seek_absolute_out_of_range_returns_err(self) -> None:
        result = _repl_text(self.application.execute_script_command("seek-absolute 99.0"))
        self.assertTrue(result.startswith("ERR:"))
        self.assertIn("out of range", result.lower())

    def test_repl_seek_absolute_negative_returns_err(self) -> None:
        result = _repl_text(self.application.execute_script_command("seek-absolute -1.0"))
        self.assertTrue(result.startswith("ERR:"))
