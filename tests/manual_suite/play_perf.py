"""Parse REPL ``VC_PLAY_PERF`` lines and diagnose playback delivery rate."""

from __future__ import annotations

import json
import re
import warnings
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Sequence, Tuple, Union, cast

from video_comparator.app.play_perf import VC_PLAY_PERF_PREFIX

PathLike = Union[str, Path]

# Gitignored failure artifacts (see .gitignore).
PLAY_PERF_REPORTS_DIR = Path(__file__).resolve().parent.parent / "play_perf_reports"

# Nominal CFR for ``file_example_AVI_640_800kB.avi`` (pair A / B baseline).
PAIR_A_NOMINAL_FPS = 29.97

# Default: each inter-delivery gap (after the first) must stay within this multiple of
# one nominal frame period (~33.4 ms at 29.97 fps → ~66.8 ms at 2×).
DEFAULT_MAX_INTERVAL_MULTIPLIER = 2.0

# Small slack for wx timer jitter (not "2 ms per frame" — that would imply 500 fps).
_INTERVAL_SLACK_SECONDS = 0.004


@dataclass(frozen=True)
class PlayDeliveryRateDiagnosis:
    """Result of analyzing ``VC_PLAY_PERF`` delivery events for one timed ``play``."""

    command: str
    nominal_fps: float
    max_interval_multiplier: float
    nominal_frame_period_ms: float
    max_allowed_interval_ms: float
    delivery_count: int
    interval_count: int
    wall_span_s: float
    effective_delivery_fps: float
    slow_intervals: Tuple[Tuple[int, float, float], ...]
    events: Tuple[Dict[str, Any], ...]

    @property
    def passed(self) -> bool:
        return not self.slow_intervals


def parse_play_perf_events(response: str) -> List[Dict[str, Any]]:
    """Extract the JSON event array from a REPL response (may be multiline)."""
    for line in response.splitlines():
        if line.startswith(VC_PLAY_PERF_PREFIX):
            return cast(List[Dict[str, Any]], json.loads(line[len(VC_PLAY_PERF_PREFIX) :]))
    raise ValueError(f"response missing {VC_PLAY_PERF_PREFIX!r} line")


def delivery_intervals_seconds(events: Sequence[Dict[str, Any]]) -> List[float]:
    """Return wall-clock gaps between successive ``delivery`` events (``t`` field)."""
    deliveries = [e for e in events if e.get("kind") == "delivery"]
    intervals: List[float] = []
    for index in range(1, len(deliveries)):
        intervals.append(float(deliveries[index]["t"]) - float(deliveries[index - 1]["t"]))
    return intervals


def max_allowed_delivery_interval_seconds(nominal_fps: float, max_interval_multiplier: float) -> float:
    """Upper bound for a gap between successive on-screen frame deliveries."""
    if nominal_fps <= 0:
        raise ValueError(f"nominal_fps must be > 0, got {nominal_fps}")
    if max_interval_multiplier <= 0:
        raise ValueError(f"max_interval_multiplier must be > 0, got {max_interval_multiplier}")
    return max_interval_multiplier / nominal_fps


def find_slow_delivery_intervals(
    events: Sequence[Dict[str, Any]],
    *,
    nominal_fps: float,
    max_interval_multiplier: float = DEFAULT_MAX_INTERVAL_MULTIPLIER,
    skip_first_interval: bool = True,
) -> List[Tuple[int, float, float]]:
    """Return ``(interval_index, interval_s, limit_s)`` for gaps over the allowed frame-period multiple."""
    limit = max_allowed_delivery_interval_seconds(nominal_fps, max_interval_multiplier)
    slow: List[Tuple[int, float, float]] = []
    for index, interval in enumerate(delivery_intervals_seconds(events)):
        if skip_first_interval and index == 0:
            continue
        if interval > limit + _INTERVAL_SLACK_SECONDS:
            slow.append((index, interval, limit))
    return slow


def diagnose_play_delivery_rate(
    response: str,
    *,
    nominal_fps: float = PAIR_A_NOMINAL_FPS,
    max_interval_multiplier: float = DEFAULT_MAX_INTERVAL_MULTIPLIER,
    command: str = "play",
    skip_first_interval: bool = True,
) -> PlayDeliveryRateDiagnosis:
    """Build a structured report from a completed ``play`` REPL response (requires ``VC_PLAY_PERF``)."""
    events = parse_play_perf_events(response)
    deliveries = [e for e in events if e.get("kind") == "delivery"]
    intervals = delivery_intervals_seconds(events)
    wall_span_s = 0.0
    if len(deliveries) >= 2:
        wall_span_s = float(deliveries[-1]["t"]) - float(deliveries[0]["t"])
    effective_fps = 0.0
    if wall_span_s > 0.0 and len(intervals) > 0:
        effective_fps = len(intervals) / wall_span_s

    frame_period_s = 1.0 / nominal_fps
    limit_s = max_allowed_delivery_interval_seconds(nominal_fps, max_interval_multiplier)
    slow = tuple(
        find_slow_delivery_intervals(
            events,
            nominal_fps=nominal_fps,
            max_interval_multiplier=max_interval_multiplier,
            skip_first_interval=skip_first_interval,
        )
    )
    return PlayDeliveryRateDiagnosis(
        command=command,
        nominal_fps=nominal_fps,
        max_interval_multiplier=max_interval_multiplier,
        nominal_frame_period_ms=frame_period_s * 1000.0,
        max_allowed_interval_ms=limit_s * 1000.0,
        delivery_count=len(deliveries),
        interval_count=len(intervals),
        wall_span_s=wall_span_s,
        effective_delivery_fps=effective_fps,
        slow_intervals=slow,
        events=tuple(events),
    )


def _sanitize_report_token(value: str) -> str:
    token = re.sub(r"[^A-Za-z0-9._-]+", "_", value.strip())
    return token or "unnamed"


def _media_tag_for_report(video1_path: PathLike, video2_path: PathLike) -> str:
    stem1 = _sanitize_report_token(Path(video1_path).stem)
    stem2 = _sanitize_report_token(Path(video2_path).stem)
    if stem1 == stem2:
        return stem1
    return f"{stem1}__{stem2}"


def play_perf_events_report_path(
    *,
    test_name: str,
    video1_path: PathLike,
    video2_path: PathLike,
    play_index: int = 0,
    report_dir: PathLike | None = None,
) -> Path:
    """Path for a ``VC_PLAY_PERF`` JSON dump (under ``tests/play_perf_reports/`` by default)."""
    directory = Path(report_dir) if report_dir is not None else PLAY_PERF_REPORTS_DIR
    safe_test = _sanitize_report_token(test_name)
    media = _media_tag_for_report(video1_path, video2_path)
    filename = f"{safe_test}__{media}__play{play_index}.json"
    return directory / filename


def write_play_perf_events_report(path: PathLike, events: Sequence[Dict[str, Any]]) -> Path:
    """Write perf events JSON; create parent directories. Returns the resolved path."""
    report_path = Path(path)
    report_path.parent.mkdir(parents=True, exist_ok=True)
    report_path.write_text(json.dumps(list(events), indent=2), encoding="utf-8")
    return report_path.resolve()


def format_play_delivery_rate_failure(
    diagnosis: PlayDeliveryRateDiagnosis,
    *,
    events_report_path: PathLike | None = None,
) -> str:
    """Human-readable explanation when playback did not keep nominal delivery rate."""
    lines = [
        (
            f"{diagnosis.command!r}: video failed to play at nominal "
            f"{diagnosis.nominal_fps:.3f} fps (effective delivery ~{diagnosis.effective_delivery_fps:.2f} fps "
            f"over {diagnosis.wall_span_s:.3f}s wall time, {diagnosis.delivery_count} pane updates)."
        ),
        (
            f"  Threshold: each inter-delivery gap after the first must be ≤ "
            f"{diagnosis.max_interval_multiplier:g}× frame period "
            f"({diagnosis.nominal_frame_period_ms:.2f} ms/frame → "
            f"{diagnosis.max_allowed_interval_ms:.1f} ms max gap, +{_INTERVAL_SLACK_SECONDS * 1000:.0f} ms slack)."
        ),
        f"  Violations: {len(diagnosis.slow_intervals)} of {diagnosis.interval_count} measured gap(s).",
    ]
    if diagnosis.slow_intervals:
        detail = ", ".join(
            f"#{i}={interval * 1000:.1f}ms (allowed {limit * 1000:.1f}ms, "
            f"{interval / (1.0 / diagnosis.nominal_fps):.1f}× frame period)"
            for i, interval, limit in diagnosis.slow_intervals
        )
        lines.append(f"  Slow gaps: {detail}")
    if events_report_path is not None:
        written = write_play_perf_events_report(events_report_path, diagnosis.events)
        lines.append(f"  VC_PLAY_PERF events written to {written}")
    return "\n".join(lines)


def assert_play_delivery_at_nominal_rate(
    response: str,
    *,
    nominal_fps: float = PAIR_A_NOMINAL_FPS,
    max_interval_multiplier: float = DEFAULT_MAX_INTERVAL_MULTIPLIER,
    command: str = "play",
    events_report_path: PathLike | None = None,
) -> PlayDeliveryRateDiagnosis:
    """Fail if wall-clock pane updates lag nominal framerate by more than ``max_interval_multiplier`` frame periods."""
    diagnosis = diagnose_play_delivery_rate(
        response,
        nominal_fps=nominal_fps,
        max_interval_multiplier=max_interval_multiplier,
        command=command,
    )
    if not diagnosis.passed:
        raise AssertionError(
            format_play_delivery_rate_failure(
                diagnosis,
                events_report_path=events_report_path,
            )
        )
    return diagnosis


def warn_if_play_delivery_below_nominal_rate(
    response: str,
    *,
    nominal_fps: float = PAIR_A_NOMINAL_FPS,
    max_interval_multiplier: float = DEFAULT_MAX_INTERVAL_MULTIPLIER,
    command: str = "play",
    events_report_path: PathLike | None = None,
) -> PlayDeliveryRateDiagnosis:
    """Record a delivery-rate diagnosis without failing (investigation / log-only mode)."""
    diagnosis = diagnose_play_delivery_rate(
        response,
        nominal_fps=nominal_fps,
        max_interval_multiplier=max_interval_multiplier,
        command=command,
    )
    if not diagnosis.passed:
        warnings.warn(
            format_play_delivery_rate_failure(
                diagnosis,
                events_report_path=events_report_path,
            ),
            stacklevel=2,
        )
    return diagnosis


# Backward-compatible alias for older imports.
assert_play_delivery_smooth = assert_play_delivery_at_nominal_rate
