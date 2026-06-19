"""Subprocess REPL integration session (``video-comparator --repl`` over stdin/stdout)."""

from __future__ import annotations

import os
import subprocess
import sys
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import List, Optional, Sequence, TextIO, cast

from tests.manual_suite.info_parser import InfoSnapshot, parse_info_response
from tests.manual_suite.repl_io import (
    DEFAULT_IO_TIMEOUT_SECONDS,
    DEFAULT_LOAD_TIMEOUT_SECONDS,
    REPL_READY_MARKER,
    ReplIoTimeoutError,
    ReplProcessEndedError,
    collect_repl_response,
    repl_command_io_timeout_seconds,
    wait_for_stdout_marker,
)


@dataclass
class ReplStepResult:
    command: str
    response: str
    info: Optional[InfoSnapshot]


def _proc_exited(proc: subprocess.Popen[str]) -> bool:
    return proc.poll() is not None


def _videos_loaded(snapshot: InfoSnapshot) -> bool:
    return (
        snapshot.video1.time_seconds is not None
        and snapshot.video1.frame is not None
        and snapshot.video2.time_seconds is not None
        and snapshot.video2.frame is not None
    )


class ReplIntegrationSession:
    """Drive the live app via ``--repl`` in a child process (isolated from pytest)."""

    def __init__(
        self,
        video1: Path,
        video2: Path,
        *,
        sync_offset_frames: int = 0,
        io_timeout_seconds: float = DEFAULT_IO_TIMEOUT_SECONDS,
        load_timeout_seconds: float = DEFAULT_LOAD_TIMEOUT_SECONDS,
    ) -> None:
        self._video_paths = (video1.resolve(), video2.resolve())
        self._sync_offset_frames = sync_offset_frames
        self._io_timeout = io_timeout_seconds
        self._load_timeout = load_timeout_seconds
        self._proc: Optional[subprocess.Popen[str]] = None
        self._stdout: Optional[TextIO] = None
        self._stderr_lines: List[str] = []
        self._stderr_thread: Optional[threading.Thread] = None

    def __enter__(self) -> "ReplIntegrationSession":
        cmd = [
            sys.executable,
            "-m",
            "video_comparator",
            "--repl",
            str(self._video_paths[0]),
            str(self._video_paths[1]),
        ]
        if self._sync_offset_frames != 0:
            cmd.extend(["--offset", str(self._sync_offset_frames)])
        env = os.environ.copy()
        self._proc = subprocess.Popen(
            cmd,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            bufsize=1,
            env=env,
        )
        if self._proc.stdout is None or self._proc.stdin is None:
            raise RuntimeError("REPL subprocess missing stdin/stdout")
        self._stdout = cast(TextIO, self._proc.stdout)
        if self._proc.stderr is not None:
            self._stderr_thread = threading.Thread(
                target=self._drain_stderr,
                args=(self._proc.stderr,),
                name="ReplStderrDrain",
                daemon=True,
            )
            self._stderr_thread.start()
        proc = self._proc

        def _child_exited() -> bool:
            return proc is None or _proc_exited(proc)

        wait_for_stdout_marker(
            self._stdout,
            REPL_READY_MARKER,
            self._io_timeout,
            proc_ended=_child_exited,
        )
        self.wait_for_load(self._load_timeout)
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self._shutdown_child()

    def _drain_stderr(self, stream: TextIO) -> None:
        for line in stream:
            self._stderr_lines.append(line.rstrip("\n\r"))

    def _shutdown_child(self) -> None:
        proc = self._proc
        if proc is None:
            return
        try:
            if proc.poll() is None and proc.stdin is not None:
                try:
                    proc.stdin.write("quit\n")
                    proc.stdin.flush()
                except OSError:
                    pass
                try:
                    proc.wait(timeout=min(self._io_timeout, 3.0))
                except subprocess.TimeoutExpired:
                    proc.terminate()
                    try:
                        proc.wait(timeout=2.0)
                    except subprocess.TimeoutExpired:
                        proc.kill()
                        proc.wait(timeout=2.0)
        finally:
            self._proc = None
            self._stdout = None

    def _require_stdout(self) -> TextIO:
        if self._stdout is None or self._proc is None:
            raise RuntimeError("session not active")
        return self._stdout

    def _send_command(self, line: str) -> str:
        proc = self._proc
        if proc is None or proc.stdin is None:
            raise RuntimeError("session not active")
        if _proc_exited(proc):
            raise ReplProcessEndedError(
                f"REPL exited with code {proc.returncode} before command {line!r}; stderr: {self._stderr_tail()}"
            )
        proc.stdin.write(line.strip() + "\n")
        proc.stdin.flush()

        def _child_exited() -> bool:
            return _proc_exited(proc)

        timeout = repl_command_io_timeout_seconds(line, default=self._io_timeout)
        return collect_repl_response(
            self._require_stdout(),
            line,
            timeout,
            proc_ended=_child_exited,
        )

    def _stderr_tail(self, max_lines: int = 20) -> str:
        if not self._stderr_lines:
            return "(empty)"
        return "\n".join(self._stderr_lines[-max_lines:])

    def wait_for_load(self, timeout_seconds: float) -> None:
        """Poll ``info`` until both panes report overlay time/frame (bounded wait)."""
        deadline = time.monotonic() + timeout_seconds
        last_response = ""
        while time.monotonic() < deadline:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            response = self._send_command("info")
            last_response = response
            snapshot = parse_info_response(response)
            if snapshot is not None and _videos_loaded(snapshot):
                return
            time.sleep(min(0.25, remaining))
        raise ReplIoTimeoutError(f"videos not loaded within {timeout_seconds}s; last info:\n{last_response}")

    def run_script(self, lines: Sequence[str]) -> List[ReplStepResult]:
        results: List[ReplStepResult] = []
        for line in lines:
            stripped = line.strip()
            if not stripped or stripped.startswith("#"):
                continue
            response = self._send_command(stripped)
            info = parse_info_response(response)
            results.append(ReplStepResult(command=stripped, response=response, info=info))
            if response.startswith("ERR:"):
                break
            if response.startswith("OK: quitting"):
                break
        return results

    def info_snapshots(self, results: Sequence[ReplStepResult]) -> List[InfoSnapshot]:
        return [step.info for step in results if step.info is not None]
