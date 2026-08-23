"""Interactive stdin REPL for driving the live wx application (automated manual QA).

Commands are processed on the GUI thread via a wx.Timer polling a stdin reader thread.
Timed ``play`` returns asynchronously: stdin keeps queuing until the play response is printed.

Normative command verbs, argument types, and response protocol: Architecture.md *Script REPL*,
Specification.md §14, CONTRIBUTING.md § Script REPL.

**Test authoring:** use ``ReplCommand`` constants and builders (``ReplCommand.step(1)``, etc.)
in ``tests/test_manual_suite_integration.py`` — not ad hoc strings. I/O markers and timeouts:
``tests/manual_suite/repl_io.py`` (``REPL_READY_MARKER``, ``INFO_DONE_PREFIX``, …).
"""

from __future__ import annotations

import queue
import threading
from dataclasses import dataclass
from typing import Optional, TextIO, Union

import wx

from video_comparator.app.application import REPL_PLAY_PENDING, Application, ReplPlayPending


class ReplCommand:
    """REPL line builders and command name constants (for parsers / tests)."""

    STOP = "stop"
    INFO = "info"
    QUIT = "quit"
    STEP = "step"
    PLAY = "play"
    SEEK_RELATIVE = "seek-relative"
    SEEK_ABSOLUTE = "seek-absolute"
    OFFSET_RELATIVE = "offset-relative"
    OFFSET_ABSOLUTE = "offset-absolute"

    @staticmethod
    def step(n: int) -> str:
        return f"step {n}"

    @staticmethod
    def play(seconds: float) -> str:
        return f"play {seconds}"

    @staticmethod
    def seek_relative(seconds: float) -> str:
        return f"seek-relative {seconds}"

    @staticmethod
    def seek_absolute(seconds: float) -> str:
        return f"seek-absolute {seconds}"

    @staticmethod
    def offset_relative(n: int) -> str:
        return f"offset-relative {n}"

    @staticmethod
    def offset_absolute(n: int) -> str:
        return f"offset-absolute {n}"


TIME_COMMANDS = frozenset({ReplCommand.PLAY, ReplCommand.SEEK_RELATIVE, ReplCommand.SEEK_ABSOLUTE})
FRAME_COMMANDS = frozenset({ReplCommand.STEP, ReplCommand.OFFSET_RELATIVE, ReplCommand.OFFSET_ABSOLUTE})
NO_ARG_COMMANDS = frozenset({ReplCommand.STOP, ReplCommand.INFO, ReplCommand.QUIT})
ALL_COMMANDS = TIME_COMMANDS | FRAME_COMMANDS | NO_ARG_COMMANDS


@dataclass(frozen=True)
class ParsedCommand:
    """One REPL verb with a single numeric argument (except ``stop``)."""

    name: str
    numeric_arg: Optional[Union[int, float]] = None


class ReplParseError(ValueError):
    """Invalid REPL input line."""


def parse_repl_line(line: str) -> Optional[ParsedCommand]:
    """Parse one non-empty, non-comment line into a command.

    Returns ``None`` for blank lines and ``#`` comments.
    """
    stripped = line.strip()
    if not stripped or stripped.startswith("#"):
        return None
    parts = stripped.split()
    if len(parts) == 1 and parts[0].lower() in NO_ARG_COMMANDS:
        return ParsedCommand(name=parts[0].lower())
    if len(parts) != 2:
        raise ReplParseError(f"expected '<command> <arg>' or 'stop'/'info'/'quit', got: {line!r}")
    name = parts[0].lower()
    if name not in ALL_COMMANDS:
        raise ReplParseError(f"unknown command {name!r}")
    arg_text = parts[1]
    if name in TIME_COMMANDS:
        try:
            numeric: Union[int, float] = float(arg_text)
        except ValueError as exc:
            raise ReplParseError(f"time command {name!r} requires a float argument") from exc
    else:
        try:
            numeric = int(arg_text)
        except ValueError as exc:
            raise ReplParseError(f"frame command {name!r} requires an integer argument") from exc
    return ParsedCommand(name=name, numeric_arg=numeric)


class ScriptRepl:
    """stdin REPL bridged to ``Application.execute_script_command`` on the main thread."""

    def __init__(self, application: Application, stdin: TextIO, *, poll_ms: int = 50) -> None:
        self._application = application
        self._stdin = stdin
        self._queue: queue.Queue[str] = queue.Queue()
        self._stdin_thread: Optional[threading.Thread] = None
        self._timer: Optional[wx.Timer] = None
        self._poll_ms = poll_ms

    def start(self) -> None:
        """Begin reading stdin and dispatching commands on the GUI thread."""
        if self._application.main_frame is None:
            raise RuntimeError("main_frame required before ScriptRepl.start()")
        self._timer = wx.Timer(self._application.main_frame)
        self._application.main_frame.Bind(wx.EVT_TIMER, self._on_timer, self._timer)
        self._timer.Start(self._poll_ms)
        self._stdin_thread = threading.Thread(target=self._read_stdin_loop, name="ScriptReplStdin", daemon=True)
        self._stdin_thread.start()
        print(
            "[repl] ready (commands: step play stop info quit offset-relative offset-absolute seek-relative seek-absolute)",
            flush=True,
        )

    def _read_stdin_loop(self) -> None:
        for line in self._stdin:
            self._queue.put(line.rstrip("\n"))

    def _on_timer(self, event: wx.TimerEvent) -> None:
        self._finish_pending_timed_play()
        self._dispatch_queued_commands()

    def _finish_pending_timed_play(self) -> None:
        if not self._application.is_repl_timed_play_pending():
            return
        response = self._application.poll_repl_timed_play()
        if response is None:
            return
        print(response, flush=True)

    def _dispatch_queued_commands(self) -> None:
        """Run queued stdin lines; pause while timed ``play`` is in progress."""
        if self._application.is_repl_timed_play_pending():
            return
        while True:
            try:
                line = self._queue.get_nowait()
            except queue.Empty:
                break
            try:
                outcome = self._application.execute_script_command(line)
            except Exception as exc:
                outcome = f"ERR: {exc}"
            if isinstance(outcome, ReplPlayPending):
                return
            print(outcome, flush=True)
            if outcome.startswith("OK: quitting"):
                if self._timer is not None:
                    self._timer.Stop()
                return
