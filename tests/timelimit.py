import signal
import threading
from types import FrameType, TracebackType
from typing import Optional, Type


class TimelimitReached(Exception):
    pass


class TimeoutThreaded:
    """
    This is more portable, but has more overhead.

    Context manager that sets a timeout using a thread.

    Pros:
      - Portable: Works on all platforms.
      - Can timeout subprocesses and child threads.
      - Can timeout deep C calls.
    """

    def __init__(self, seconds: float):
        self.seconds = seconds
        self._timer: Optional[threading.Timer] = None
        self._timeout_occurred = False

    def _timeout_handler(self) -> None:
        self._timeout_occurred = True
        raise TimeoutError(f"Operation exceeded the timeout of {self.seconds} seconds.")

    def __enter__(self) -> "TimeoutThreaded":
        self._timeout_occurred = False
        self._timer = threading.Timer(self.seconds, self._timeout_handler)
        self._timer.start()
        return self

    def __exit__(
        self,
        exc_type: Optional[Type[BaseException]],
        exc_value: Optional[BaseException],
        traceback: Optional[TracebackType],
    ) -> bool:
        if self._timer is None:
            raise RuntimeError("Timer not initialized")
        self._timer.cancel()
        if exc_type is TimeoutError:
            # Propagate the timeout exception
            return False
        # Suppress all other exceptions
        return not self._timeout_occurred


class TimeoutSignal:
    def __init__(self, seconds: int, error_message: Optional[str] = None):
        if error_message is None:
            error_message = "test timed out after {}s.".format(seconds)
        self.seconds = seconds
        self.error_message = error_message

    def handle_timeout(self, signum: int, frame: Optional["FrameType"]) -> None:
        raise TimelimitReached(self.error_message)

    def __enter__(self) -> "TimeoutSignal":
        signal.signal(signal.SIGALRM, self.handle_timeout)
        signal.alarm(self.seconds)
        return self

    def __exit__(
        self,
        exc_type: Optional[Type[BaseException]],
        exc_val: Optional[BaseException],
        exc_tb: Optional["TracebackType"],
    ) -> bool:
        signal.alarm(0)
        if exc_type is TimelimitReached:
            return False
        return True
