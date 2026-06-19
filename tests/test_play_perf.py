"""Unit tests for REPL play performance event parsing and smoothness checks."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from tests.manual_suite.info_parser import parse_info_response
from tests.manual_suite.play_perf import (
    assert_play_delivery_at_nominal_rate,
    delivery_intervals_seconds,
    diagnose_play_delivery_rate,
    find_slow_delivery_intervals,
    format_play_delivery_rate_failure,
    parse_play_perf_events,
    play_perf_events_report_path,
)
from video_comparator.app.play_perf import VC_PLAY_PERF_PREFIX


class TestPlayPerfParsing(unittest.TestCase):
    def test_info_parser_rejects_play_ok_with_perf(self) -> None:
        response = f"OK: intent_T=1.0 committed_f1=0 committed_f2=0 sync=0 state=PAUSED\n{VC_PLAY_PERF_PREFIX}[]"
        self.assertIsNone(parse_info_response(response))

    def test_parse_multiline_play_response(self) -> None:
        response = "\n".join(
            [
                "OK: intent_T=5.000 committed_f1=150 committed_f2=150 sync=0 state=PAUSED",
                f'{VC_PLAY_PERF_PREFIX}[{{"kind":"delivery","t":0.1}},{{"kind":"delivery","t":0.2}}]',
            ]
        )
        events = parse_play_perf_events(response)
        self.assertEqual(len(events), 2)
        self.assertEqual(events[0]["kind"], "delivery")

    def test_delivery_intervals(self) -> None:
        events = [
            {"kind": "delivery", "t": 0.0},
            {"kind": "delivery", "t": 0.05},
            {"kind": "delivery", "t": 0.12},
        ]
        intervals = delivery_intervals_seconds(events)
        self.assertEqual(len(intervals), 2)
        self.assertAlmostEqual(intervals[0], 0.05, places=5)
        self.assertAlmostEqual(intervals[1], 0.07, places=5)

    def test_find_slow_intervals(self) -> None:
        events = [
            {"kind": "delivery", "t": 0.0},
            {"kind": "delivery", "t": 0.02},
            {"kind": "delivery", "t": 0.1},
        ]
        slow = find_slow_delivery_intervals(events, nominal_fps=30.0, max_interval_multiplier=2.0)
        self.assertEqual(len(slow), 1)
        self.assertEqual(slow[0][0], 1)
        self.assertGreater(slow[0][1], 2.0 / 30.0)

    def test_assert_nominal_rate_passes(self) -> None:
        limit = 2.0 / 30.0
        events = [
            {"kind": "delivery", "t": 0.0},
            {"kind": "delivery", "t": limit * 0.5},
            {"kind": "delivery", "t": limit * 0.9},
        ]
        response = f"OK: done\n{VC_PLAY_PERF_PREFIX}{json.dumps(events, separators=(',', ':'))}"
        diagnosis = assert_play_delivery_at_nominal_rate(response, nominal_fps=30.0, max_interval_multiplier=2.0)
        self.assertTrue(diagnosis.passed)

    def test_assert_nominal_rate_fails_with_explicit_message(self) -> None:
        response = (
            f"OK: done\n{VC_PLAY_PERF_PREFIX}"
            '[{"kind":"delivery","t":0},{"kind":"delivery","t":0.02},{"kind":"delivery","t":0.5}]'
        )
        with self.assertRaises(AssertionError) as ctx:
            assert_play_delivery_at_nominal_rate(response, nominal_fps=30.0, max_interval_multiplier=2.0)
        message = str(ctx.exception)
        self.assertIn("failed to play at nominal", message)
        self.assertIn("30.000 fps", message)
        self.assertIn("effective delivery", message)
        self.assertIn("2× frame period", message)

    def test_format_failure_lists_violations(self) -> None:
        response = (
            f"OK: done\n{VC_PLAY_PERF_PREFIX}"
            '[{"kind":"delivery","t":0},{"kind":"delivery","t":0.02},{"kind":"delivery","t":0.5}]'
        )
        diagnosis = diagnose_play_delivery_rate(response, nominal_fps=30.0, max_interval_multiplier=2.0)
        text = format_play_delivery_rate_failure(diagnosis)
        self.assertIn("Violations: 1 of 2", text)
        self.assertIn("Slow gaps:", text)
        self.assertNotIn("VC_PLAY_PERF events=", text)

    def test_format_failure_writes_events_json(self) -> None:
        response = (
            f"OK: done\n{VC_PLAY_PERF_PREFIX}"
            '[{"kind":"delivery","t":0},{"kind":"delivery","t":0.02},{"kind":"delivery","t":0.5}]'
        )
        diagnosis = diagnose_play_delivery_rate(response, nominal_fps=30.0, max_interval_multiplier=2.0)
        with tempfile.TemporaryDirectory() as tmp:
            report_path = play_perf_events_report_path(
                test_name="test_format_failure_writes_events_json",
                video1_path="file_example_AVI_640_800kB.avi",
                video2_path="file_example_AVI_640_800kB.avi",
                report_dir=tmp,
            )
            text = format_play_delivery_rate_failure(
                diagnosis,
                events_report_path=report_path,
            )
            self.assertIn("VC_PLAY_PERF events written to", text)
            self.assertTrue(report_path.is_file())
            loaded = json.loads(report_path.read_text(encoding="utf-8"))
            self.assertEqual(loaded, list(diagnosis.events))

    def test_play_perf_events_report_path_names(self) -> None:
        path = play_perf_events_report_path(
            test_name="test_forward_play_delivery_at_nominal_fps_from_middle",
            video1_path=Path("/samples/file_example_AVI_640_800kB.avi"),
            video2_path=Path("/samples/file_example_AVI_480_750kB.avi"),
            play_index=1,
            report_dir="/tmp/reports",
        )
        self.assertEqual(
            path,
            Path(
                "/tmp/reports/"
                "test_forward_play_delivery_at_nominal_fps_from_middle__"
                "file_example_AVI_640_800kB__file_example_AVI_480_750kB__play1.json"
            ),
        )


class TestPlayPerfRecorder(unittest.TestCase):
    def test_format_line_prefix(self) -> None:
        from video_comparator.app.play_perf import PlayPerfRecorder

        recorder = PlayPerfRecorder()
        recorder.start()
        recorder.record_delivery(frame_v1=1, frame_v2=1, time_v1=0.033, time_v2=0.033)
        events = recorder.stop()
        line = recorder.format_line(events)
        self.assertTrue(line.startswith(VC_PLAY_PERF_PREFIX))
        self.assertIn('"kind":"delivery"', line)
