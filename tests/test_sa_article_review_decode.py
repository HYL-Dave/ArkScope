"""Synthetic rasters only; decoder subprocesses have no network responsibilities."""

import hashlib
import importlib
import io
import json
from pathlib import Path
import struct
import subprocess
import sys
import zlib

from PIL import Image, ImageCms, PngImagePlugin
import pytest


def api():
    assert importlib.util.find_spec("src.sa.article_review_decode"), "missing bounded real decoder"
    return importlib.import_module("src.sa.article_review_decode")


def raster(fmt="PNG", size=(8, 6), color=(19, 83, 167), padding=0):
    out = io.BytesIO()
    options = {}
    if padding:
        info = PngImagePlugin.PngInfo()
        info.add(b"npAD", b"\0" * padding)
        options["pnginfo"] = info
    Image.new("RGB", size, color).save(out, format=fmt, **options)
    return out.getvalue()


def invalid_png_termination(kind):
    data = raster()
    if kind == "missing-crc":
        return data[:-4]
    if kind == "bad-crc":
        return data[:-4] + b"\0" * 4
    if kind == "trailing-byte":
        return data + b"\0"
    if kind == "duplicate-iend":
        return data + data[-12:]
    if kind == "nonempty-iend":
        return data[:-12] + struct.pack(">I", 1) + b"IENDx" + struct.pack(">I", zlib.crc32(b"IENDx"))
    if kind == "oversized-terminal":
        return data[:-12] + struct.pack(">I", 0x7fffffff) + b"IEND" + data[-4:]
    raise AssertionError("unknown fixture")


@pytest.mark.parametrize("kind", ["missing-crc", "bad-crc", "trailing-byte", "duplicate-iend",
                                 "nonempty-iend", "oversized-terminal"])
def test_png_container_integrity(kind):
    with pytest.raises(ValueError):
        api().RasterDecoder().decode(invalid_png_termination(kind), max_pixels=40_000_000)


def test_png_valid_ancillary_padding_retains_pixels():
    data = raster(padding=10 * 1024**2 - len(raster()) - 12)
    assert len(data) == 10 * 1024**2
    result = api().RasterDecoder().decode(data, max_pixels=40_000_000)
    assert result.pixels == bytes((19, 83, 167, 255)) * 48


@pytest.mark.parametrize("inflated_parent", [False, True])
def test_installed_dependency_gate(tmp_path, inflated_parent):
    # Exercise the installed codecs from real local files under OS resource caps.
    for fmt in ("PNG", "JPEG", "WEBP"):
        (tmp_path / fmt).write_bytes(raster(fmt, (1024, 1024)))
    script = '''
import resource, sys, json, re
resource.setrlimit(resource.RLIMIT_AS, (384*1024**2, 384*1024**2))
resource.setrlimit(resource.RLIMIT_CPU, (5, 5))
import PIL
from PIL import Image, features
assert PIL.__version__ == "11.3.0"
assert all(features.check(x) for x in ("jpg", "zlib", "webp"))
for name in ("PNG", "JPEG", "WEBP"):
    with Image.open(sys.argv[1] + "/" + name) as im:
        im.load()
        assert len(im.convert("RGBA").tobytes()) == 4194304
with open("/proc/self/status", "rb") as stream:
    status = stream.read(65537)
assert len(status) <= 65536 and status.endswith(b"\\n")
peaks = [line for line in status.split(b"\\n") if line.startswith(b"VmHWM:")]
assert len(peaks) == 1
peak = re.fullmatch(rb"VmHWM:[ \\t]+([1-9][0-9]{0,19}) kB", peaks[0])
assert peak is not None
print(json.dumps(dict(pillow=PIL.__version__, platform=sys.platform,
    codecs={x:features.version(x) for x in ("jpg", "zlib", "webp")},
    peak_rss_kib=int(peak[1]))))
'''
    command = [sys.executable, "-I", "-c", script, str(tmp_path)]
    if inflated_parent:
        parent = '''
import subprocess, sys
padding = bytearray(416 * 1024**2)
result = subprocess.run(sys.argv[1:], capture_output=True, text=True, timeout=10,
    check=True, env={"LANG": "C", "LC_ALL": "C"})
print(result.stdout, end="")
'''
        command = [sys.executable, "-I", "-c", parent, *command]
    result = subprocess.run(command, env={"LANG": "C", "LC_ALL": "C"},
                            capture_output=True, text=True,
                            timeout=15 if inflated_parent else 10, check=True)
    info = json.loads(result.stdout)
    assert info["platform"] == "linux"
    assert info["peak_rss_kib"] < 384 * 1024
    print(result.stdout.strip())


def test_real_decoder_peak_excludes_inflated_parent():
    parent = '''
import hashlib, io, json, resource, sys
sys.path.insert(0, sys.argv[1])
from PIL import Image
from src.sa.article_review_decode import RasterDecoder
buffer = io.BytesIO()
Image.new("RGB", (8, 6), (19, 83, 167)).save(buffer, format="PNG")
padding = bytearray(128 * 1024**2)
result = RasterDecoder().decode(buffer.getvalue(), max_pixels=48)
assert result.pixels == bytes((19, 83, 167, 255)) * 48
assert result.decoded_pixel_sha256 == hashlib.sha256(result.pixels).hexdigest()
assert result.decoder_version == "pillow-11.3.0-rgba-v2"
print(json.dumps(dict(peak_rss_bytes=result.peak_rss_bytes,
    parent_rss_bytes=resource.getrusage(resource.RUSAGE_SELF).ru_maxrss * 1024,
    width=result.width, height=result.height)))
'''
    result = subprocess.run([sys.executable, "-I", "-c", parent,
                             str(Path(__file__).resolve().parents[1])],
        capture_output=True, text=True, check=True, timeout=15,
        env={"LANG": "C", "LC_ALL": "C"})
    info = json.loads(result.stdout)
    print(info)
    assert info["parent_rss_bytes"] > 128 * 1024**2
    assert (info["width"], info["height"]) == (8, 6)
    assert 0 < info["peak_rss_bytes"] < 128 * 1024**2


@pytest.mark.parametrize("status,want", [
    (b"Name:\tpython\nVmHWM:\t    9672 kB\nVmRSS:\t100 kB\n", 9904128),
    (b"VmRSS:\t4 kB\nVmHWM: 16 kB\n", 16384),
    (b"VmHWM:\t1 kB\n", 1024),
])
def test_current_mm_peak_reads_bounded_status_in_bytes(monkeypatch, status, want):
    module = api()
    assert hasattr(module, "_current_mm_peak_rss_bytes"), "missing current-mm measurement"
    class BoundedStatus(io.BytesIO):
        def read(self, size=-1):
            assert size == 65537
            return super().read(size)
    def open_status(path, mode):
        assert str(path) == "/proc/self/status" and mode == "rb"
        return BoundedStatus(status)
    monkeypatch.setattr(Path, "open", open_status)
    assert module._current_mm_peak_rss_bytes() == want


@pytest.mark.parametrize("status", [
    b"", b"VmRSS: 123 kB\n", b"VmHWM: 0 kB\n", b"VmHWM: -1 kB\n",
    b"VmHWM: +1 kB\n", b"VmHWM: 01 kB\n", b"VmHWM: 1.5 kB\n",
    b"VmHWM: 12 KB\n", b"VmHWM: 12 MB\n", b"VmHWM: 12\n",
    b"VmHWM: 12 kB extra\n", b"VmHWM: 12 kB\r\n", b"VmHWM: 12 kB",
    b"VmHWM: \xff kB\n", b"VmHWM: 12 kB\nVmHWM: 12 kB\n",
    b"VmHWM: 12 kB\nVmHWM: bad\n", b"VmHWM: " + b"9" * 21 + b" kB\n",
    pytest.param(b"VmHWM: 12 kB\n" + b"x" * 65536, id="oversized-status"),
])
def test_current_mm_peak_rejects_unavailable_metadata(monkeypatch, status):
    module = api()
    assert hasattr(module, "_current_mm_peak_rss_bytes"), "missing current-mm measurement"
    monkeypatch.setattr(Path, "open", lambda path, mode: io.BytesIO(status))
    with pytest.raises(ValueError, match="image_decode_unavailable"):
        module._current_mm_peak_rss_bytes()


@pytest.mark.parametrize("error", [FileNotFoundError, PermissionError, OSError])
def test_current_mm_peak_read_errors_fail_closed(monkeypatch, error):
    module = api()
    assert hasattr(module, "_current_mm_peak_rss_bytes"), "missing current-mm measurement"
    def unavailable(path, mode):
        raise error("synthetic proc failure")
    monkeypatch.setattr(Path, "open", unavailable)
    with pytest.raises(ValueError, match="image_decode_unavailable"):
        module._current_mm_peak_rss_bytes()


@pytest.mark.parametrize("fault", ["missing", "malformed", "oversized", "unreadable"])
def test_real_decoder_current_mm_peak_failure_is_unavailable(monkeypatch, fault):
    module = api()
    run = subprocess.run
    script = '''
import io, runpy, sys
from pathlib import Path
fault = sys.argv.pop(1)
sys.argv = sys.argv[1:]
namespace = runpy.run_path(sys.argv[0])
original_open = Path.open
def open_status(path, *args, **kwargs):
    if str(path) != "/proc/self/status":
        return original_open(path, *args, **kwargs)
    if fault == "unreadable":
        raise PermissionError("synthetic proc failure")
    return io.BytesIO({"missing": b"VmRSS: 12 kB\\n",
        "malformed": b"VmHWM: bad kB\\n",
        "oversized": b"VmHWM: 12 kB\\n" + b"x" * 65536}[fault])
Path.open = open_status
namespace["_worker"]()
'''
    def injected_worker(command, **kwargs):
        return run([command[0], "-I", "-c", script, fault, *command[2:]], **kwargs)
    monkeypatch.setattr(module.subprocess, "run", injected_worker)
    with pytest.raises(ValueError, match="image_decode_unavailable"):
        module.RasterDecoder().decode(raster(), max_pixels=48)


@pytest.mark.parametrize("fmt,mime", [("PNG", "image/png"), ("JPEG", "image/jpeg"), ("WEBP", "image/webp")])
def test_real_pixels_and_versioned_digest(fmt, mime):
    data = raster(fmt)
    decoded = api().RasterDecoder().decode(data, max_pixels=40_000_000)
    with Image.open(io.BytesIO(data)) as im:
        expected = im.convert("RGBA").tobytes()
    assert decoded.pixels == expected
    assert (decoded.width, decoded.height, decoded.media_type) == (8, 6, mime)
    assert decoded.decoded_pixel_sha256 == hashlib.sha256(expected).hexdigest()
    assert decoded.decoder_version == "pillow-11.3.0-rgba-v2"
    assert decoded.peak_rss_bytes < 768 * 1024**2


def linear_rgb_profile():
    """Generate an ICC matrix profile with sRGB primaries and linear TRCs."""
    source = ImageCms.ImageCmsProfile(ImageCms.createProfile("sRGB")).tobytes()
    count = struct.unpack_from(">I", source, 128)[0]
    result = bytearray(source[:132 + 12 * count])
    result[84:100] = bytes(16)  # Clear the original profile ID after changing tags.
    for index in range(count):
        entry = 132 + 12 * index
        tag, offset, size = struct.unpack_from(">4sII", source, entry)
        payload = source[offset:offset + size]
        if tag in (b"rTRC", b"gTRC", b"bTRC"):
            payload = b"para" + bytes(4) + struct.pack(">HHi", 0, 0, 65536)
        struct.pack_into(">4sII", result, entry, tag, len(result), len(payload))
        result.extend(payload)
        result.extend(bytes(-len(result) % 4))
    struct.pack_into(">I", result, 0, len(result))
    return bytes(result)


def jpeg_with_icc_fragments(*, early=(), late=()):
    """Place APP2 payloads before SOF or immediately before SOS, without reencoding."""
    out = io.BytesIO()
    Image.new("RGB", (3, 2), (64, 128, 192)).save(
        out, "JPEG", quality=100, subsampling=0)
    original = out.getvalue()
    position = 2
    while original[position:position + 2] != b"\xff\xda":
        length = struct.unpack_from(">H", original, position + 2)[0]
        position += 2 + length
    def segments(payloads):
        return b"".join(b"\xff\xe2" + struct.pack(">H", len(p) + 2) + p for p in payloads)
    return original[:2] + segments(early) + original[2:position] + segments(late) + original[position:]


@pytest.mark.parametrize("placement", ["early", "late", "late-reversed", "mixed", "mixed-reversed"])
def test_jpeg_icc_fragments_normalize_display_pixels(placement):
    profile = linear_rgb_profile()
    whole = b"ICC_PROFILE\0\x01\x01" + profile
    split = len(profile) // 2
    first = b"ICC_PROFILE\0\x01\x02" + profile[:split]
    second = b"ICC_PROFILE\0\x02\x02" + profile[split:]
    early, late = {"early": ((whole,), ()), "late": ((), (whole,)),
                   "late-reversed": ((), (second, first)), "mixed": ((first,), (second,)),
                   "mixed-reversed": ((second,), (first,))}[placement]
    data = jpeg_with_icc_fragments(early=early, late=late)
    with Image.open(io.BytesIO(data)) as fixture:
        assert tuple(p for kind, p in fixture.applist if kind == "APP2") == early + late
        if placement.startswith("late"):
            assert "icc_profile" not in fixture.info
    result = api().RasterDecoder().decode(data, max_pixels=6)
    expected = bytes((137, 188, 225, 255)) * 6
    assert result.pixels == expected
    assert (result.width, result.height) == (3, 2)
    assert result.decoded_pixel_sha256 == hashlib.sha256(expected).hexdigest()


@pytest.mark.parametrize("kind", ["invalid", "empty", "partial", "duplicate", "conflicting-count",
                                 "zero-sequence", "out-of-range", "short-header",
                                 "early-valid-late-invalid", "early-valid-late-conflicting"])
def test_jpeg_icc_fragments_malformed_are_unavailable(kind):
    profile = linear_rgb_profile()
    split = len(profile) // 2
    first = b"ICC_PROFILE\0\x01\x02" + profile[:split]
    whole = b"ICC_PROFILE\0\x01\x01" + profile
    late = {
        "invalid": (b"ICC_PROFILE\0\x01\x01not an ICC profile",),
        "empty": (b"ICC_PROFILE\0\x01\x01",),
        "partial": (first,),
        "duplicate": (first, b"ICC_PROFILE\0\x01\x02" + profile[split:]),
        "conflicting-count": (first, b"ICC_PROFILE\0\x02\x03" + profile[split:]),
        "zero-sequence": (b"ICC_PROFILE\0\x00\x01" + profile,),
        "out-of-range": (b"ICC_PROFILE\0\x02\x01" + profile,),
        "short-header": (b"ICC_PROFILE\0\x01",),
        "early-valid-late-invalid": (b"ICC_PROFILE\0\x01\x01invalid",),
        "early-valid-late-conflicting": (b"ICC_PROFILE\0\x01\x01" +
            ImageCms.ImageCmsProfile(ImageCms.createProfile("sRGB")).tobytes(),),
    }[kind]
    early = (whole,) if kind.startswith("early-valid") else ()
    data = jpeg_with_icc_fragments(early=early, late=late)
    with Image.open(io.BytesIO(data)) as fixture:
        assert tuple(p for name, p in fixture.applist if name == "APP2") == early + late
        if not early:
            assert "icc_profile" not in fixture.info
    with pytest.raises(ValueError, match="image_decode_unavailable"):
        api().RasterDecoder().decode(data, max_pixels=6)


@pytest.mark.parametrize("orientation", [2, 3, 6, 8])
def test_exif_normalizes_display_pixels_and_dimensions(orientation):
    im = Image.new("RGB", (3, 2))
    im.putdata([(230, 10, 20), (20, 220, 30), (30, 40, 210),
                (180, 160, 20), (150, 20, 170), (20, 170, 160)])
    exif = Image.Exif()
    exif[274] = orientation
    out = io.BytesIO()
    im.save(out, format="JPEG", quality=100, subsampling=0, exif=exif)
    with Image.open(io.BytesIO(out.getvalue())) as raw:
        samples = list(raw.convert("RGBA").getdata())
    # Independent row-major display order; JPEG samples include codec rounding.
    orders = {2: (2, 1, 0, 5, 4, 3), 3: (5, 4, 3, 2, 1, 0),
              6: (3, 0, 4, 1, 5, 2), 8: (2, 5, 1, 4, 0, 3)}
    expected = bytes(channel for index in orders[orientation] for channel in samples[index])
    result = api().RasterDecoder().decode(out.getvalue(), max_pixels=6)
    assert (result.width, result.height) == ((2, 3) if orientation in (6, 8) else (3, 2))
    assert result.pixels == expected
    assert result.decoded_pixel_sha256 == hashlib.sha256(expected).hexdigest()


@pytest.mark.parametrize("mode", ["RGB", "RGBA", "P"])
def test_non_srgb_icc_normalizes_display_pixels_and_preserves_alpha(mode):
    profile = linear_rgb_profile()
    assert ImageCms.ImageCmsProfile(io.BytesIO(profile)).profile.xcolor_space.strip() == "RGB"
    im = Image.new("RGBA", (3, 2))
    im.putdata([(64, 128, 192, alpha) for alpha in (0, 1, 63, 128, 254, 255)])
    if mode == "RGB":
        im = im.convert("RGB")
    elif mode == "P":
        im = Image.new("P", (3, 2))
        im.putpalette([64, 128, 192] * 256)
        im.putdata(range(6))
        im.info["transparency"] = bytes((0, 1, 63, 128, 254, 255))
    out = io.BytesIO()
    im.save(out, format="PNG", icc_profile=profile)
    result = api().RasterDecoder().decode(out.getvalue(), max_pixels=6)
    assert (result.width, result.height) == (3, 2)
    # Linear 64/255, 128/255, 192/255 encoded with the sRGB transfer function.
    expected = bytes(channel for alpha in ((255,) * 6 if mode == "RGB" else (0, 1, 63, 128, 254, 255))
                     for channel in (137, 188, 225, alpha))
    assert result.pixels == expected
    assert result.decoded_pixel_sha256 == hashlib.sha256(expected).hexdigest()


@pytest.mark.parametrize("kind", ["invalid", "empty", "unsupported", "bad-compression"])
def test_embedded_icc_failure_is_unavailable(kind):
    profile = {"invalid": b"not an ICC profile", "empty": b"",
               "unsupported": ImageCms.ImageCmsProfile(ImageCms.createProfile("LAB")).tobytes(),
               "bad-compression": b"unused"}[kind]
    compressed = b"broken zlib" if kind == "bad-compression" else zlib.compress(profile)
    chunk = io.BytesIO()
    PngImagePlugin.putchunk(chunk, b"iCCP", b"fixture\0\0" + compressed)
    png = raster(size=(3, 2))
    data = png[:33] + chunk.getvalue() + png[33:]  # Insert after IHDR, with a valid CRC.
    with Image.open(io.BytesIO(data)) as fixture:
        assert fixture.info["icc_profile"] == (None if kind == "bad-compression" else profile)
    with pytest.raises(ValueError, match="image_decode_unavailable"):
        api().RasterDecoder().decode(data, max_pixels=6)


def test_no_profile_preserves_rgba_pixels():
    im = Image.new("RGBA", (2, 1))
    im.putdata([(19, 83, 167, 0), (64, 128, 192, 127)])
    out = io.BytesIO()
    im.save(out, format="PNG")
    result = api().RasterDecoder().decode(out.getvalue(), max_pixels=2)
    assert result.pixels == bytes((19, 83, 167, 0, 64, 128, 192, 127))
    assert (result.width, result.height) == (2, 1)


@pytest.mark.parametrize("data", [b"<svg/>", b"GIF89a", b"<html>not pixels</html>",
    raster()[:-16], raster("JPEG")[:-20], raster("WEBP")[:-8], b"", b"\x89PNG\r\n\x1a\ninvalid"],
    ids=["svg", "gif-header", "html", "png-truncated", "jpeg-truncated", "webp-truncated", "empty", "corrupt"])
def test_unsupported_corrupt_and_truncated_rejected(data):
    with pytest.raises(ValueError):
        api().RasterDecoder().decode(data, max_pixels=40_000_000)


@pytest.mark.parametrize("fmt", ["PNG", "WEBP", "GIF"])
def test_animation_is_not_silently_first_frame(fmt):
    out = io.BytesIO()
    Image.new("RGB", (8, 6), "red").save(out, format=fmt, save_all=True,
        append_images=[Image.new("RGB", (8, 6), "blue")], duration=100, loop=0)
    with pytest.raises(ValueError):
        api().RasterDecoder().decode(out.getvalue(), max_pixels=40_000_000)


def test_decode_limits_before_allocation_and_actual_work(monkeypatch):
    module = api()
    data = raster(size=(2048, 2048))
    with pytest.raises(ValueError):
        module.RasterDecoder().decode(data, max_pixels=4096)
    decoded = module.RasterDecoder().decode(data, max_pixels=4_194_304)
    assert len(decoded.pixels) == 16_777_216
    assert decoded.peak_rss_bytes < 768 * 1024**2
    monkeypatch.setattr(module, "MEMORY_LIMIT", 24 * 1024**2)
    with pytest.raises(ValueError):
        module.RasterDecoder().decode(data, max_pixels=4_194_304)


def test_decode_wall_deadline_and_dependency_drift(monkeypatch):
    module = api()
    import time
    with module.image_deadline(time.monotonic() - 0.001):
        with pytest.raises(ValueError, match="^image_deadline$"):
            module.RasterDecoder().decode(raster(), max_pixels=40_000_000)
    with module.image_deadline(time.monotonic() + 0.001):
        with pytest.raises(ValueError):
            module.RasterDecoder().decode(raster(), max_pixels=40_000_000)
    monkeypatch.setattr(module, "DECODE_SECONDS", 0.001)
    with pytest.raises(ValueError):
        module.RasterDecoder().decode(raster(), max_pixels=40_000_000)
    monkeypatch.setattr(module, "DECODE_SECONDS", 10)
    monkeypatch.setattr(module, "PILLOW_VERSION", "unreviewed")
    with pytest.raises(ValueError):
        module.RasterDecoder().decode(raster(), max_pixels=40_000_000)


@pytest.mark.parametrize("max_pixels", [0, -1, True, 40_000_001])
def test_invalid_decoder_budget(max_pixels):
    with pytest.raises(ValueError):
        api().RasterDecoder().decode(raster(), max_pixels=max_pixels)


def test_actual_cpu_limit_is_enforced(monkeypatch):
    module = api()
    data = raster(size=(2048, 2048))
    monkeypatch.setattr(module, "CPU_SECONDS", 0)
    with pytest.raises(ValueError):
        module.RasterDecoder().decode(data, max_pixels=4_194_304)


def test_real_forty_million_pixel_boundary(record_property):
    import resource
    before = resource.getrusage(resource.RUSAGE_CHILDREN)
    decoded = api().RasterDecoder().decode(raster(size=(8000, 5000)), max_pixels=40_000_000)
    after = resource.getrusage(resource.RUSAGE_CHILDREN)
    cpu = (after.ru_utime + after.ru_stime) - (before.ru_utime + before.ru_stime)
    record_property("decode_cpu_seconds", cpu)
    record_property("decode_cpu_headroom", api().CPU_SECONDS / cpu)
    assert (decoded.width, decoded.height) == (8000, 5000)
    assert len(decoded.pixels) == 160_000_000
    assert decoded.peak_rss_bytes < 768 * 1024**2
