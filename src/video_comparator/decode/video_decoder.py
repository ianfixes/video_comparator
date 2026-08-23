"""Video decoder engine (KDS, PTS-only).

Open container, seek to keyframes, and decode keyframe-delimited sequences (KDS) forward in
**KDS decode-walk order** (demuxer forward; PTS is not monotonic in the walk). Cache keys are raw
stream PTS (``presentation_key``). Random access to PTS T is an **access plan** (FrameCache, BP7b);
this module exposes the KDS primitives only.

KDS API (L3 — keyframe-delimited sequences):
- ``seek_to_keyframe`` — demuxer seek; decode only the landing keyframe; hold the demuxer at the
  start of that KDS for a subsequent fill
- ``fill_kds(n, start_pts=None)`` — decode ``n`` full KDS forward, returning every picture
- ``cover_pts_range`` — map a bounded inclusive PTS interval to the minimal seek + fill plan

Seconds ↔ PTS conversion belongs at scheduling boundaries (``presentation_ticks``), not here.
"""

from dataclasses import dataclass
from typing import Any, Iterator, List, Optional, Type

import av
import numpy as np

from video_comparator.media.video_metadata import VideoMetadata


class DecodeError(Exception):
    """Raised when decode-forward cannot produce a picture for the requested PTS."""


class SeekError(DecodeError):
    """Raised when PyAV demuxer seek fails."""


class UnsupportedFormatError(DecodeError):
    """Raised when the file cannot be opened or has no decodable video stream."""


@dataclass(frozen=True)
class DecodedPicture:
    """One RGB raster plus its stream PTS identity (for cache insertion and overlays)."""

    presentation_key: int
    frame: np.ndarray
    presentation_time_seconds: Optional[float] = None


class VideoDecoder:
    """PyAV-backed decoder; all targeting uses stream PTS ticks and KDS walks."""

    def __init__(self, metadata: VideoMetadata) -> None:
        """Bind to ``metadata.file_path``; container is opened lazily on first decode."""
        if metadata.file_path is None:
            raise ValueError("VideoMetadata must have a file_path")
        if not metadata.file_path.exists():
            raise FileNotFoundError(f"Video file not found: {metadata.file_path}")

        self.metadata: VideoMetadata = metadata
        self._container: Optional[Any] = None
        self._video_stream: Optional[Any] = None
        # KDS walk state: a live decode iterator positioned after the last picture pulled, plus the
        # keyframe picture that begins the next KDS (pulled but not yet consumed by ``fill_kds``).
        self._kds_decode_iter: Optional[Iterator[Any]] = None
        self._kds_anchor_pts: Optional[int] = None
        self._pending_kds_start: Optional[DecodedPicture] = None

    def _ensure_open(self) -> None:
        """Open the container and select the first video stream (idempotent)."""
        if self._container is not None:
            return

        try:
            if self.metadata.file_path is not None:
                self._container = av.open(str(self.metadata.file_path.absolute()))
        except av.AVError as e:
            raise UnsupportedFormatError(f"Failed to open video file: {self.metadata.file_path}") from e

        self._video_stream = None
        if self._container is not None:
            for stream in self._container.streams.video:
                self._video_stream = stream
                break

        if self._video_stream is None:
            self.close()
            raise UnsupportedFormatError(f"No video stream found in file: {self.metadata.file_path}")

    def close(self) -> None:
        """Release the PyAV container and reset KDS walk state."""
        if self._container is not None:
            self._container.close()
            self._container = None
            self._video_stream = None
            self._reset_kds_walk()

    def _reset_kds_walk(self) -> None:
        """Drop the KDS decode iterator and anchor (after any demuxer seek/close)."""
        self._kds_decode_iter = None
        self._kds_anchor_pts = None
        self._pending_kds_start = None

    def _stream_time_base(self) -> float:
        """Seconds per PTS tick for the active video stream (falls back to metadata)."""
        if self._video_stream is not None and self._video_stream.time_base is not None:
            return float(self._video_stream.time_base)
        return float(self.metadata.time_base)

    def _presentation_key_from_frame(self, frame: Any) -> int:
        """Stream PTS ticks for a PyAV frame, or -1 when ``frame.pts`` is missing."""
        if frame.pts is not None:
            return int(frame.pts)
        return -1

    def _presentation_seconds_from_pts(self, pts: int) -> Optional[float]:
        """Map stream PTS to anchor-relative seconds (``stream_start_pts`` = timeline zero)."""
        if pts < 0:
            return None
        start_pts = self.metadata.stream_start_pts
        return (pts - start_pts) * self._stream_time_base()

    def _decoded_picture_from_frame(self, frame: Any) -> DecodedPicture:
        """Build a :class:`DecodedPicture` (RGB raster + PTS identity) from a PyAV frame."""
        pres_key = self._presentation_key_from_frame(frame)
        # Copy: ``to_ndarray`` may alias PyAV's reusable decode buffer; later pictures in the
        # same ``fill_kds`` walk would otherwise overwrite earlier ``DecodedPicture`` rasters.
        rgb = np.ascontiguousarray(frame.to_ndarray(format="rgb24")).copy()
        return DecodedPicture(
            presentation_key=pres_key,
            frame=rgb,
            presentation_time_seconds=self._presentation_seconds_from_pts(pres_key),
        )

    def _next_kds_frame(self) -> Optional[Any]:
        """Pull the next decodable PyAV frame from the live KDS iterator, or ``None`` at EOF."""
        if self._kds_decode_iter is None:
            return None
        for frame in self._kds_decode_iter:
            if hasattr(frame, "to_ndarray"):
                return frame
        return None

    def seek_to_keyframe(self, target_pts_ticks: int) -> DecodedPicture:
        """Seek to the keyframe at or before ``target_pts_ticks`` and decode only that keyframe.

        PyAV seeks backward to the preceding keyframe (the start of the KDS covering the target).
        Decodes exactly that landing picture, records it as the KDS anchor, and leaves the decode
        iterator positioned at the KDS start so a subsequent :meth:`fill_kds` continues forward
        without re-seeking. Does **not** decode the rest of the KDS.
        """
        self._ensure_open()
        try:
            if self._container is not None:
                self._container.seek(target_pts_ticks, stream=self._video_stream)  # type: ignore
        except av.AVError as e:
            raise SeekError(f"Failed to seek to keyframe for PTS {target_pts_ticks}") from e

        self._kds_anchor_pts = None
        self._pending_kds_start = None
        try:
            self._kds_decode_iter = self._container.decode(self._video_stream)  # type: ignore
            keyframe = self._next_kds_frame()
        except av.AVError as e:
            raise DecodeError(f"Failed to decode landing keyframe for PTS {target_pts_ticks}") from e

        if keyframe is None:
            raise DecodeError(f"No decodable keyframe for PTS {target_pts_ticks}")

        picture = self._decoded_picture_from_frame(keyframe)
        self._kds_anchor_pts = picture.presentation_key
        self._pending_kds_start = picture
        return picture

    def fill_kds(self, n: int, start_pts: Optional[int] = None) -> List[DecodedPicture]:
        """Decode ``n`` complete KDS forward, returning every picture for cache insertion.

        When ``start_pts`` is given, seek to its KDS first (via :meth:`seek_to_keyframe`); otherwise
        continue from the current anchor/iterator (which must already sit at a KDS start, e.g. right
        after ``seek_to_keyframe`` or a prior ``fill_kds``). Each KDS spans one keyframe up to (not
        including) the next; the keyframe that begins the KDS after the ``n``-th is retained as the
        pending start for the next fill. Stops early at end-of-file.
        """
        if n < 1:
            raise ValueError(f"fill_kds n must be >= 1, got {n}")
        if start_pts is not None:
            self.seek_to_keyframe(start_pts)
        if self._pending_kds_start is None or self._kds_decode_iter is None:
            raise DecodeError("fill_kds requires a positioned KDS start (call seek_to_keyframe first)")

        pictures: List[DecodedPicture] = [self._pending_kds_start]
        self._pending_kds_start = None
        completed = 0
        try:
            while True:
                frame = self._next_kds_frame()
                if frame is None:
                    self._reset_kds_iter_keep_anchor()
                    break
                if getattr(frame, "key_frame", False):
                    completed += 1
                    if completed >= n:
                        boundary = self._decoded_picture_from_frame(frame)
                        self._pending_kds_start = boundary
                        self._kds_anchor_pts = boundary.presentation_key
                        break
                pictures.append(self._decoded_picture_from_frame(frame))
        except av.AVError as e:
            raise DecodeError("Failed during KDS fill") from e
        return pictures

    def _reset_kds_iter_keep_anchor(self) -> None:
        """Mark the KDS walk exhausted (EOF) without discarding the recorded anchor PTS."""
        self._kds_decode_iter = None
        self._pending_kds_start = None

    def has_more_kds(self) -> bool:
        """True when a subsequent KDS is buffered (a keyframe was pulled but not yet consumed)."""
        return self._pending_kds_start is not None

    def next_kds_start_pts(self) -> Optional[int]:
        """PTS of the keyframe beginning the next KDS, or ``None`` at end-of-file."""
        return self._pending_kds_start.presentation_key if self._pending_kds_start is not None else None

    def current_anchor_pts(self) -> Optional[int]:
        """PTS of the current KDS anchor, or ``None`` when not positioned."""
        return self._kds_anchor_pts

    def cover_pts_range(self, start_pts: int, end_pts: int) -> List[DecodedPicture]:
        """Decode every picture with PTS in the bounded inclusive interval ``[start_pts, end_pts]``.

        Seeks to the KDS covering ``start_pts`` and fills one KDS at a time until the last decoded
        PTS reaches ``end_pts`` or the stream ends. Only the decoder maps a PTS range to KDS work.
        """
        if start_pts > end_pts:
            raise ValueError(f"cover_pts_range start_pts {start_pts} must be <= end_pts {end_pts}")
        self.seek_to_keyframe(start_pts)
        pictures: List[DecodedPicture] = []
        while True:
            kds = self.fill_kds(1)
            pictures.extend(kds)
            # TODO: replace this brute-force search with a member variable of some kind
            if pictures and max(picture.presentation_key for picture in pictures) >= end_pts:
                break
            if self._pending_kds_start is None:
                break
        return [picture for picture in pictures if start_pts <= picture.presentation_key <= end_pts]

    def __enter__(self) -> "VideoDecoder":
        """Context manager: ``with VideoDecoder(...) as dec:``."""
        return self

    def __exit__(
        self, exc_type: Optional[Type[BaseException]], exc_val: Optional[BaseException], exc_tb: Optional[Any]
    ) -> None:
        """Always close the container on context exit."""
        self.close()
