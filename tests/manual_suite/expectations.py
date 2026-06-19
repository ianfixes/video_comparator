"""Checkpoint assertion types for manual-suite ``info`` snapshots."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Callable, Optional, Tuple

from tests.manual_suite.info_parser import InfoSnapshot, PaneSnapshot


@dataclass(frozen=True)
class VideoExpectation:
    """Expected pane fields (None = do not check)."""

    frame: Optional[int] = None
    frame_max: Optional[int] = None
    time_approx: Optional[float] = None
    time_min: Optional[float] = None
    time_max: Optional[float] = None
    time_tol: float = 0.08
    frame_delta_from_prev: Optional[int] = None
    frame_min_vs_prev: Optional[int] = None
    time_min_delta_from_prev: Optional[float] = None
    time_max_delta_from_prev: Optional[float] = None

    def check(
        self,
        pane: PaneSnapshot,
        prev: Optional[PaneSnapshot],
        *,
        video_label: str,
        fail: Callable[[str], None],
    ) -> None:
        if self.frame is not None:
            if pane.frame != self.frame:
                fail(f"{video_label} Frame expected {self.frame}, got {pane.frame}")
        if self.frame_max is not None and pane.frame is not None:
            if pane.frame >= self.frame_max:
                fail(f"{video_label} Frame expected < {self.frame_max}, got {pane.frame}")
        if self.time_approx is not None and pane.time_seconds is not None:
            if abs(pane.time_seconds - self.time_approx) > self.time_tol:
                fail(f"{video_label} Time expected ≈{self.time_approx}, got {pane.time_seconds}")
        if self.time_min is not None and pane.time_seconds is not None:
            if pane.time_seconds < self.time_min - self.time_tol:
                fail(f"{video_label} Time expected ≥{self.time_min}, got {pane.time_seconds}")
        if self.time_max is not None and pane.time_seconds is not None:
            if pane.time_seconds > self.time_max + self.time_tol:
                fail(f"{video_label} Time expected ≤{self.time_max}, got {pane.time_seconds}")
        if prev is not None and self.frame_delta_from_prev is not None:
            frame = pane.frame
            prev_frame = prev.frame
            if frame is None or prev_frame is None:
                fail("missing frame for delta check")
            assert frame is not None
            assert prev_frame is not None
            delta = frame - prev_frame
            if delta != self.frame_delta_from_prev:
                fail(f"{video_label} Frame delta expected {self.frame_delta_from_prev}, got {delta}")
        if prev is not None and self.frame_min_vs_prev is not None:
            frame = pane.frame
            prev_frame = prev.frame
            if frame is None or prev_frame is None:
                fail("missing frame for min-delta check")
            assert frame is not None
            assert prev_frame is not None
            if frame - prev_frame < self.frame_min_vs_prev:
                fail(
                    f"{video_label} Frame expected to advance by at least {self.frame_min_vs_prev} "
                    f"from {prev_frame}, got {frame}"
                )
        if prev is not None and self.time_min_delta_from_prev is not None:
            time_s = pane.time_seconds
            prev_time = prev.time_seconds
            if time_s is None or prev_time is None:
                fail("missing time for delta check")
            assert time_s is not None
            assert prev_time is not None
            if time_s - prev_time < self.time_min_delta_from_prev - self.time_tol:
                fail(
                    f"{video_label} Time expected to advance by ≥{self.time_min_delta_from_prev}s "
                    f"from {prev_time}, got {time_s}"
                )
        if prev is not None and self.time_max_delta_from_prev is not None:
            time_s = pane.time_seconds
            prev_time = prev.time_seconds
            if time_s is None or prev_time is None:
                fail("missing time for max-delta check")
            assert time_s is not None
            assert prev_time is not None
            if time_s - prev_time > self.time_max_delta_from_prev + self.time_tol:
                fail(
                    f"{video_label} Time expected to advance by ≤{self.time_max_delta_from_prev}s "
                    f"from {prev_time}, got {time_s}"
                )


_EMPTY_VIDEO = VideoExpectation()


@dataclass(frozen=True)
class InfoExpectation:
    """Expected ``info`` snapshot (per-pane + timeline/sync fields)."""

    video1: VideoExpectation = _EMPTY_VIDEO
    video2: VideoExpectation = _EMPTY_VIDEO
    times_within: Optional[float] = None
    slider_ms_approx: Optional[int] = None
    slider_ms_tol: int = 80
    offset_slider_frames: Optional[int] = None
    offset_label_contains: Optional[str] = None
    label_contains: Optional[str] = None
    playback_state_in: Optional[Tuple[str, ...]] = None

    def check(self, snap: InfoSnapshot, prev: Optional[InfoSnapshot] = None, *, label: str = "") -> None:
        prefix = f"{label}: " if label else ""

        def _fail(msg: str) -> None:
            raise AssertionError(f"{prefix}{msg}\n  got: {snap}")

        prev_v1 = prev.video1 if prev is not None else None
        prev_v2 = prev.video2 if prev is not None else None
        self.video1.check(snap.video1, prev_v1, video_label="video1", fail=_fail)
        self.video2.check(snap.video2, prev_v2, video_label="video2", fail=_fail)
        if self.times_within is not None:
            t1, t2 = snap.video1.time_seconds, snap.video2.time_seconds
            if t1 is None or t2 is None or abs(t1 - t2) > self.times_within:
                _fail(f"times expected within {self.times_within}s, got v1={t1} v2={t2}")
        if self.slider_ms_approx is not None and snap.timeline_slider_ms is not None:
            if abs(snap.timeline_slider_ms - self.slider_ms_approx) > self.slider_ms_tol:
                _fail(f"timeline_slider_ms expected ≈{self.slider_ms_approx}, got {snap.timeline_slider_ms}")
        if self.offset_slider_frames is not None:
            if snap.offset_slider_frames != self.offset_slider_frames:
                _fail(f"offset_slider_frames expected {self.offset_slider_frames}")
        if self.offset_label_contains and self.offset_label_contains not in snap.offset_label:
            _fail(f"offset_label expected to contain {self.offset_label_contains!r}")
        if self.label_contains and self.label_contains not in snap.timeline_label:
            _fail(f"timeline_label expected to contain {self.label_contains!r}")
        if self.playback_state_in is not None and snap.playback_state not in self.playback_state_in:
            _fail(f"playback_state expected one of {self.playback_state_in}, got {snap.playback_state}")


def _symmetric_panes(
    video: VideoExpectation,
    *,
    times_within: Optional[float] = None,
    slider_ms_approx: Optional[int] = None,
    slider_ms_tol: int = 80,
    offset_slider_frames: Optional[int] = None,
    offset_label_contains: Optional[str] = None,
    label_contains: Optional[str] = None,
    playback_state_in: Optional[Tuple[str, ...]] = None,
) -> InfoExpectation:
    """Build an expectation with the same ``VideoExpectation`` on both panes."""
    return InfoExpectation(
        video1=video,
        video2=video,
        times_within=times_within,
        slider_ms_approx=slider_ms_approx,
        slider_ms_tol=slider_ms_tol,
        offset_slider_frames=offset_slider_frames,
        offset_label_contains=offset_label_contains,
        label_contains=label_contains,
        playback_state_in=playback_state_in,
    )
