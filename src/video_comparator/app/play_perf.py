"""REPL timed-play performance events (raw samples for downstream analysis)."""

from __future__ import annotations

import json
import time
from typing import Any, Dict, List, Optional

VC_PLAY_PERF_PREFIX = "VC_PLAY_PERF "


class PlayPerfRecorder:
    """Accumulates raw timing events during a REPL ``play <seconds>`` session."""

    def __init__(self) -> None:
        self._active = False
        self._t0 = 0.0
        self._events: List[Dict[str, Any]] = []

    def is_active(self) -> bool:
        return self._active

    def start(self) -> None:
        self._active = True
        self._events = []
        self._t0 = time.perf_counter()

    def discard(self) -> None:
        self._active = False
        self._events = []

    def stop(self) -> List[Dict[str, Any]]:
        self._active = False
        return list(self._events)

    def _elapsed(self) -> float:
        return time.perf_counter() - self._t0

    def record_tick(
        self,
        *,
        wall_delta: float,
        handler_ms: float,
        advanced: bool,
        master_ticks: int,
    ) -> None:
        if not self._active:
            return
        self._events.append(
            {
                "kind": "tick",
                "t": round(self._elapsed(), 6),
                "wall_delta": round(wall_delta, 6),
                "handler_ms": round(handler_ms, 3),
                "advanced": advanced,
                "T_ticks": master_ticks,
            }
        )

    def record_delivery(
        self,
        *,
        frame_v1: int,
        frame_v2: int,
        time_v1: float,
        time_v2: float,
    ) -> None:
        if not self._active:
            return
        self._events.append(
            {
                "kind": "delivery",
                "t": round(self._elapsed(), 6),
                "frame_v1": frame_v1,
                "frame_v2": frame_v2,
                "time_v1": round(time_v1, 6),
                "time_v2": round(time_v2, 6),
            }
        )

    def record_discard(
        self,
        *,
        frame_v1: int,
        frame_v2: int,
        status_v1: str,
        status_v2: str,
    ) -> None:
        if not self._active:
            return
        self._events.append(
            {
                "kind": "discard",
                "t": round(self._elapsed(), 6),
                "frame_v1": frame_v1,
                "frame_v2": frame_v2,
                "status_v1": status_v1,
                "status_v2": status_v2,
            }
        )

    def format_line(self, events: Optional[List[Dict[str, Any]]] = None) -> str:
        payload = self._events if events is None else events
        return VC_PLAY_PERF_PREFIX + json.dumps(payload, separators=(",", ":"))
