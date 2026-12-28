"""Videos the phone's gallery would list as 00:00 long, made playable before they are saved there.

A fragmented MP4 (``moof`` fragments, an ``mvex`` in ``moov``, empty sample tables) plays in a browser,
but Android's media scanner often records it with no duration. Facebook's reel picker then shows the
clip as 00:00 and ignores the tap on it, so the editor never opens. Such a file is remuxed into a plain
MP4 (streams copied, nothing re-encoded) in a temporary file; the uploaded original is left as it is.
"""

from __future__ import annotations

import os
import struct
import tempfile
from pathlib import Path

_CONTAINERS = {b"moov"}


def _boxes(handle, end: int):
    """(type, payload start, box end) of each box between the current position and `end`."""
    while handle.tell() + 8 <= end:
        start = handle.tell()
        header = handle.read(8)
        if len(header) < 8:
            return
        size, kind = struct.unpack(">I4s", header)
        payload = start + 8
        if size == 1:
            large = handle.read(8)
            if len(large) < 8:
                return
            size = struct.unpack(">Q", large)[0]
            payload = start + 16
        elif size == 0:
            size = end - start
        if size < payload - start or start + size > end:
            return
        yield kind, payload, start + size
        handle.seek(start + size)


def is_fragmented_mp4(path: str | os.PathLike) -> bool:
    """True for an MP4 whose samples live in movie fragments rather than in ``moov``."""
    try:
        with open(path, "rb") as handle:
            end = os.fstat(handle.fileno()).st_size
            for kind, payload, box_end in _boxes(handle, end):
                if kind == b"moof":
                    return True
                if kind in _CONTAINERS:
                    handle.seek(payload)
                    if any(inner == b"mvex" for inner, _, _ in _boxes(handle, box_end)):
                        return True
                    handle.seek(box_end)
    except OSError:
        return False
    return False


def remux_to_plain_mp4(path: str | os.PathLike) -> str:
    """A temporary plain MP4 with the same streams; the caller deletes it."""
    import av  # only needed for the rare fragmented file

    fd, out = tempfile.mkstemp(prefix="reel_", suffix=".mp4")
    os.close(fd)
    try:
        with av.open(str(path)) as source, av.open(out, "w", format="mp4",
                                                   options={"movflags": "+faststart"}) as target:
            mapping = {}
            for stream in source.streams:
                if stream.type in ("video", "audio"):
                    mapping[stream.index] = target.add_stream_from_template(stream)
            if not any(s.type == "video" for s in source.streams if s.index in mapping):
                raise ValueError("the file has no video stream")
            for packet in source.demux(*[source.streams[i] for i in mapping]):
                if packet.dts is None:
                    continue  # the demuxer's end-of-stream flush packet
                packet.stream = mapping[packet.stream.index]
                target.mux(packet)
    except Exception:
        Path(out).unlink(missing_ok=True)
        raise
    return out
