"""Headless playback helpers for manual-suite pair A PTS checkpoint goldens."""

from __future__ import annotations

from pathlib import Path
from typing import List, Tuple
from unittest.mock import MagicMock

from video_comparator.cache.frame_cache import FrameCache
from video_comparator.cache.frame_result import FrameResult
from video_comparator.decode.video_decoder import VideoDecoder
from video_comparator.media.video_metadata import VideoMetadata
from video_comparator.playback.playback_controller import PlaybackController
from video_comparator.sync.timeline_controller import TimelineController


def sample_data_dir() -> Path:
    return Path(__file__).resolve().parent.parent / "sample_data"


def pair_a_avi_path() -> Path:
    return sample_data_dir() / "file_example_AVI_640_800kB.avi"


def pair_a_cfr_mp4_path() -> Path:
    return sample_data_dir() / "file_example_AVI_640_800kB_12fps_with_1s_black.mp4"


def open_dual_playback_stack(
    metadata: VideoMetadata,
) -> Tuple[
    TimelineController,
    VideoDecoder,
    VideoDecoder,
    FrameCache,
    FrameCache,
    PlaybackController,
    List[Tuple[FrameResult, FrameResult]],
]:
    """Identical dual-stream stack wired like manual-suite pair A (Δ=0)."""
    timeline = TimelineController(metadata, metadata)
    decoder_v1 = VideoDecoder(metadata)
    decoder_v2 = VideoDecoder(metadata)
    cache_v1 = FrameCache(max_memory_mb=100)
    cache_v2 = FrameCache(max_memory_mb=100)
    cache_v1.attach_decoder(decoder_v1)
    cache_v2.attach_decoder(decoder_v2)
    deliveries: List[Tuple[FrameResult, FrameResult]] = []

    def on_delivery(r1: FrameResult, r2: FrameResult, *_: object) -> None:
        deliveries.append((r1, r2))

    controller = PlaybackController(
        timeline,
        decoder_v1,
        decoder_v2,
        cache_v1,
        cache_v2,
        MagicMock(),
        frame_callback=on_delivery,
    )
    return timeline, decoder_v1, decoder_v2, cache_v1, cache_v2, controller, deliveries


def close_dual_playback_stack(
    decoder_v1: VideoDecoder,
    decoder_v2: VideoDecoder,
    cache_v1: FrameCache,
    cache_v2: FrameCache,
) -> None:
    cache_v1.close()
    cache_v2.close()
    decoder_v1.close()
    decoder_v2.close()


def v1_presentation_key(deliveries: List[Tuple[FrameResult, FrameResult]]) -> int:
    return deliveries[-1][0].presentation_key


def deliver_and_step_forward(
    controller: PlaybackController,
    *,
    forward_steps: int = 0,
) -> None:
    """``deliver_current`` then ``forward_steps`` lattice-led forward steps."""
    controller.deliver_current()
    for _ in range(forward_steps):
        controller.frame_step_forward()
