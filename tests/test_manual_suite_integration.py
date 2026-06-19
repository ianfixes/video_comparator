"""GUI integration tests for playback/navigation (REPL-driven MT procedures).

Set ``RUN_GUI_INTEGRATION=1`` to run (requires display/wx and sample videos under tests/sample_data/).

Two suites share REPL harness code but separate concerns:

- **``TestManualSuiteSyncIntegration``** — descriptive ``test_*`` names; legacy **MT-00 … MT-16**
  IDs remain in docstrings. Lockstep ``info`` checkpoints only (not real-time FPS).
- **``TestManualSuitePlaybackRate``** — ``test_forward_play_delivery_at_nominal_fps_from_middle``.
"""

from __future__ import annotations

import os
import unittest
from pathlib import Path
from typing import List, Sequence, Tuple

from tests.manual_suite.expectations import InfoExpectation, VideoExpectation, _symmetric_panes
from tests.manual_suite.pair_a_pts_goldens import (
    PAIR_A_AVI_AFTER_MT09_NET_PTS,
    PAIR_A_AVI_AFTER_STEP_1_PTS,
    PAIR_A_AVI_AFTER_STEP_30_PTS,
)
from tests.manual_suite.play_perf import (
    DEFAULT_MAX_INTERVAL_MULTIPLIER,
    PAIR_A_NOMINAL_FPS,
    assert_play_delivery_at_nominal_rate,
    play_perf_events_report_path,
)
from tests.manual_suite.session import ReplIntegrationSession, ReplStepResult
from video_comparator.app.script_repl import ReplCommand

_V0 = VideoExpectation(frame=0, time_approx=0.0)
_START = _symmetric_panes(
    _V0,
    slider_ms_approx=0,
    offset_slider_frames=0,
    playback_state_in=("STOPPED",),
    label_contains="Frame 0 (V1), 0 (V2)",
)


def _gui_integration_enabled() -> bool:
    return os.environ.get("RUN_GUI_INTEGRATION", "").lower() in ("1", "true", "yes")


class _ManualSuiteIntegrationBase(unittest.TestCase):
    """Shared sample paths and REPL session helpers."""

    SAMPLE_DIR = Path(__file__).resolve().parent / "sample_data"

    @classmethod
    def _require_sample(cls, name: str) -> Path:
        path = cls.SAMPLE_DIR / name
        if not path.is_file():
            raise unittest.SkipTest(f"missing sample media: {path}")
        return path

    @classmethod
    def setUpClass(cls) -> None:
        for name in (
            "file_example_AVI_640_800kB.avi",
            "file_example_AVI_480_750kB.avi",
            "file_example_AVI_480_750kB_24fps_with_1s_black.mp4",
            "file_example_AVI_640_800kB_12fps_with_1s_black.mp4",
        ):
            cls._require_sample(name)

    def _pair_a(self) -> Tuple[Path, Path]:
        video = self._require_sample("file_example_AVI_640_800kB.avi")
        return video, video

    def _pair_b(self) -> Tuple[Path, Path]:
        video = self._require_sample("file_example_AVI_480_750kB.avi")
        return video, video

    def _pair_c(self) -> Tuple[Path, Path]:
        return (
            self._require_sample("file_example_AVI_480_750kB_24fps_with_1s_black.mp4"),
            self._require_sample("file_example_AVI_640_800kB_12fps_with_1s_black.mp4"),
        )

    def _run_repl_script(self, video1: Path, video2: Path, repl_lines: List[str]) -> List[ReplStepResult]:
        with ReplIntegrationSession(video1, video2) as session:
            return session.run_script(repl_lines)

    def _assert_no_repl_errors(self, results: Sequence) -> None:
        for step in results:
            if step.response.startswith("ERR:"):
                self.fail(f"REPL error on {step.command!r}: {step.response}")

    def run_sync_integration(
        self,
        video1: Path,
        video2: Path,
        repl_lines: List[str],
        checkpoints: Sequence[InfoExpectation],
    ) -> None:
        """Drive REPL script and assert ``info`` checkpoints (sync / controls / correctness)."""
        results = self._run_repl_script(video1, video2, repl_lines)
        self._assert_no_repl_errors(results)

        snapshots = [s for s in (r.info for r in results) if s is not None]
        self.assertEqual(
            len(snapshots),
            len(checkpoints),
            f"expected {len(checkpoints)} info checkpoints, got {len(snapshots)}",
        )

        prev = None
        for index, (expectation, snap) in enumerate(zip(checkpoints, snapshots)):
            label = f"checkpoint {index + 1}"
            expectation.check(snap, prev, label=label)
            prev = snap

    def run_playback_rate_integration(
        self,
        video1: Path,
        video2: Path,
        repl_lines: List[str],
        *,
        test_name: str | None = None,
        nominal_fps: float = PAIR_A_NOMINAL_FPS,
        max_interval_multiplier: float = DEFAULT_MAX_INTERVAL_MULTIPLIER,
    ) -> None:
        """Run REPL script; every ``play`` must deliver panes at nominal framerate (``VC_PLAY_PERF``)."""
        if test_name is None:
            test_name = self._testMethodName
        results = self._run_repl_script(video1, video2, repl_lines)
        self._assert_no_repl_errors(results)

        play_steps = [s for s in results if s.command.strip().lower().startswith("play ")]
        self.assertGreater(len(play_steps), 0, "script must include at least one play command")
        for play_index, step in enumerate(play_steps):
            events_report_path = play_perf_events_report_path(
                test_name=test_name,
                video1_path=video1,
                video2_path=video2,
                play_index=play_index,
            )
            assert_play_delivery_at_nominal_rate(
                step.response,
                nominal_fps=nominal_fps,
                max_interval_multiplier=max_interval_multiplier,
                command=step.command,
                events_report_path=events_report_path,
            )


@unittest.skip("requires-BP9")
@unittest.skipUnless(_gui_integration_enabled(), "set RUN_GUI_INTEGRATION=1 to run wx integration tests")
class TestManualSuiteSyncIntegration(_ManualSuiteIntegrationBase):
    """Synchronized decoding and control behaviour (not real-time FPS)."""

    def test_after_load_first_forward_step_advances_one_frame_not_prefetch_cursor(self) -> None:
        """MT-00 — After load, first forward step shows frame 1 not prefetch cursor (pair A).

        Load at frame 0; one forward step. Overlay must advance 0→1 (not frame 10 from
        decoder cursor ahead of UI after load prefill). Issue: implementation / Phase 4S.
        """
        video1, video2 = self._pair_a()
        repl_lines = [ReplCommand.INFO, ReplCommand.step(1), ReplCommand.INFO, ReplCommand.QUIT]
        self.run_sync_integration(
            video1,
            video2,
            repl_lines,
            (
                _START,
                InfoExpectation(
                    video1=VideoExpectation(frame=PAIR_A_AVI_AFTER_STEP_1_PTS, time_approx=0.033, frame_max=110),
                    video2=VideoExpectation(frame=PAIR_A_AVI_AFTER_STEP_1_PTS, time_approx=0.033),
                    slider_ms_approx=33,
                    label_contains=f"{PAIR_A_AVI_AFTER_STEP_1_PTS} (V1), {PAIR_A_AVI_AFTER_STEP_1_PTS} (V2)",
                ),
            ),
        )

    def test_forward_frame_step_from_start_both_panes_time_aligned_at_checkpoints(self) -> None:
        """MT-01 — Forward frame step from start (30 steps, pair A).

        T advances linearly; both panes +1 frame per step; V1/V2 times stay aligned.
        Issue 1 if video 2 time creeps ahead of video 1.
        """
        video1, video2 = self._pair_a()
        repl_lines = [ReplCommand.INFO, ReplCommand.step(30), ReplCommand.INFO, ReplCommand.QUIT]
        self.run_sync_integration(
            video1,
            video2,
            repl_lines,
            (
                _START,
                _symmetric_panes(
                    VideoExpectation(frame=PAIR_A_AVI_AFTER_STEP_30_PTS, time_approx=1.0),
                    slider_ms_approx=1000,
                    label_contains=f"Frame {PAIR_A_AVI_AFTER_STEP_30_PTS} (V1), {PAIR_A_AVI_AFTER_STEP_30_PTS} (V2)",
                ),
            ),
        )

    def test_backward_frame_step_returns_to_start_after_forward_batch(self) -> None:
        """MT-02 — Backward frame step (self-contained; pair A).

        step 30 forward then step -30 back to start; panes must move back, not slider-only.
        Issues 2, 3 if stuck or 39→39→41 index pattern.
        """
        video1, video2 = self._pair_a()
        repl_lines = [
            ReplCommand.INFO,
            ReplCommand.step(30),
            ReplCommand.INFO,
            ReplCommand.step(-30),
            ReplCommand.INFO,
            ReplCommand.QUIT,
        ]
        self.run_sync_integration(
            video1,
            video2,
            repl_lines,
            (_START, _symmetric_panes(VideoExpectation(frame=PAIR_A_AVI_AFTER_STEP_30_PTS, time_approx=1.0)), _START),
        )

    def test_seek_absolute_displays_middle_timeline_both_panes(self) -> None:
        """MT-03 — Timeline jump to middle (~5 s, pair A).

        seek-absolute 5.0: both panes show mid content (~frame 150), not blank at frame 0.
        """
        video1, video2 = self._pair_a()
        repl_lines = [ReplCommand.INFO, ReplCommand.seek_absolute(5.0), ReplCommand.INFO, ReplCommand.QUIT]
        self.run_sync_integration(
            video1,
            video2,
            repl_lines,
            (_START, _symmetric_panes(VideoExpectation(time_approx=5.0, frame=150), slider_ms_approx=5000)),
        )

    def test_forward_frame_step_from_middle_without_backward_flash(self) -> None:
        """MT-04 — Forward frame step from middle (10 steps, pair A).

        After mid seek, step 10: +1 frame/step; V2 follows T+Δ without backward flash.
        Issue 4 if V2 goes backward on first step then stalls.
        """
        video1, video2 = self._pair_a()
        repl_lines = [
            ReplCommand.INFO,
            ReplCommand.seek_absolute(5.0),
            ReplCommand.INFO,
            ReplCommand.step(10),
            ReplCommand.INFO,
            ReplCommand.QUIT,
        ]
        self.run_sync_integration(
            video1,
            video2,
            repl_lines,
            (
                _START,
                _symmetric_panes(VideoExpectation(frame=150, time_approx=5.0)),
                _symmetric_panes(VideoExpectation(frame=160, time_approx=5.333, time_tol=0.12), slider_ms_approx=5333),
            ),
        )

    def test_backward_frame_step_from_middle_returns_to_anchor(self) -> None:
        """MT-05 — Backward frame step from middle (10 steps, pair A).

        Mid → step 10 forward → step -10 back to mid anchor; slider and panes stay coupled.
        Issues 2, 4.
        """
        video1, video2 = self._pair_a()
        repl_lines = [
            ReplCommand.INFO,
            ReplCommand.seek_absolute(5.0),
            ReplCommand.INFO,
            ReplCommand.step(10),
            ReplCommand.INFO,
            ReplCommand.step(-10),
            ReplCommand.INFO,
            ReplCommand.QUIT,
        ]
        self.run_sync_integration(
            video1,
            video2,
            repl_lines,
            (
                _START,
                _symmetric_panes(VideoExpectation(frame=150, time_approx=5.0)),
                _symmetric_panes(VideoExpectation(frame=160, time_approx=5.333, time_tol=0.12)),
                _symmetric_panes(VideoExpectation(frame=150, time_approx=5.0)),
            ),
        )

    def test_forward_play_from_middle_reaches_end_timeline_position(self) -> None:
        """MT-06 — Forward play from middle (~5 s, pair A).

        seek 5 s then play 5 s: advance to ~10 s; monotonic times; auto-pause. Issue 5.
        Delivery framerate: ``TestManualSuitePlaybackRate.test_forward_play_delivery_at_nominal_fps_from_middle``.
        """
        video1, video2 = self._pair_a()
        repl_lines = [
            ReplCommand.INFO,
            ReplCommand.seek_absolute(5.0),
            ReplCommand.INFO,
            ReplCommand.play(5.0),
            ReplCommand.INFO,
            ReplCommand.QUIT,
        ]
        self.run_sync_integration(
            video1,
            video2,
            repl_lines,
            (
                _START,
                _symmetric_panes(VideoExpectation(time_approx=5.0, frame=150)),
                _symmetric_panes(
                    VideoExpectation(time_approx=10.0, frame=300, time_tol=0.2),
                    playback_state_in=("PAUSED", "STOPPED"),
                ),
            ),
        )

    def test_reverse_play_from_middle_returns_to_start(self) -> None:
        """MT-07 — Reverse play from middle (~5 s, pair A).

        seek 5 s then play -5 s: times decrease to ~0; clamp at start. Issue 5.
        """
        video1, video2 = self._pair_a()
        repl_lines = [
            ReplCommand.INFO,
            ReplCommand.seek_absolute(5.0),
            ReplCommand.INFO,
            ReplCommand.play(-5.0),
            ReplCommand.INFO,
            ReplCommand.QUIT,
        ]
        self.run_sync_integration(
            video1,
            video2,
            repl_lines,
            (
                _START,
                _symmetric_panes(VideoExpectation(time_approx=5.0)),
                InfoExpectation(
                    video1=VideoExpectation(time_approx=0.0, frame_max=5, time_tol=0.15),
                    video2=VideoExpectation(time_approx=0.0, time_tol=0.15),
                ),
            ),
        )

    def test_forward_play_from_start_reaches_five_second_position(self) -> None:
        """MT-08 — Forward play from beginning (~5 s, pair A).

        play 5 s from t=0: land near ~5 s / frame ~150. Issue 5.
        """
        video1, video2 = self._pair_a()
        repl_lines = [ReplCommand.INFO, ReplCommand.play(5.0), ReplCommand.INFO, ReplCommand.QUIT]
        self.run_sync_integration(
            video1,
            video2,
            repl_lines,
            (
                _START,
                _symmetric_panes(
                    VideoExpectation(time_approx=5.0, frame=150, time_tol=0.15),
                    playback_state_in=("PAUSED", "STOPPED"),
                ),
            ),
        )

    def test_step_forward_backward_forward_maintains_frame_index_continuity(self) -> None:
        """MT-09 — Forward 30, backward 30, forward 5 (index continuity, pair A).

        Net +5 frames vs start; no duplicate index (e.g. 39→39→41). Issues 2, 3.
        """
        video1, video2 = self._pair_a()
        repl_lines = [
            ReplCommand.INFO,
            ReplCommand.step(30),
            ReplCommand.INFO,
            ReplCommand.step(-30),
            ReplCommand.INFO,
            ReplCommand.step(5),
            ReplCommand.INFO,
            ReplCommand.QUIT,
        ]
        self.run_sync_integration(
            video1,
            video2,
            repl_lines,
            (
                _symmetric_panes(VideoExpectation(frame=0)),
                _symmetric_panes(VideoExpectation(frame=PAIR_A_AVI_AFTER_STEP_30_PTS)),
                _symmetric_panes(VideoExpectation(frame=0, time_approx=0.0)),
                _symmetric_panes(
                    VideoExpectation(frame=PAIR_A_AVI_AFTER_MT09_NET_PTS, time_approx=0.167, time_tol=0.1)
                ),
            ),
        )

    def test_coarse_seek_plus_frame_step_interaction(self) -> None:
        """MT-10 — Coarse seek ±10 s then single step (pair A; ~30.6 s duration clamps seeks).

        Mid → +10 s seek → step 1 → -10 s seek → step -1; discontinuous path + step interaction.
        """
        video1, video2 = self._pair_a()
        repl_lines = [
            ReplCommand.INFO,
            ReplCommand.seek_absolute(5.0),
            ReplCommand.INFO,
            ReplCommand.seek_relative(10.0),
            ReplCommand.INFO,
            ReplCommand.step(1),
            ReplCommand.INFO,
            ReplCommand.seek_relative(-10.0),
            ReplCommand.INFO,
            ReplCommand.step(-1),
            ReplCommand.INFO,
            ReplCommand.QUIT,
        ]
        self.run_sync_integration(
            video1,
            video2,
            repl_lines,
            (
                _START,
                _symmetric_panes(VideoExpectation(time_approx=5.0)),
                _symmetric_panes(VideoExpectation(time_approx=15.0, time_tol=0.15)),
                InfoExpectation(video1=VideoExpectation(frame_delta_from_prev=1)),
                _symmetric_panes(VideoExpectation(time_approx=5.0, time_tol=0.15)),
                InfoExpectation(video1=VideoExpectation(frame_delta_from_prev=-1)),
            ),
        )

    def test_frame_step_after_timed_play_updates_both_panes(self) -> None:
        """MT-11 — Frame step while playing (pair A).

        play 1 s then step ±1: T advances one period; both panes update. Timer vs step race (5/6).
        """
        video1, video2 = self._pair_a()
        repl_lines = [
            ReplCommand.INFO,
            ReplCommand.play(1.0),
            ReplCommand.INFO,
            ReplCommand.step(1),
            ReplCommand.INFO,
            ReplCommand.step(-1),
            ReplCommand.INFO,
            ReplCommand.QUIT,
        ]
        self.run_sync_integration(
            video1,
            video2,
            repl_lines,
            (
                _START,
                _symmetric_panes(
                    VideoExpectation(time_approx=1.0, time_tol=0.15),
                    playback_state_in=("PAUSED", "STOPPED"),
                ),
                InfoExpectation(
                    video1=VideoExpectation(frame_delta_from_prev=1, time_min_delta_from_prev=0.02),
                ),
                InfoExpectation(video1=VideoExpectation(frame_delta_from_prev=-1)),
            ),
        )

    def test_sync_offset_absolute_then_forward_step(self) -> None:
        """MT-12 — Sync offset Δ=+5 then forward step (pair A).

        offset-absolute 5 then step 10: V2 reflects T+Δ, not time creep. Issue 1 vs Δ.
        """
        video1, video2 = self._pair_a()
        repl_lines = [
            ReplCommand.INFO,
            ReplCommand.offset_absolute(5),
            ReplCommand.INFO,
            ReplCommand.step(10),
            ReplCommand.INFO,
            ReplCommand.QUIT,
        ]
        self.run_sync_integration(
            video1,
            video2,
            repl_lines,
            (
                InfoExpectation(offset_slider_frames=0),
                InfoExpectation(offset_slider_frames=5, offset_label_contains="+5"),
                InfoExpectation(video1=VideoExpectation(frame=10)),
            ),
        )

    def test_play_scrub_play_handoff_without_frozen_pane(self) -> None:
        """MT-13 — Scrub during play surrogate (pair A).

        Mid → play 2 s → seek 3 s (scrub) → play 2 s: clean handoff; V2 not frozen. Issues 4, 5.
        """
        video1, video2 = self._pair_a()
        repl_lines = [
            ReplCommand.INFO,
            ReplCommand.seek_absolute(5.0),
            ReplCommand.INFO,
            ReplCommand.play(2.0),
            ReplCommand.INFO,
            ReplCommand.seek_absolute(3.0),
            ReplCommand.INFO,
            ReplCommand.play(2.0),
            ReplCommand.INFO,
            ReplCommand.QUIT,
        ]
        self.run_sync_integration(
            video1,
            video2,
            repl_lines,
            (
                _START,
                _symmetric_panes(VideoExpectation(time_approx=5.0)),
                _symmetric_panes(VideoExpectation(time_approx=7.0, time_tol=0.15)),
                _symmetric_panes(VideoExpectation(time_approx=3.0, time_tol=0.15)),
                _symmetric_panes(VideoExpectation(time_approx=5.0, time_tol=0.15)),
            ),
        )

    def test_play_direction_chain_forward_and_reverse(self) -> None:
        """MT-14 — Play direction chain (partial REPL; keyboard toggles manual).

        Mid → play forward/backward chain without panes stuck. Issue 5.
        """
        video1, video2 = self._pair_a()
        repl_lines = [
            ReplCommand.INFO,
            ReplCommand.seek_absolute(5.0),
            ReplCommand.INFO,
            ReplCommand.play(2.0),
            ReplCommand.INFO,
            ReplCommand.play(2.0),
            ReplCommand.INFO,
            ReplCommand.play(-2.0),
            ReplCommand.INFO,
            ReplCommand.QUIT,
        ]
        self.run_sync_integration(
            video1,
            video2,
            repl_lines,
            (
                _START,
                _symmetric_panes(VideoExpectation(time_approx=5.0)),
                _symmetric_panes(VideoExpectation(time_approx=7.0, time_tol=0.25)),
                InfoExpectation(video1=VideoExpectation(time_min_delta_from_prev=1.5, time_tol=0.25)),
                InfoExpectation(video1=VideoExpectation(time_max_delta_from_prev=-1.0, time_tol=0.35)),
            ),
        )

    def test_unlike_fps_pair_times_stay_locked_at_zero_offset(self) -> None:
        """MT-15 — Unlike-fps pair C (24 fps + 1 s black vs 12 fps + 1 s black).

        Three step-10 batches: times stay on T/T+Δ (within tolerance); frames may differ.
        Fails implicate unlike-fps scheduling if pair A startup/step tests pass.
        """
        video1, video2 = self._pair_c()
        repl_lines = [
            ReplCommand.INFO,
            ReplCommand.step(10),
            ReplCommand.INFO,
            ReplCommand.step(10),
            ReplCommand.INFO,
            ReplCommand.step(10),
            ReplCommand.INFO,
            ReplCommand.QUIT,
        ]
        self.run_sync_integration(
            video1,
            video2,
            repl_lines,
            (
                _symmetric_panes(VideoExpectation(time_approx=0.0)),
                InfoExpectation(times_within=0.05),
                InfoExpectation(
                    video1=VideoExpectation(time_min=0.6, time_max=1.05),
                    times_within=0.08,
                ),
                InfoExpectation(
                    video1=VideoExpectation(time_min=1.25, time_max=2.05),
                    times_within=0.12,
                ),
            ),
        )

    def test_second_cfr_sample_first_step_advances_one_frame(self) -> None:
        """MT-16 — Second CFR control (pair B: 480 AVI ×2).

        Same pass criteria as MT-00: step 1 → Frame 1 (not 10); 480×270 in Dimensions.
        """
        video1, video2 = self._pair_b()
        repl_lines = [ReplCommand.INFO, ReplCommand.step(1), ReplCommand.INFO, ReplCommand.QUIT]
        self.run_sync_integration(
            video1,
            video2,
            repl_lines,
            (
                _START,
                InfoExpectation(
                    video1=VideoExpectation(frame=1, time_approx=0.033, frame_max=10),
                    video2=VideoExpectation(frame=1, time_approx=0.033),
                ),
            ),
        )


@unittest.skip("requires-BP9")
@unittest.skipUnless(_gui_integration_enabled(), "set RUN_GUI_INTEGRATION=1 to run wx integration tests")
class TestManualSuitePlaybackRate(_ManualSuiteIntegrationBase):
    """Timed ``play`` must deliver pane updates fast enough for nominal CFR (pair A)."""

    def test_forward_play_delivery_at_nominal_fps_from_middle(self) -> None:
        """MT-PERF — Continuous forward play keeps wall-clock delivery near nominal fps.

        Procedure: seek to ~5 s, ``play 5.0`` (timeline seconds). Asserts ``VC_PLAY_PERF`` only:
        each inter-delivery gap ≤ 2× the 29.97 fps frame period. Does not check final frame index
        (see ``TestManualSuiteSyncIntegration.test_forward_play_from_middle_reaches_end_timeline_position``).
        """
        video1, video2 = self._pair_a()
        repl_lines = [
            ReplCommand.seek_absolute(5.0),
            ReplCommand.play(5.0),
            ReplCommand.QUIT,
        ]
        self.run_playback_rate_integration(video1, video2, repl_lines)
