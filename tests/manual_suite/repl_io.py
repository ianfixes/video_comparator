"""REPL subprocess stdout protocol helpers (line reads with hard timeouts)."""

from __future__ import annotations

import os
import queue
import threading
import time
from typing import Callable, List, Optional, TextIO

from video_comparator.app.play_perf import VC_PLAY_PERF_PREFIX

ProcEndedCheck = Optional[Callable[[], bool]]

REPL_READY_MARKER = "[repl] ready"
INFO_DONE_PREFIX = "playback_state="
PLAY_PERF_PREFIX = VC_PLAY_PERF_PREFIX

DEFAULT_IO_TIMEOUT_SECONDS = float(os.environ.get("REPL_IO_TIMEOUT", "60"))
DEFAULT_LOAD_TIMEOUT_SECONDS = float(os.environ.get("REPL_LOAD_TIMEOUT", "30"))


def repl_command_io_timeout_seconds(
    command: str,
    *,
    default: float = DEFAULT_IO_TIMEOUT_SECONDS,
) -> float:
    """Per-command stdout budget for REPL integration (seconds).

    Timed ``play`` must cover ``Application._repl_start_timed_play`` wall budget
    (``abs(seconds) / speed * 8 + 8`` at speed 1.0) plus decode slack.
    """
    parts = command.strip().lower().split()
    if len(parts) >= 2 and parts[0] == "play":
        try:
            play_seconds = abs(float(parts[1]))
        except ValueError:
            return default
        return max(default, play_seconds * 8.0 + 16.0)
    return default


class ReplIoTimeoutError(TimeoutError):
    """Timed out waiting for REPL stdout."""


class ReplProcessEndedError(RuntimeError):
    """REPL child exited while reading stdout."""


def read_line_with_timeout(stream: TextIO, timeout_seconds: float, *, proc_ended: ProcEndedCheck = None) -> str:
    """Read one newline-terminated line from ``stream``; raise if ``timeout_seconds`` elapses."""
    if timeout_seconds <= 0:
        raise ReplIoTimeoutError("timeout must be positive")
    line_queue: queue.Queue[Optional[str]] = queue.Queue(maxsize=1)

    def _reader() -> None:
        line_queue.put(stream.readline())

    thread = threading.Thread(target=_reader, name="ReplStdoutReader", daemon=True)
    thread.start()
    thread.join(timeout_seconds)
    if thread.is_alive():
        raise ReplIoTimeoutError(f"no stdout line within {timeout_seconds}s")
    try:
        raw = line_queue.get_nowait()
    except queue.Empty as exc:
        raise ReplIoTimeoutError(f"no stdout line within {timeout_seconds}s") from exc
    if raw is None:
        raise ReplIoTimeoutError(f"no stdout line within {timeout_seconds}s")
    if raw == "":
        if proc_ended is not None and proc_ended():
            raise ReplProcessEndedError("REPL process ended")
        return ""
    return raw.rstrip("\n\r")


def collect_repl_response(
    stream: TextIO,
    command: str,
    timeout_seconds: float,
    *,
    proc_ended: ProcEndedCheck = None,
) -> str:
    """Read one full REPL response (single-line OK/ERR or multiline ``info`` block)."""
    deadline = time.monotonic() + timeout_seconds
    first = read_line_with_timeout(
        stream,
        timeout_seconds,
        proc_ended=proc_ended,
    )
    lines: List[str] = [first]
    if first.startswith("ERR:"):
        return "\n".join(lines)
    if first.strip() == "OK:" or command.strip().lower() == "info":
        while time.monotonic() < deadline:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise ReplIoTimeoutError(f"incomplete info response within {timeout_seconds}s")
            line = read_line_with_timeout(
                stream,
                remaining,
                proc_ended=proc_ended,
            )
            lines.append(line)
            if line.startswith(INFO_DONE_PREFIX):
                return "\n".join(lines)
        raise ReplIoTimeoutError(f"info response missing {INFO_DONE_PREFIX!r} within {timeout_seconds}s")
    if first.startswith("OK:") and _command_is_play(command):
        perf_line = _read_optional_play_perf_line(stream, deadline, proc_ended=proc_ended)
        if perf_line is not None:
            lines.append(perf_line)
    return "\n".join(lines)


def _command_is_play(command: str) -> bool:
    parts = command.strip().lower().split()
    return len(parts) >= 1 and parts[0] == "play"


def _read_optional_play_perf_line(
    stream: TextIO,
    deadline: float,
    *,
    proc_ended: ProcEndedCheck = None,
) -> Optional[str]:
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        return None
    try:
        line = read_line_with_timeout(
            stream,
            min(remaining, 1.0),
            proc_ended=proc_ended,
        )
    except ReplIoTimeoutError:
        return None
    if line.startswith(PLAY_PERF_PREFIX):
        return line
    raise ReplIoTimeoutError(f"expected {PLAY_PERF_PREFIX!r} after play OK, got: {line!r}")


def wait_for_stdout_marker(
    stream: TextIO,
    marker: str,
    timeout_seconds: float,
    *,
    proc_ended: ProcEndedCheck = None,
) -> str:
    """Read lines until one contains ``marker`` (returns that line)."""
    deadline = time.monotonic() + timeout_seconds
    while time.monotonic() < deadline:
        remaining = deadline - time.monotonic()
        line = read_line_with_timeout(
            stream,
            remaining,
            proc_ended=proc_ended,
        )
        if marker in line:
            return line
    raise ReplIoTimeoutError(f"marker {marker!r} not seen within {timeout_seconds}s")
