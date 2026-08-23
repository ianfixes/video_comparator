"""Shared fixture for ``file_example_AVI_640_800kB.avi`` goal-state real-media tests."""

from __future__ import annotations

import unittest
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Tuple

import av
import numpy as np

from video_comparator.cache.frame_cache import FrameCache
from video_comparator.cache.frame_result import FrameResult
from video_comparator.common.types import FrameRequestStatus
from video_comparator.decode.video_decoder import DecodedPicture, VideoDecoder
from video_comparator.media.video_metadata import VideoMetadata

AVI_640_FILENAME = "file_example_AVI_640_800kB.avi"
REFERENCE_FRAME_COUNT = 16


def sample_data_dir() -> Path:
    return Path(__file__).parent / "sample_data"


def avi640_path() -> Path:
    return sample_data_dir() / AVI_640_FILENAME


def require_avi640(test_case: unittest.TestCase) -> Path:
    """Skip the test when the normative AVI sample is absent."""
    path = avi640_path()
    if not path.exists():
        test_case.skipTest(f"Test video not found: {path}")
    return path


def avi640_metadata() -> VideoMetadata:
    return VideoMetadata.from_path(avi640_path())


def pyav_presentation_order_reference(
    metadata: VideoMetadata,
    count: int,
) -> List[Tuple[int, np.ndarray]]:
    """Independent PyAV ``container.decode`` walk: first ``count`` pictures in **KDS decode-walk order**.

    Alias: ``kds_decode_walk_reference`` — PTS is not monotonic in this walk; use
    ``presentation_time_pts_from_keys`` for sorted presentation-time PTS lists.
    """
    if metadata.file_path is None:
        raise ValueError("metadata.file_path is required")
    container = av.open(str(metadata.file_path.absolute()))
    try:
        stream = next(iter(container.streams.video))
        pictures: List[Tuple[int, np.ndarray]] = []
        for frame in container.decode(stream):
            if frame.pts is None:
                continue
            pictures.append((int(frame.pts), np.ascontiguousarray(frame.to_ndarray(format="rgb24"))))
            if len(pictures) >= count:
                break
        return pictures
    finally:
        container.close()


def kds_decode_walk_reference(
    metadata: VideoMetadata,
    count: int,
) -> List[Tuple[int, np.ndarray]]:
    """Alias for ``pyav_presentation_order_reference`` (KDS decode-walk order oracle)."""
    return pyav_presentation_order_reference(metadata, count)


@dataclass(frozen=True)
class KdsSegmentSpan:
    """Test helper mirroring normative ``KdsSegment`` PTS span fields (no access-plan metadata)."""

    anchor_pts: int
    min_pts: int
    max_pts: int
    pts_in_presentation_time_order: tuple[int, ...]


def presentation_time_pts_from_keys(keys: Sequence[int]) -> tuple[int, ...]:
    """Sorted unique PTS in presentation-time order."""
    return tuple(sorted(set(keys)))


def kds_segment_span_from_pictures(
    pictures: Sequence[DecodedPicture],
    *,
    anchor_pts: int | None = None,
) -> KdsSegmentSpan:
    """Build a ``KdsSegmentSpan`` from decoder ``DecodedPicture`` objects."""
    pts = presentation_time_pts_from_keys([int(p.presentation_key) for p in pictures])
    if not pts:
        raise ValueError("empty picture burst")
    anchor = int(anchor_pts if anchor_pts is not None else pts[0])
    return KdsSegmentSpan(
        anchor_pts=anchor,
        min_pts=pts[0],
        max_pts=pts[-1],
        pts_in_presentation_time_order=pts,
    )


def expected_step_lattice_neighbours(
    pts_sorted: Sequence[int],
    key: int,
) -> tuple[int | None, int | None]:
    """``(prev, next)`` in presentation-time order within ``pts_sorted``."""
    ordered = presentation_time_pts_from_keys(pts_sorted)
    if key not in ordered:
        return None, None
    index = ordered.index(key)
    prev_pts = ordered[index - 1] if index > 0 else None
    next_pts = ordered[index + 1] if index + 1 < len(ordered) else None
    return prev_pts, next_pts


def load_presentation_reference_by_pts(metadata: VideoMetadata, count: int) -> Dict[int, np.ndarray]:
    """KDS decode-walk reference keyed by stream PTS ticks."""
    pairs = pyav_presentation_order_reference(metadata, count)
    reference_by_pts = dict(pairs)
    if pairs and metadata.stream_start_pts not in reference_by_pts:
        reference_by_pts[metadata.stream_start_pts] = pairs[0][1]
    return reference_by_pts


def load_presentation_reference_frames(metadata: VideoMetadata, count: int) -> List[np.ndarray]:
    """KDS decode-walk RGB rasters ``0 .. count-1`` from a direct PyAV decode walk."""
    return [rgb for _pts, rgb in pyav_presentation_order_reference(metadata, count)]


def decoder_rgb_at_presentation_pts(
    metadata: VideoMetadata,
    presentation_key: int,
    *,
    scan_budget: int = 128,
) -> np.ndarray:
    """Raster for ``presentation_key`` from an independent ``VideoDecoder`` KDS walk."""
    decoder = VideoDecoder(metadata)
    try:
        batch = decoder.fill_kds(1, start_pts=metadata.stream_start_pts)
        for _ in range(scan_budget):
            for picture in batch:
                if picture.presentation_key == presentation_key:
                    return picture.frame
            if not decoder.has_more_kds():
                break
            batch = decoder.fill_kds(1)
    finally:
        decoder.close()
    raise KeyError(presentation_key)


def assert_rgb_matches_reference_at_pts(
    test_case: unittest.TestCase,
    rgb: np.ndarray,
    presentation_key: int,
    reference_by_pts: Dict[int, np.ndarray],
    *,
    label: str,
    metadata: VideoMetadata | None = None,
) -> None:
    """Goal state: delivered raster equals PyAV reference at ``presentation_key``.

    When ``presentation_key`` is absent from ``reference_by_pts`` (step past the decode-walk
    reference window), fall back to an independent decoder walk at that PTS.
    """
    if presentation_key in reference_by_pts:
        reference = reference_by_pts[presentation_key]
    elif metadata is None:
        test_case.fail(f"{label}: no reference raster for PTS {presentation_key}")
    else:
        try:
            reference = decoder_rgb_at_presentation_pts(metadata, presentation_key)
        except KeyError:
            test_case.fail(f"{label}: no decoder raster for PTS {presentation_key}")
    test_case.assertEqual(
        rgb.shape,
        reference.shape,
        msg=f"{label}: shape mismatch for PTS {presentation_key}",
    )
    if not np.array_equal(rgb, reference):
        max_diff = int(np.max(np.abs(rgb.astype(np.int16) - reference.astype(np.int16))))
        test_case.fail(f"{label}: raster differs from PyAV reference at PTS {presentation_key} (max_diff={max_diff})")


def frame_signature(frame: np.ndarray) -> int:
    """Cheap content fingerprint for step-to-step distinctness checks."""
    flat = frame.reshape(-1)
    sample = flat[:: max(1, flat.size // 4096)]
    return hash(sample.tobytes())


def assert_rgb_matches_presentation_reference(
    test_case: unittest.TestCase,
    rgb: np.ndarray,
    reference_index: int,
    metadata: VideoMetadata,
    *,
    label: str,
    reference_frames: List[np.ndarray] | None = None,
) -> None:
    """Goal state: delivered raster equals KDS decode-walk reference ``reference_index``."""
    reference = (
        reference_frames[reference_index]
        if reference_frames is not None
        else load_presentation_reference_frames(metadata, reference_index + 1)[reference_index]
    )
    test_case.assertEqual(
        rgb.shape,
        reference.shape,
        msg=f"{label}: shape mismatch for reference index {reference_index}",
    )
    if not np.array_equal(rgb, reference):
        max_diff = int(np.max(np.abs(rgb.astype(np.int16) - reference.astype(np.int16))))
        test_case.fail(
            f"{label}: raster differs from PyAV presentation reference frame {reference_index} "
            f"(max_diff={max_diff})"
        )


def rgb_rasters_equal(left: np.ndarray, right: np.ndarray) -> bool:
    """True when two RGB rasters are pixel-identical."""
    return left.shape == right.shape and bool(np.array_equal(left, right))


@dataclass(frozen=True)
class RasterDiffStats:
    """Pixel difference summary between two RGB rasters."""

    max_abs_diff: int
    mean_abs_diff: float
    signed_mean_diff_rgb: Tuple[float, float, float]
    residual_max_abs_diff: int


def raster_diff_stats(left_rgb: np.ndarray, right_rgb: np.ndarray) -> RasterDiffStats:
    """Compare two RGB rasters; ``residual_max_abs_diff`` is after per-channel mean removal."""
    if left_rgb.shape != right_rgb.shape:
        raise ValueError(f"shape mismatch: left={left_rgb.shape} right={right_rgb.shape}")

    diff = right_rgb.astype(np.float32) - left_rgb.astype(np.float32)
    signed_mean: Tuple[float, float, float] = (
        float(diff[:, :, 0].mean()),
        float(diff[:, :, 1].mean()),
        float(diff[:, :, 2].mean()),
    )
    residual = diff - np.array(signed_mean, dtype=np.float32)
    abs_diff = np.abs(diff)

    return RasterDiffStats(
        max_abs_diff=int(np.max(abs_diff)),
        mean_abs_diff=float(np.mean(abs_diff)),
        signed_mean_diff_rgb=signed_mean,
        residual_max_abs_diff=int(np.max(np.abs(residual))),
    )


def best_partner_stats_per_reference(
    reference_frames: List[np.ndarray],
    candidate_frames: List[np.ndarray],
) -> List[RasterDiffStats]:
    """Minimum ``max_abs_diff`` partner in ``candidate_frames`` for each reference raster."""
    return [
        min(
            (raster_diff_stats(reference_rgb, candidate_rgb) for candidate_rgb in candidate_frames),
            key=lambda stats: stats.max_abs_diff,
        )
        for reference_rgb in reference_frames
    ]


def brute_force_optimal_one_to_one_match(
    reference_frames: List[np.ndarray],
    candidate_frames: List[np.ndarray],
) -> Tuple[int, Dict[int, Tuple[int, RasterDiffStats]]]:
    """Exhaustive minimum bottleneck matching (only for small reference counts in tests)."""
    from itertools import permutations

    reference_count = len(reference_frames)
    if reference_count > 8:
        raise ValueError(f"brute force limited to 8 references, got {reference_count}")
    if len(candidate_frames) < reference_count:
        raise ValueError("candidate pool smaller than reference count")

    best_cost: int | None = None
    best_matches: Dict[int, Tuple[int, RasterDiffStats]] = {}

    for candidate_indices in permutations(range(len(candidate_frames)), reference_count):
        costs = [
            raster_diff_stats(reference_frames[reference_index], candidate_frames[candidate_index]).max_abs_diff
            for reference_index, candidate_index in enumerate(candidate_indices)
        ]
        bottleneck = max(costs)
        if best_cost is None or bottleneck < best_cost:
            best_cost = bottleneck
            best_matches = {
                reference_index: (
                    candidate_index,
                    raster_diff_stats(reference_frames[reference_index], candidate_frames[candidate_index]),
                )
                for reference_index, candidate_index in enumerate(candidate_indices)
            }

    assert best_cost is not None
    return best_cost, best_matches


def match_reference_rasters_to_candidates_unordered(
    reference_frames: List[np.ndarray],
    candidate_frames: List[np.ndarray],
) -> Tuple[Dict[int, int], List[int]]:
    """Greedy one-to-one exact matching: each reference -> some candidate raster (order ignored)."""
    available = set(range(len(candidate_frames)))
    matches: Dict[int, int] = {}
    unmatched: List[int] = []

    for reference_index, reference in enumerate(reference_frames):
        partner: int | None = None
        for candidate_index in sorted(available):
            if rgb_rasters_equal(reference, candidate_frames[candidate_index]):
                partner = candidate_index
                break
        if partner is None:
            unmatched.append(reference_index)
        else:
            matches[reference_index] = partner
            available.remove(partner)

    return matches, unmatched


def assert_reference_set_matches_candidate_rasters_unordered(
    test_case: unittest.TestCase,
    reference_frames: List[np.ndarray],
    candidate_frames: List[np.ndarray],
    *,
    label: str,
) -> Dict[int, int]:
    """Prerequisite: every presentation reference has an exact candidate partner (order ignored)."""
    matches, unmatched = match_reference_rasters_to_candidates_unordered(reference_frames, candidate_frames)
    if unmatched:
        matched_pairs = ", ".join(
            f"ref[{reference}]=cand[{candidate}]" for reference, candidate in sorted(matches.items())
        )
        test_case.fail(
            f"{label}: unordered reference↔candidate match failed for {len(unmatched)}/{len(reference_frames)} "
            f"reference frame(s): unmatched reference indices {unmatched!r}. "
            f"Matched pairs: {matched_pairs or '(none)'}. "
            f"Candidate pool size={len(candidate_frames)}. "
            "If unordered matching fails, ordered sequence tests are not meaningful."
        )
    return matches


def open_avi640_stack(*, max_memory_mb: int = 100) -> Tuple[VideoMetadata, VideoDecoder, FrameCache]:
    """One decoder + cache pair wired for L3 requests on the AVI sample."""
    metadata = avi640_metadata()
    decoder = VideoDecoder(metadata)
    cache = FrameCache(max_memory_mb=max_memory_mb)
    cache.attach_decoder(decoder)
    return metadata, decoder, cache


def assert_pts_keys_strictly_increasing(test_case: unittest.TestCase, keys: List[int]) -> None:
    """Presentation-time sorted PTS list must be strictly increasing."""
    test_case.assertGreaterEqual(len(keys), 2, msg=f"need at least two PTS keys, got {keys!r}")
    for prev, cur in zip(keys, keys[1:]):
        test_case.assertGreater(
            cur,
            prev,
            msg=f"presentation_key must strictly increase within a KDS walk; got {keys!r}",
        )


def assert_values_non_decreasing(test_case: unittest.TestCase, values: List[int], *, label: str) -> None:
    """Lattice-led forward navigation must not decrease the tracked scalar."""
    for prev, cur in zip(values, values[1:]):
        test_case.assertGreaterEqual(
            cur,
            prev,
            msg=f"{label} must be non-decreasing across forward lattice steps; got {values!r}",
        )


def walk_forward_lattice(cache: FrameCache, start_pts: int, steps: int) -> List[FrameResult]:
    """Follow ``next_presentation_pts`` with ``lattice_target=True`` for ``steps`` deliveries (step lattice walk)."""
    results: List[FrameResult] = []
    current = cache.request_committed(start_pts)
    if current.status is not FrameRequestStatus.SUCCESS:
        return results
    results.append(current)
    for _ in range(steps - 1):
        next_pts = results[-1].next_presentation_pts
        if next_pts is None:
            break
        nxt = cache.request_committed(next_pts, lattice_target=True)
        results.append(nxt)
        if nxt.status is not FrameRequestStatus.SUCCESS:
            break
    return results


def decode_first_kds_pictures(metadata: VideoMetadata, count: int) -> List[Tuple[int, np.ndarray]]:
    """First ``count`` pictures from stream open via ``VideoDecoder.fill_kds`` (PTS-sorted)."""
    decoder = VideoDecoder(metadata)
    pictures: List[Tuple[int, np.ndarray]] = []
    try:
        batch = decoder.fill_kds(1, start_pts=metadata.stream_start_pts)
        for picture in batch:
            pictures.append((picture.presentation_key, picture.frame.copy()))
            if len(pictures) >= count:
                break
        while len(pictures) < count and decoder.has_more_kds():
            batch = decoder.fill_kds(1)
            for picture in batch:
                pictures.append((picture.presentation_key, picture.frame.copy()))
                if len(pictures) >= count:
                    break
    finally:
        decoder.close()
    return pictures[:count]


def close_stack(decoder: VideoDecoder, cache: FrameCache) -> None:
    cache.close()
    decoder.close()
