"""Unit tests for REPL subprocess stdout collection (no GUI)."""

from __future__ import annotations

import io
import time
import unittest

from tests.manual_suite.repl_io import (
    INFO_DONE_PREFIX,
    PLAY_PERF_PREFIX,
    ReplIoTimeoutError,
    collect_repl_response,
    read_line_with_timeout,
    repl_command_io_timeout_seconds,
)
from video_comparator.app.play_perf import VC_PLAY_PERF_PREFIX


class TestReadLineWithTimeout(unittest.TestCase):
    def test_reads_available_line(self) -> None:
        stream = io.StringIO("OK: done\n")
        line = read_line_with_timeout(stream, 1.0)
        self.assertEqual(line, "OK: done")

    def test_timeout_when_readline_blocks(self) -> None:
        class _SlowStream:
            def readline(self) -> str:
                time.sleep(60)
                return "late\n"

        with self.assertRaises(ReplIoTimeoutError):
            read_line_with_timeout(_SlowStream(), 0.05)  # type: ignore[arg-type]


class TestReplCommandIoTimeout(unittest.TestCase):
    def test_play_scales_with_duration(self) -> None:
        self.assertEqual(repl_command_io_timeout_seconds("play 5.0", default=60.0), 60.0)
        self.assertEqual(repl_command_io_timeout_seconds("play 5.0", default=30.0), 56.0)
        self.assertEqual(repl_command_io_timeout_seconds("play -5", default=30.0), 56.0)

    def test_non_play_uses_default(self) -> None:
        self.assertEqual(repl_command_io_timeout_seconds("step 1", default=60.0), 60.0)


class TestCollectReplResponse(unittest.TestCase):
    def test_single_line_ok(self) -> None:
        stream = io.StringIO("OK: intent_T=1.000 committed_f1=10 committed_f2=10 sync=0 state=STOPPED\n")
        response = collect_repl_response(stream, "step 1", 1.0)
        self.assertEqual(
            response,
            "OK: intent_T=1.000 committed_f1=10 committed_f2=10 sync=0 state=STOPPED",
        )

    def test_play_ok_with_perf_line(self) -> None:
        perf = f'{VC_PLAY_PERF_PREFIX}[{{"kind":"delivery","t":0.033}}]\n'
        stream = io.StringIO("OK: intent_T=1.000 committed_f1=30 committed_f2=30 sync=0 state=PAUSED\n" + perf)
        response = collect_repl_response(stream, "play 1.0", 1.0)
        self.assertIn("OK: intent_T=1.000", response)
        self.assertIn(PLAY_PERF_PREFIX, response)

    def test_err_line(self) -> None:
        stream = io.StringIO("ERR: no video loaded\n")
        response = collect_repl_response(stream, "step 1", 1.0)
        self.assertEqual(response, "ERR: no video loaded")

    def test_multiline_info(self) -> None:
        block = "\n".join(
            [
                "OK:",
                "timeline_slider_ms=33",
                "timeline_label='00:00:00.033'",
                "offset_slider_frames=0",
                "offset_label='Offset: +0 frames'",
                "video1:",
                "  Time: 0.033s / Frame: 1",
                "video2:",
                "  Time: 0.033s / Frame: 1",
                f"{INFO_DONE_PREFIX}STOPPED",
                "",
            ]
        )
        stream = io.StringIO(block)
        response = collect_repl_response(stream, "info", 1.0)
        self.assertIn(INFO_DONE_PREFIX, response)
        self.assertIn("timeline_slider_ms=33", response)
