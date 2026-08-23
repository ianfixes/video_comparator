"""Frame cache: KDS PTS request service (L3).

Responsibilities:
- Frame storage and retrieval keyed by ``presentation_key`` (stream PTS ticks), thread-safe
- LRU eviction with a strategy-protected key set; per-stream capacity floor over the largest GOP
- ``request_committed`` / ``request_preview`` synchronous PTS requests fulfilled via **access plans**
  (KDS decode; target: ``KdsSegment`` + **step lattice** neighbours — BP7b)
- Background ``prefetch_ranges`` of a strategy's bounded PTS ranges (decoder maps ranges -> KDS)

**Cache retention (normative):** Navigation (Stop, seek, step, strategy change) retains cached
pictures; ``cancel_prefetch()`` stops background fill without clearing the cache. ``invalidate()``
clears all entries only on **media lifecycle** (load/replace pane, Close Videos).

Cache population: every picture the decoder produces during a fill is inserted under its
presentation key. Eviction may drop entries later; the decode path does not discard intermediates
at the decoder boundary.

**Stream anchor shim (normative exception):** When a committed or preview request targets
``stream_start_pts`` and the inequality rule has no floor after the first fill/landing, L3 may
insert one synthetic entry at ``stream_start_pts`` (raster copied from the playhead ``KdsSegment``
``min_pts``; overlay time 0.0). Mid-timeline targets never get this shim.
"""

import math
import threading
from collections import OrderedDict
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Set, TextIO, Tuple

import numpy as np

from video_comparator.cache.access_plan import AccessPlan, access_plan_for, should_elide_rap_seek
from video_comparator.cache.frame_result import FrameResult
from video_comparator.cache.kds_segment import (
    KdsSegment,
    KdsSegmentRole,
    kds_segment_from_pictures,
    step_lattice_neighbours,
)
from video_comparator.cache.prefill_strategy import PrefillStrategy
from video_comparator.common.shell import get_env_bool, vd_debug_print
from video_comparator.common.types import FrameRequestStatus
from video_comparator.decode.video_decoder import DecodedPicture, DecodeError, SeekError, VideoDecoder
from video_comparator.media.video_metadata import VideoMetadata
from video_comparator.sync.presentation_ticks import PtsRange

# Retention floor multipliers over the largest observed GOP (picture count) per stream
# (Architecture L3 *Memory / retention*: at least 1.5x, target 2x).
CACHE_CAPACITY_FLOOR_MULTIPLIER = 1.5
CACHE_CAPACITY_TARGET_MULTIPLIER = 2.0
_PREFETCH_JOIN_TIMEOUT_S = 30.0


class InvalidPresentationKeyError(ValueError):
    """Raised when a PTS frame request uses an invalid (e.g. negative) presentation key."""


class CacheCapacityError(Exception):
    """Raised when the cache cannot satisfy its retention floor for the current GOP size."""


@dataclass
class _CacheEntry:
    frame: np.ndarray
    presentation_time_seconds: Optional[float]


DEBUG_FORCE_UNIQUE_FRAMES = get_env_bool("DEBUG_FORCE_UNIQUE_FRAMES")
DEBUG_UNIQUE_FRACTION = 4
DEBUG_PRINT_FRAMEDEBUG = get_env_bool("DEBUG_PRINT_FRAMEDEBUG")


def print_framedebug(
    *args: Any, sep: str = " ", end: str = "\n", file: Optional[TextIO] = None, flush: bool = False
) -> None:
    if DEBUG_PRINT_FRAMEDEBUG:
        vd_debug_print("[FrameDebug]", *args, sep=sep, end=end, file=file, flush=flush)


class FrameCache:
    """Thread-safe KDS PTS request service with bounded background prefetch."""

    def __init__(
        self,
        max_memory_mb: int = 100,
        frame_size_estimate_bytes: Optional[int] = None,
        source_id: int = 0,
    ) -> None:
        """Initialize the cache with memory limits.

        Args:
            max_memory_mb: Maximum memory usage in megabytes
            frame_size_estimate_bytes: Optional estimate of frame size in bytes
            source_id: Diagnostic identifier for the owning stream
        """
        if max_memory_mb <= 0:
            raise ValueError(f"max_memory_mb must be > 0, got {max_memory_mb}")

        if frame_size_estimate_bytes is not None and frame_size_estimate_bytes <= 0:
            raise ValueError(f"frame_size_estimate_bytes must be > 0, got {frame_size_estimate_bytes}")

        self.max_memory_bytes: int = max_memory_mb * 1024 * 1024
        self.frame_size_estimate_bytes: Optional[int] = frame_size_estimate_bytes
        self.source_id: int = source_id

        self._cache: Dict[int, _CacheEntry] = {}
        self._access_order: OrderedDict[int, None] = OrderedDict()
        self._protected_presentation_keys: List[int] = []
        self._protected_presentation_keys_set: Set[int] = set()
        self._frame_sizes: Dict[int, int] = {}
        self._current_memory_bytes = 0
        self._lock = threading.Lock()

        # All VideoDecoder entry points for this instance are serialized here (PyAV is not
        # thread-safe per container). Background prefetch cancellation is signalled by the event.
        self._decoder_lock = threading.Lock()
        self._cancellation_event = threading.Event()

        # KDS request service: decoder bound once; largest GOP drives the capacity floor.
        self._decoder: Optional[VideoDecoder] = None
        self._largest_gop_pictures: int = 0
        self._prefetch_thread: Optional[threading.Thread] = None
        self._insert_batch_depth: int = 0
        self._segments: List[KdsSegment] = []
        self._playhead_segment: Optional[KdsSegment] = None

    def get(self, presentation_key: int) -> Optional[np.ndarray]:
        """Retrieve a frame by presentation key (thread-safe). Returns a copy, or None on miss."""
        with self._lock:
            entry = self._cache.get(presentation_key)
            if entry is not None:
                self._update_access_order(presentation_key)
                return entry.frame.copy()
        return None

    def put(
        self,
        presentation_key: int,
        frame: np.ndarray,
        *,
        presentation_time_seconds: Optional[float] = None,
    ) -> None:
        """Store a frame under its presentation key (PTS ticks), evicting if needed (thread-safe)."""
        with self._lock:
            if presentation_key in self._cache:
                self._update_access_order(presentation_key)
                return

            stored = frame.copy()
            if self._insert_batch_depth == 0:
                self._evict_if_needed(stored)
            self._cache[presentation_key] = _CacheEntry(
                frame=stored,
                presentation_time_seconds=presentation_time_seconds,
            )
            frame_size = self._calculate_frame_memory(stored)
            self._frame_sizes[presentation_key] = frame_size
            self._current_memory_bytes += frame_size
            self._access_order[presentation_key] = None

    def has_presentation_key(self, presentation_key: int) -> bool:
        """Check if a presentation key is currently cached (thread-safe)."""
        with self._lock:
            return presentation_key in self._cache

    def cached_presentation_keys(self) -> List[int]:
        """Snapshot of presentation keys currently stored (diagnostics)."""
        with self._lock:
            return list(self._cache.keys())

    # -- KDS PTS request service (L3) ------------------------------------------------------------

    def attach_decoder(self, decoder: VideoDecoder) -> None:
        """Bind the paired ``VideoDecoder`` for ``request_committed`` / ``request_preview``."""
        self._decoder = decoder

    def _require_decoder(self) -> VideoDecoder:
        if self._decoder is None:
            raise CacheCapacityError("No decoder attached; call attach_decoder() before requesting frames")
        return self._decoder

    @staticmethod
    def _validate_request_key(target_pts_ticks: int) -> None:
        if target_pts_ticks < 0:
            raise InvalidPresentationKeyError(f"target_pts_ticks must be >= 0, got {target_pts_ticks}")

    def request_committed(self, target_pts_ticks: int, *, lattice_target: bool = False) -> FrameResult:
        """Committed PTS request: return the last cached picture with PTS <= target.

        Cache hit when the playhead ``KdsSegment`` covers the target; otherwise run an
        **access plan** (Path N=1 or N>1). The returned package carries **step lattice**
        ``prev``/``next`` neighbours from the playhead segment.

        When ``lattice_target`` is True (frame-step neighbour PTS), the cache must hold that
        exact presentation key in the playhead segment or refill via access plan.
        """
        self._validate_request_key(target_pts_ticks)
        self.cancel_prefetch()
        decoder = self._require_decoder()
        metadata = decoder.metadata

        floor_key = self._committed_cache_hit(target_pts_ticks, lattice_target=lattice_target)
        if floor_key is not None:
            return self._committed_frame_result(floor_key, metadata)

        first_fill_pictures: List[DecodedPicture] = []
        try:
            with self._decoder_lock:
                first_fill_pictures = self._execute_access_plan(decoder, metadata, target_pts_ticks)
        except SeekError as e:
            return self._error_result(target_pts_ticks, FrameRequestStatus.SEEK_ERROR, e)
        except DecodeError as e:
            return self._error_result(target_pts_ticks, FrameRequestStatus.DECODE_ERROR, e)

        floor = self._best_cached_presentation_key_at_or_before(target_pts_ticks)
        if floor is None:
            if (
                target_pts_ticks == metadata.stream_start_pts
                and first_fill_pictures
                and not self.has_presentation_key(metadata.stream_start_pts)
            ):
                anchor_picture = min(first_fill_pictures, key=lambda p: p.presentation_key)
                self.put(
                    metadata.stream_start_pts,
                    anchor_picture.frame,
                    presentation_time_seconds=0.0,
                )
            else:
                self._maybe_insert_stream_anchor_shim(target_pts_ticks, metadata)
            floor = self._best_cached_presentation_key_at_or_before(target_pts_ticks)
        if floor is None:
            return self._error_result(
                target_pts_ticks,
                FrameRequestStatus.OUT_OF_RANGE,
                ValueError(f"No cached picture at or before PTS {target_pts_ticks} after fill"),
            )
        self._protect_playhead_kds(floor)
        return self._committed_frame_result(floor, metadata)

    def request_preview(self, target_pts_ticks: int) -> FrameResult:
        """Keyframes-only PTS request (slider drag): decode only the landing keyframe, no fill_kds."""
        self._validate_request_key(target_pts_ticks)
        self.cancel_prefetch()
        decoder = self._require_decoder()
        metadata = decoder.metadata
        try:
            with self._decoder_lock:
                keyframe = decoder.seek_to_keyframe(target_pts_ticks)
            self._insert_decoded_picture(keyframe)
        except SeekError as e:
            return self._error_result(target_pts_ticks, FrameRequestStatus.SEEK_ERROR, e)
        except DecodeError as e:
            return self._error_result(target_pts_ticks, FrameRequestStatus.DECODE_ERROR, e)

        floor = self._best_cached_presentation_key_at_or_before(target_pts_ticks)
        if floor is None:
            self._maybe_insert_stream_anchor_shim(target_pts_ticks, metadata)
            floor = self._best_cached_presentation_key_at_or_before(target_pts_ticks)
        if floor is None:
            return self._error_result(
                target_pts_ticks,
                FrameRequestStatus.OUT_OF_RANGE,
                ValueError(f"No keyframe at or before PTS {target_pts_ticks}"),
            )
        return self._committed_frame_result(floor, metadata)

    def prefetch_ranges(self, strategy: PrefillStrategy, decoder: VideoDecoder) -> None:
        """Background fill of a strategy's bounded PTS ranges via the decoder's KDS coverage.

        Fills ranges in priority order, stopping on cancellation or when the next uncached
        range cannot be admitted without evicting strategy-protected keys. Each burst
        **replaces** the protected key set with cached keys falling inside the strategy's
        ranges (strategy takes precedence over LRU; keys outside the strategy are evictable).
        Honors a cancellation already signalled by ``cancel_prefetch``; ``start_background_prefetch``
        clears the flag before launching a fresh burst.
        """
        ranges = strategy.prefill_ranges()
        self._rebuild_strategy_protected_keys(ranges)
        metadata = decoder.metadata
        for pts_range in ranges:
            if self._cancellation_event.is_set():
                break
            if self._pts_range_fully_cached(pts_range):
                continue
            try:
                with self._decoder_lock:
                    pictures = self._fill_pts_range_with_access_plan(
                        decoder, metadata, pts_range.start_pts, pts_range.end_pts
                    )
            except (SeekError, DecodeError):
                break
            if not self._insert_prefetch_pictures(pictures, ranges):
                break

    def start_background_prefetch(self, strategy: PrefillStrategy, decoder: VideoDecoder) -> None:
        """Submit a prefetch strategy for background fill on a worker thread.

        Non-blocking for the caller. If a prior burst is still running, this call is a no-op
        (L2 re-submits after the next committed delivery). ``cancel_prefetch`` signals stop and
        joins the worker.
        """
        if self._prefetch_thread is not None and self._prefetch_thread.is_alive():
            return
        self._cancellation_event.clear()

        def worker() -> None:
            self.prefetch_ranges(strategy, decoder)

        self._prefetch_thread = threading.Thread(
            target=worker,
            name=f"frame-cache-prefetch-{self.source_id}",
            daemon=True,
        )
        self._prefetch_thread.start()

    def cancel_prefetch(self) -> None:
        """Signal in-flight background prefetch to stop without clearing cached pictures."""
        self._cancellation_event.set()
        self._join_prefetch_worker()

    def _join_prefetch_worker(self) -> None:
        thread = self._prefetch_thread
        if thread is not None and thread.is_alive() and thread is not threading.current_thread():
            thread.join(timeout=_PREFETCH_JOIN_TIMEOUT_S)
        self._prefetch_thread = None

    def _has_cached_key_strictly_greater(self, target_pts_ticks: int) -> bool:
        with self._lock:
            return any(key > target_pts_ticks for key in self._cache)

    def _committed_cache_hit(self, target_pts_ticks: int, *, lattice_target: bool) -> Optional[int]:
        """Return a cached presentation key when committed selection needs no decode."""
        if lattice_target:
            if not self.has_presentation_key(target_pts_ticks):
                return None
            if self._playhead_segment is None:
                return target_pts_ticks
            if target_pts_ticks in self._playhead_segment.pts_in_presentation_time_order:
                return target_pts_ticks
            return None

        if self._target_in_playhead_segment(target_pts_ticks):
            floor = self._best_cached_presentation_key_at_or_before(target_pts_ticks)
            if floor is not None:
                return floor

        return None

    def _target_in_playhead_segment(self, target_pts_ticks: int) -> bool:
        segment = self._playhead_segment
        if segment is None:
            return False
        return segment.min_pts <= target_pts_ticks <= segment.max_pts

    def _next_retained_segment_after_playhead(self) -> Optional[KdsSegment]:
        if self._playhead_segment is None:
            return None
        playhead_max = self._playhead_segment.max_pts
        candidates = [segment for segment in self._segments if segment.min_pts > playhead_max]
        if not candidates:
            return None
        return min(candidates, key=lambda segment: segment.min_pts)

    def _step_lattice_neighbours(self, presentation_key: int) -> Tuple[Optional[int], Optional[int]]:
        return step_lattice_neighbours(
            presentation_key,
            self._playhead_segment,
            self._next_retained_segment_after_playhead(),
        )

    def _build_access_plan(self, metadata: VideoMetadata, target_pts: int) -> AccessPlan:
        keyframes = metadata.keyframe_pts_index or (metadata.stream_start_pts,)
        policy_a = target_pts == metadata.stream_start_pts
        return access_plan_for(
            target_pts,
            stream_start_pts=metadata.stream_start_pts,
            keyframe_pts_index=keyframes,
            lookback_n=metadata.keyframe_lookback_max,
            policy_a=policy_a,
        )

    def _record_kds_segment(
        self,
        pictures: List[DecodedPicture],
        *,
        step_keyframe_index: int,
        plan: AccessPlan,
        role: KdsSegmentRole,
    ) -> KdsSegment:
        if not pictures:
            raise ValueError("KdsSegment requires pictures")
        segment = kds_segment_from_pictures(
            pictures,
            anchor_pts=pictures[0].presentation_key,
            keyframe_index=step_keyframe_index,
            plan_rap_pts=plan.rap_pts,
            lookback_n=plan.lookback_n,
            role=role,
        )
        self._segments.append(segment)
        if role == KdsSegmentRole.PLAYHEAD:
            self._playhead_segment = segment
        return segment

    def _execute_access_plan(
        self,
        decoder: VideoDecoder,
        metadata: VideoMetadata,
        target_pts: int,
    ) -> List[DecodedPicture]:
        plan = self._build_access_plan(metadata, target_pts)
        all_pictures: List[DecodedPicture] = []

        if not should_elide_rap_seek(decoder.current_anchor_pts(), plan.rap_pts):
            decoder.seek_to_keyframe(plan.rap_pts)

        for step in plan.steps:
            if step.role == KdsSegmentRole.PRIME:
                pictures = decoder.fill_kds(step.fill_kds_count)
                self._insert_kds_pictures(pictures)
                self._record_kds_segment(
                    pictures,
                    step_keyframe_index=step.keyframe_index,
                    plan=plan,
                    role=KdsSegmentRole.PRIME,
                )
                all_pictures.extend(pictures)

        playhead_step = plan.steps[-1]
        while True:
            pictures = decoder.fill_kds(playhead_step.fill_kds_count)
            self._insert_kds_pictures(pictures)
            self._record_kds_segment(
                pictures,
                step_keyframe_index=playhead_step.keyframe_index,
                plan=plan,
                role=KdsSegmentRole.PLAYHEAD,
            )
            all_pictures.extend(pictures)

            with self._lock:
                max_cached_key = max(self._cache.keys()) if self._cache else None
            if max_cached_key is not None and max_cached_key >= target_pts:
                break
            if not decoder.has_more_kds():
                break
            next_start = decoder.next_kds_start_pts()
            if next_start is None or next_start > target_pts:
                break

        return all_pictures

    def _fill_pts_range_with_access_plan(
        self,
        decoder: VideoDecoder,
        metadata: VideoMetadata,
        start_pts: int,
        end_pts: int,
    ) -> List[DecodedPicture]:
        """Fill ``[start_pts, end_pts]`` using access-plan machinery (prefetch path)."""
        collected: List[DecodedPicture] = []
        plan = self._build_access_plan(metadata, start_pts)

        if not should_elide_rap_seek(decoder.current_anchor_pts(), plan.rap_pts):
            decoder.seek_to_keyframe(plan.rap_pts)

        for step in plan.steps:
            if step.role == KdsSegmentRole.PRIME:
                pictures = decoder.fill_kds(step.fill_kds_count)
                collected.extend(pictures)

        while True:
            pictures = decoder.fill_kds(1)
            collected.extend(pictures)
            if pictures and max(picture.presentation_key for picture in pictures) >= end_pts:
                break
            if not decoder.has_more_kds():
                break
            next_start = decoder.next_kds_start_pts()
            if next_start is not None and next_start > end_pts:
                break

        filtered = [picture for picture in collected if start_pts <= picture.presentation_key <= end_pts]
        return filtered

    def _insert_kds_pictures(self, pictures: List[DecodedPicture], *, single_kds: bool = True) -> None:
        """Insert decoded pictures; track largest single-KDS picture count for the capacity floor."""
        if not pictures:
            return
        batch_keys = [picture.presentation_key for picture in pictures]
        self._insert_batch_depth += 1
        try:
            for picture in pictures:
                self._insert_decoded_picture(picture)
            if single_kds:
                self._largest_gop_pictures = max(self._largest_gop_pictures, len(pictures))
            self._merge_protected_presentation_keys(batch_keys)
        finally:
            self._insert_batch_depth -= 1
            if self._insert_batch_depth == 0:
                self._evict_to_capacity()

    def _merge_protected_presentation_keys(self, keys: List[int]) -> None:
        """Extend the protected key set (KDS burst retention until playhead/strategy replaces it)."""
        with self._lock:
            for key in keys:
                if key not in self._protected_presentation_keys_set:
                    self._protected_presentation_keys.append(key)
                    self._protected_presentation_keys_set.add(key)

    def _evict_to_capacity(self) -> None:
        """Evict LRU entries until usage is within ``max_memory_bytes`` (must be called with lock not held)."""
        with self._lock:
            while self._current_memory_bytes > self.max_memory_bytes:
                oldest_presentation_key = self._find_evictable_presentation_key()
                if oldest_presentation_key is None:
                    oldest_presentation_key = self._find_lowest_priority_protected_presentation_key()
                    if oldest_presentation_key is None:
                        break
                self._remove_cached_frame(oldest_presentation_key)

    def _committed_frame_result(self, floor_key: int, metadata: VideoMetadata) -> FrameResult:
        entry = self._cache_entry_for_presentation_key(floor_key)
        frame = self.get(floor_key)
        resolved_time = entry.presentation_time_seconds if entry is not None else None
        prev_key, next_key = self._step_lattice_neighbours(floor_key)
        return FrameResult(
            frame=frame,
            status=FrameRequestStatus.SUCCESS,
            error=None,
            presentation_key=floor_key,
            resolved_presentation_time_seconds=resolved_time,
            prev_presentation_pts=prev_key,
            next_presentation_pts=next_key,
        )

    def _error_result(self, target_pts_ticks: int, status: FrameRequestStatus, error: Exception) -> FrameResult:
        return FrameResult(
            frame=None,
            status=status,
            error=error,
            presentation_key=target_pts_ticks,
        )

    def _protect_playhead_kds(self, floor_key: int) -> None:
        """Protect the KDS spanning the committed playhead (its prev/next neighbours) from eviction."""
        prev_key, next_key = self._step_lattice_neighbours(floor_key)
        keys = [key for key in (prev_key, floor_key, next_key) if key is not None]
        with self._lock:
            self._protected_presentation_keys = keys
            self._protected_presentation_keys_set = set(keys)

    @staticmethod
    def _presentation_key_in_ranges(presentation_key: int, ranges: List[PtsRange]) -> bool:
        return any(pts_range.start_pts <= presentation_key <= pts_range.end_pts for pts_range in ranges)

    def _pts_range_fully_cached(self, pts_range: PtsRange) -> bool:
        """True when a single-picture range is already resident (skip redundant decode)."""
        if pts_range.start_pts != pts_range.end_pts:
            return False
        return self.has_presentation_key(pts_range.start_pts)

    def _rebuild_strategy_protected_keys(self, ranges: List[PtsRange]) -> None:
        """Replace protected keys with cached PTS keys inside the active strategy ranges."""
        with self._lock:
            keys = sorted(key for key in self._cache if self._presentation_key_in_ranges(key, ranges))
            self._protected_presentation_keys = keys
            self._protected_presentation_keys_set = set(keys)

    def _can_admit_bytes_without_evicting_protected(self, nbytes: int) -> bool:
        """True when ``nbytes`` can be stored by evicting only unprotected entries."""
        with self._lock:
            available = self.max_memory_bytes - self._current_memory_bytes
            if available >= nbytes:
                return True
            shortfall = nbytes - available
            freed = 0
            for presentation_key in self._access_order:
                if self._is_presentation_key_protected(presentation_key):
                    continue
                freed += self._frame_sizes.get(presentation_key, 0)
                if freed >= shortfall:
                    return True
            return False

    def _insert_prefetch_pictures(self, pictures: List[DecodedPicture], ranges: List[PtsRange]) -> bool:
        """Insert prefetch pictures; return False when admission would evict protected keys."""
        for picture in pictures:
            frame = picture.frame
            nbytes = self._calculate_frame_memory(frame)
            if not self._can_admit_bytes_without_evicting_protected(nbytes):
                return False
            self.put(
                picture.presentation_key,
                frame,
                presentation_time_seconds=picture.presentation_time_seconds,
            )
        self._insert_kds_pictures_track_gop(pictures)
        self._rebuild_strategy_protected_keys(ranges)
        return True

    def _insert_kds_pictures_track_gop(self, pictures: List[DecodedPicture]) -> None:
        """Update largest GOP size from a multi-picture insert without re-inserting frames."""
        if pictures:
            self._largest_gop_pictures = max(self._largest_gop_pictures, len(pictures))

    def capacity_floor_frames(self) -> int:
        """Minimum pictures the cache should retain per stream (>= 1.5x largest observed GOP)."""
        return math.ceil(CACHE_CAPACITY_FLOOR_MULTIPLIER * self._largest_gop_pictures)

    def capacity_target_frames(self) -> int:
        """Target pictures the cache should retain per stream (~2x largest observed GOP)."""
        return math.ceil(CACHE_CAPACITY_TARGET_MULTIPLIER * self._largest_gop_pictures)

    def invalidate(self) -> None:
        """Clear all cached frames (thread-safe). Media-lifecycle only (load/replace, Close Videos)."""
        with self._lock:
            self._cache.clear()
            self._access_order = OrderedDict()
            self._protected_presentation_keys.clear()
            self._protected_presentation_keys_set.clear()
            self._frame_sizes.clear()
            self._current_memory_bytes = 0
            self._largest_gop_pictures = 0
            self._segments.clear()
            self._playhead_segment = None

    def prepare_for_decoder_close(self) -> None:
        """Stop background prefetch and detach the decoder before closing it (reload path).

        Does not clear the cache (retention policy); a fresh decoder can be attached afterward.
        """
        self.cancel_prefetch()
        self._decoder = None

    def close(self) -> None:
        """Permanent shutdown: stop prefetch, detach decoder, clear cache (before process exit)."""
        self.cancel_prefetch()
        self._decoder = None
        self.invalidate()

    def debug_mark_frame_unique(self, frame: np.ndarray, seed: int = 0) -> np.ndarray:
        """Return a copy of the frame with the top-left ninth filled with random pixels.

        The modified region is the intersection of the top third and left third of the frame, so
        each returned frame is visually unique for debugging (e.g. to rule out identical frames).
        """
        out = np.ascontiguousarray(frame.copy())
        h, w = out.shape[0], out.shape[1]
        top_third_h = max(1, h // DEBUG_UNIQUE_FRACTION)
        left_third_w = max(1, w // DEBUG_UNIQUE_FRACTION)
        rng = np.random.default_rng(seed)
        out[0:top_third_h, 0:left_third_w, :] = rng.integers(0, 256, (top_third_h, left_third_w, 3), dtype=np.uint8)
        return out

    def _insert_decoded_picture(self, picture: DecodedPicture) -> None:
        """Insert one decoded picture under its presentation key."""
        self.put(
            picture.presentation_key,
            picture.frame,
            presentation_time_seconds=picture.presentation_time_seconds,
        )

    def _best_cached_presentation_key_at_or_before(self, target_pts_ticks: int) -> Optional[int]:
        """Largest cached presentation key with PTS <= ``target_pts_ticks``."""
        with self._lock:
            candidates = [key for key in self._cache if key <= target_pts_ticks]
            if not candidates:
                return None
            return max(candidates)

    def _maybe_insert_stream_anchor_shim(self, target_pts_ticks: int, metadata: VideoMetadata) -> bool:
        """Synthesize a cache entry at ``stream_start_pts`` when the anchor has no floor picture.

        After the first KDS fill (committed) or keyframe landing (preview) at the stream open
        anchor, the committed inequality rule may find no picture with PTS <= ``stream_start_pts``
        because the first decoded pictures sit strictly above the anchor (common when
        ``stream_start_pts`` is 0 but the first presentation PTS is 1+). Copy the raster of the
        lowest PTS from that fill into a synthetic entry keyed at ``stream_start_pts`` with
        anchor-relative overlay time 0.0. Does not apply to mid-timeline targets.
        """
        anchor = metadata.stream_start_pts
        if target_pts_ticks != anchor:
            return False
        if self.has_presentation_key(anchor):
            return False
        with self._lock:
            if not self._cache:
                return False
            min_key = min(self._cache.keys())
        if min_key <= anchor:
            return False
        source_frame = self.get(min_key)
        if source_frame is None:
            return False
        self.put(anchor, source_frame, presentation_time_seconds=0.0)
        return True

    def _cache_entry_for_presentation_key(self, presentation_key: int) -> Optional[_CacheEntry]:
        with self._lock:
            return self._cache.get(presentation_key)

    def _update_access_order(self, presentation_key: int) -> None:
        """Update LRU access order for a frame (must be called with lock held)."""
        if presentation_key in self._access_order:
            self._access_order.move_to_end(presentation_key)
        else:
            self._access_order[presentation_key] = None

    def _is_presentation_key_protected(self, presentation_key: int) -> bool:
        return presentation_key in self._protected_presentation_keys_set

    def _evict_if_needed(self, new_frame: np.ndarray) -> None:
        """Evict frames if cache limits are exceeded, using LRU but skipping protected frames.

        Must be called with the lock held. If all frames are protected and capacity is exceeded,
        evicts the lowest priority (last in sequence) protected frames.
        """
        new_frame_memory = self._calculate_frame_memory(new_frame)

        while self._current_memory_bytes + new_frame_memory > self.max_memory_bytes:
            if not self._access_order:
                break

            oldest_presentation_key = self._find_evictable_presentation_key()
            if oldest_presentation_key is None:
                oldest_presentation_key = self._find_lowest_priority_protected_presentation_key()
                if oldest_presentation_key is None:
                    break

            self._remove_cached_frame(oldest_presentation_key)

    def _find_evictable_presentation_key(self) -> Optional[int]:
        """Find the least recently used unprotected frame (must be called with lock held)."""
        if not self._access_order:
            return None
        for presentation_key in self._access_order:
            if not self._is_presentation_key_protected(presentation_key):
                return presentation_key
        return None

    def _find_lowest_priority_protected_presentation_key(self) -> Optional[int]:
        """Find the lowest priority protected frame still in cache (must be called with lock held)."""
        for presentation_key in reversed(self._protected_presentation_keys):
            if presentation_key in self._cache:
                return presentation_key
        return None

    def _calculate_frame_memory(self, frame: np.ndarray) -> int:
        """Memory usage of a frame in bytes."""
        return frame.nbytes

    def _calculate_total_memory(self) -> int:
        """Total memory usage of cached frames in bytes (must be called with lock held)."""
        return self._current_memory_bytes

    def _remove_cached_frame(self, presentation_key: int) -> None:
        """Remove a frame and all related bookkeeping (must be called with lock held)."""
        self._cache.pop(presentation_key, None)
        if presentation_key in self._access_order:
            del self._access_order[presentation_key]
        frame_size = self._frame_sizes.pop(presentation_key, 0)
        self._current_memory_bytes = max(0, self._current_memory_bytes - frame_size)
        if presentation_key in self._protected_presentation_keys_set:
            self._protected_presentation_keys_set.remove(presentation_key)
            self._protected_presentation_keys = [
                key for key in self._protected_presentation_keys if key != presentation_key
            ]

    def num_entries(self) -> int:
        """Number of frames currently stored in the cache (thread-safe)."""
        with self._lock:
            return len(self._cache)

    def cache_size(self) -> int:
        """Total space used by the cache in bytes (thread-safe)."""
        with self._lock:
            return self._current_memory_bytes

    def num_free_entries(self) -> int:
        """Estimated additional frames that fit before exceeding the memory limit (thread-safe)."""
        with self._lock:
            total_bytes_used = self._calculate_total_memory()
            available_bytes = self.max_memory_bytes - total_bytes_used

            if self._cache:
                avg_frame_bytes = total_bytes_used / len(self._cache)
            else:
                denominator = self.frame_size_estimate_bytes or self.max_memory_bytes
                avg_frame_bytes = available_bytes / denominator

            return int(available_bytes // avg_frame_bytes)

    def get_missing_presentation_keys(self, presentation_keys: Set[int]) -> Set[int]:
        """Return presentation keys from ``presentation_keys`` that are not cached."""
        with self._lock:
            return {key for key in presentation_keys if key not in self._cache}
