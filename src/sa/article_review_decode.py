"""Linux isolated Pillow decoding; RGBA bytes are transient, not result metadata.

No network, provider, or approval interface. A fresh worker owns native codec
allocations and CPU work. Parent wall timeout kills and reaps that worker.
"""

from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
import hashlib
import io
import json
import math
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import time
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints


PILLOW_VERSION = "11.3.0"
DECODER_VERSION = "pillow-11.3.0-rgba-v2"
MAX_PIXELS = 40_000_000
MAX_INPUT_BYTES = 10 * 1024**2
MEMORY_LIMIT = 768 * 1024**2
# 12 simultaneous 40MP decodes measured up to 10.26 CPU seconds; the outer
# acquisition deadline still takes precedence over this standalone ceiling.
CPU_SECONDS = 40
DECODE_SECONDS = 60
_DEADLINE = ContextVar("article_image_deadline", default=None)
Digest = Annotated[str, StringConstraints(strict=True, pattern=r"^[0-9a-f]{64}$")]


class DecodedRaster(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True, allow_inf_nan=False)
    schema_version: Literal[1] = 1
    pixels: bytes = Field(repr=False, exclude=True)
    width: Annotated[int, Field(gt=0)]
    height: Annotated[int, Field(gt=0)]
    media_type: Literal["image/png", "image/jpeg", "image/webp"]
    mode: Literal["RGBA"] = "RGBA"
    decoded_pixel_sha256: Digest
    decoder_version: Literal["pillow-11.3.0-rgba-v2"] = DECODER_VERSION
    peak_rss_bytes: Annotated[int, Field(gt=0)]


@contextmanager
def image_deadline(deadline: float):
    """Share the acquisition deadline without widening the public decode API."""
    token = _DEADLINE.set(deadline)
    try:
        yield
    finally:
        _DEADLINE.reset(token)


class RasterDecoder:
    def decode(self, data: bytes, *, max_pixels: int) -> DecodedRaster:
        if (sys.platform != "linux" or type(data) is not bytes or not data
                or len(data) > MAX_INPUT_BYTES or type(max_pixels) is not int
                or not 0 < max_pixels <= MAX_PIXELS):
            raise ValueError("image_decode_input_unavailable")
        budget = DECODE_SECONDS
        if _DEADLINE.get() is not None:
            budget = min(budget, _DEADLINE.get() - time.monotonic())
        if not math.isfinite(budget) or budget <= 0:
            raise ValueError("image_deadline")
        # Unlinked local files avoid pipe buffering and bound output before read.
        with tempfile.TemporaryFile() as source, tempfile.TemporaryFile() as output:
            source.write(data)
            source.seek(0)
            command = [sys.executable, "-I", str(Path(__file__).resolve()), "--worker",
                       str(max_pixels), str(MEMORY_LIMIT), str(CPU_SECONDS), PILLOW_VERSION]
            try:
                subprocess.run(command, stdin=source, stdout=output, stderr=subprocess.DEVNULL,
                    env={"LANG": "C", "LC_ALL": "C"}, close_fds=True, timeout=budget, check=True)
            except (OSError, subprocess.SubprocessError):
                raise ValueError("image_decode_unavailable") from None
            output.seek(0)
            try:
                metadata = json.loads(output.readline(2048))
                pixels = output.read(4 * max_pixels + 1)
                result = DecodedRaster(pixels=pixels, **metadata)
                if (result.width * result.height > max_pixels
                        or len(pixels) != 4 * result.width * result.height
                        or hashlib.sha256(pixels).hexdigest() != result.decoded_pixel_sha256):
                    raise ValueError("invalid worker pixels")
            except (ValueError, TypeError):
                raise ValueError("image_decode_unavailable") from None
            if _DEADLINE.get() is not None and time.monotonic() >= _DEADLINE.get():
                raise ValueError("image_deadline")
            return result


def _verify_png_container(stream):
    """Pillow 11.3 verify stops before IEND's CRC; validate the whole container."""
    from PIL import PngImagePlugin

    stream.seek(0, 2)
    size = stream.tell()
    if size > MAX_INPUT_BYTES:
        raise ValueError("PNG input limit")
    stream.seek(8)  # Image.open already identified the PNG signature.
    with PngImagePlugin.ChunkStream(stream) as chunks:
        while True:
            kind, position, length = chunks.read()
            if length > size - position - 4:
                raise ValueError("truncated PNG chunk")
            if kind == b"IEND" and length != 0:
                raise ValueError("nonempty PNG terminator")
            chunks.crc(kind, stream.read(length))
            if kind == b"IEND":
                if stream.read(1):
                    raise ValueError("trailing PNG data")
                return


def _current_mm_peak_rss_bytes():
    """Linux current-mm peak; rusage can retain the pre-exec parent's peak."""
    try:
        with Path("/proc/self/status").open("rb") as stream:
            status = stream.read(65537)
    except OSError:
        raise ValueError("image_decode_unavailable") from None
    if len(status) > 65536 or not status.endswith(b"\n"):
        raise ValueError("image_decode_unavailable")
    peaks = [line for line in status.split(b"\n") if line.startswith(b"VmHWM:")]
    if len(peaks) != 1:
        raise ValueError("image_decode_unavailable")
    match = re.fullmatch(rb"VmHWM:[ \t]+([1-9][0-9]{0,19}) kB", peaks[0])
    if match is None:
        raise ValueError("image_decode_unavailable")
    return int(match[1]) * 1024


def _worker():
    import resource
    import warnings

    max_pixels, memory, cpu = map(int, sys.argv[2:5])
    resource.setrlimit(resource.RLIMIT_AS, (memory, memory))
    resource.setrlimit(resource.RLIMIT_CPU, (cpu, cpu))
    resource.setrlimit(resource.RLIMIT_FSIZE, (4 * max_pixels + 2048, 4 * max_pixels + 2048))
    resource.setrlimit(resource.RLIMIT_NOFILE, (32, 32))
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    import PIL
    from PIL import Image, ImageOps, features

    if PIL.__version__ != "11.3.0" or PIL.__version__ != sys.argv[5]:
        raise ValueError("decoder dependency drift")
    if not all(features.check(name) for name in ("jpg", "zlib", "webp")):
        raise ValueError("decoder codec unavailable")
    Image.MAX_IMAGE_PIXELS = max_pixels
    warnings.simplefilter("error", Image.DecompressionBombWarning)
    media = {"PNG": "image/png", "JPEG": "image/jpeg", "WEBP": "image/webp"}
    with Image.open(sys.stdin.buffer) as im:
        if im.format not in media or getattr(im, "n_frames", 1) != 1:
            raise ValueError("unsupported raster")
        width, height = im.size
        if width <= 0 or height <= 0 or width * height > max_pixels:
            raise ValueError("pixel limit")
        mime = media[im.format]
        im.verify()
    if mime == "image/png":
        _verify_png_container(sys.stdin.buffer)
    sys.stdin.buffer.seek(0)
    with Image.open(sys.stdin.buffer) as im:
        im.load()
        if mime == "image/jpeg":
            # Pillow assembles info at SOF, but applist retains all pre-SOS APP2s.
            fragments = [part for kind, part in im.applist
                         if kind == "APP2" and part.startswith(b"ICC_PROFILE")]
            if fragments:
                if any(len(part) < 14 or not part.startswith(b"ICC_PROFILE\0")
                       for part in fragments):
                    raise ValueError("invalid JPEG ICC header")
                fragments.sort(key=lambda part: part[12])
                if any(part[12] != index or part[13] != len(fragments)
                       for index, part in enumerate(fragments, 1)):
                    raise ValueError("invalid JPEG ICC fragments")
                im.info["icc_profile"] = b"".join(part[14:] for part in fragments)
        ImageOps.exif_transpose(im, in_place=True)
        width, height = im.size
        if "icc_profile" in im.info:
            from PIL import ImageCms

            profile = im.info["icc_profile"]
            if not isinstance(profile, bytes) or not profile:
                raise ValueError("invalid embedded ICC")
            source_profile = ImageCms.ImageCmsProfile(io.BytesIO(profile))
            srgb = ImageCms.createProfile("sRGB")
            if (source_profile.profile.xcolor_space.strip() == "RGB"
                    and im.mode in ("RGB", "RGBA", "P", "PA", "L", "LA", "1")):
                # Expand palette/transparency before CMS; preserve alpha in place.
                rgba = im.convert("RGBA")
                ImageCms.profileToProfile(rgba, source_profile, srgb,
                                          outputMode="RGBA", inPlace=True)
            else:
                rgba = ImageCms.profileToProfile(im, source_profile, srgb, outputMode="RGBA")
        else:
            rgba = im.convert("RGBA")
        pixels = rgba.tobytes()
        rgba.close()
    metadata = dict(width=width, height=height, media_type=mime,
        decoded_pixel_sha256=hashlib.sha256(pixels).hexdigest(), decoder_version=DECODER_VERSION,
        peak_rss_bytes=_current_mm_peak_rss_bytes())
    sys.stdout.buffer.write(json.dumps(metadata, allow_nan=False).encode() + b"\n")
    sys.stdout.buffer.write(pixels)


if __name__ == "__main__":
    if len(sys.argv) != 6 or sys.argv[1] != "--worker":
        raise SystemExit(2)
    _worker()
