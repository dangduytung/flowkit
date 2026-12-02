"""Removal of Google Flow and Gemini corner sparkle watermarks.

A rectangular ``delogo`` box smears a visible blurred patch over the corner; ``removelogo``
with a mask of just the sparkle only repaints those pixels. Both Flow videos (720p base)
and Nano Banana generated images (768 short-edge base, portrait or landscape) place the
sparkle at a deterministic bottom-right offset, so masks are generated analytically and
cached per frame size.
"""
from __future__ import annotations

import logging
import math
import statistics
import subprocess
import tempfile
from pathlib import Path
from typing import Optional

from tools.common.constants import (
    FLOW_WATERMARK_SPARKLE,
    IMAGE_WATERMARK_BASE_SHORT,
    IMAGE_WATERMARK_CANDIDATES,
    IMAGE_WATERMARK_SPARKLE,
    IMAGE_WATERMARK_SPARKLE_BELUGA,
    VERTICAL_720P,
    SparkleMark,
)
from tools.common.ffmpeg import (
    DEFAULT_ENCODE,
    EncodeProfile,
    filter_path,
    probe_dimensions,
    run_ffmpeg,
)

logger = logging.getLogger(__name__)

# Fatter than the true astroid (exponent 2/3) and a few pixels wider, so the soft
# anti-aliased rim of the mark is repainted too.
_SHAPE_EXPONENT = 0.85
_MARGIN_PX = 6
_IMAGE_SHAPE_EXPONENT = 0.85
_IMAGE_MARGIN_PX = 7
_DEFAULT_IMAGE_SIZE = (768, 1376)
_RIM_SAMPLE_COUNT = 48
_UNIT_ASTROID = tuple(
    (
        math.copysign(abs(math.cos(2.0 * math.pi * k / _RIM_SAMPLE_COUNT)) ** 3, math.cos(2.0 * math.pi * k / _RIM_SAMPLE_COUNT)),
        math.copysign(abs(math.sin(2.0 * math.pi * k / _RIM_SAMPLE_COUNT)) ** 3, math.sin(2.0 * math.pi * k / _RIM_SAMPLE_COUNT)),
    )
    for k in range(_RIM_SAMPLE_COUNT)
)
_CACHE_DIR = Path(tempfile.gettempdir()) / "flowkit_masks"


def _inside(dx: float, dy: float, radius: float, exponent: float = _SHAPE_EXPONENT) -> bool:
    if radius <= 0:
        return False
    return (abs(dx) / radius) ** exponent + (abs(dy) / radius) ** exponent <= 1.0


def _write_sparkle_mask(
    width: int,
    height: int,
    cx: float,
    cy: float,
    radius: float,
    exponent: float,
    path: Path,
) -> Path:
    if path.exists():
        return path
    row_range = range(max(0, int(cy - radius) - 1), min(height, int(cy + radius) + 2))
    col_range = range(max(0, int(cx - radius) - 1), min(width, int(cx + radius) + 2))
    pixels = bytearray(width * height)
    for y in row_range:
        for x in col_range:
            if _inside(x + 0.5 - cx, y + 0.5 - cy, radius, exponent):
                pixels[y * width + x] = 255
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_bytes(f"P5\n{width} {height}\n255\n".encode("ascii") + bytes(pixels))
    tmp.replace(path)
    return path


def _video_sparkle_geometry(width: int, height: int) -> tuple[float, float, float]:
    """(cx, cy, radius) for Flow's video sparkle, anchored cleanly on portrait or landscape."""
    mark = FLOW_WATERMARK_SPARKLE
    if width <= height:
        sx, sy = width / VERTICAL_720P.width, height / VERTICAL_720P.height
        return mark.cx * sx, mark.cy * sy, (mark.radius + _MARGIN_PX) * min(sx, sy)
    # Landscape clips place the same sparkle at the same bottom-right corner offset.
    scale = min(width, height) / VERTICAL_720P.width
    off_x = VERTICAL_720P.width - mark.cx
    off_y = VERTICAL_720P.height - mark.cy
    return width - off_x * scale, height - off_y * scale, (mark.radius + _MARGIN_PX) * scale


def _image_sparkle_geometry(
    width: int,
    height: int,
    mark: SparkleMark = IMAGE_WATERMARK_SPARKLE,
    off_br: Optional[tuple[float, float]] = None,
    base_radius: Optional[float] = None,
) -> tuple[float, float, float]:
    """(cx, cy, radius) for Gemini's image sparkle, anchored at bottom-right for any aspect."""
    scale = min(width, height) / IMAGE_WATERMARK_BASE_SHORT
    if off_br is None:
        off_x = _DEFAULT_IMAGE_SIZE[0] - mark.cx
        off_y = _DEFAULT_IMAGE_SIZE[1] - mark.cy
    else:
        off_x, off_y = off_br
    radius = base_radius if base_radius is not None else mark.radius
    return width - off_x * scale, height - off_y * scale, (radius + _IMAGE_MARGIN_PX) * scale


def flow_watermark_mask(width: int, height: int, cache_dir: Path = _CACHE_DIR) -> Path:
    """PGM mask (white = watermark) for a ``width`` x ``height`` Flow video render."""
    path = cache_dir / f"flow_sparkle_{width}x{height}_m{_MARGIN_PX}_e{_SHAPE_EXPONENT}.pgm"
    cx, cy, radius = _video_sparkle_geometry(width, height)
    return _write_sparkle_mask(width, height, cx, cy, radius, _SHAPE_EXPONENT, path)


def image_watermark_mask(
    width: int,
    height: int,
    cache_dir: Path = _CACHE_DIR,
    *,
    off_br: Optional[tuple[float, float]] = None,
    base_radius: Optional[float] = None,
) -> Path:
    """PGM mask (white = watermark) for a ``width`` x ``height`` Nano Banana / Flow image."""
    suffix = ""
    if off_br is not None or base_radius is not None:
        ox, oy = off_br or (_DEFAULT_IMAGE_SIZE[0] - IMAGE_WATERMARK_SPARKLE.cx, _DEFAULT_IMAGE_SIZE[1] - IMAGE_WATERMARK_SPARKLE.cy)
        rb = base_radius if base_radius is not None else IMAGE_WATERMARK_SPARKLE.radius
        suffix = f"_ox{int(round(ox))}_oy{int(round(oy))}_r{int(round(rb))}"
    path = cache_dir / f"image_sparkle_{width}x{height}{suffix}_m{_IMAGE_MARGIN_PX}_e{_IMAGE_SHAPE_EXPONENT}.pgm"
    cx, cy, radius = _image_sparkle_geometry(width, height, off_br=off_br, base_radius=base_radius)
    return _write_sparkle_mask(width, height, cx, cy, radius, _IMAGE_SHAPE_EXPONENT, path)


def flow_watermark_filter(width: int = VERTICAL_720P.width, height: int = VERTICAL_720P.height) -> str:
    """``removelogo`` filter for the sparkle on a ``width`` x ``height`` video frame."""
    return f"removelogo=f='{filter_path(flow_watermark_mask(width, height))}'"


def image_watermark_filter(
    width: int = _DEFAULT_IMAGE_SIZE[0],
    height: int = _DEFAULT_IMAGE_SIZE[1],
    *,
    off_br: Optional[tuple[float, float]] = None,
    base_radius: Optional[float] = None,
) -> str:
    """``removelogo`` filter for the Gemini sparkle on a ``width`` x ``height`` image."""
    mask = image_watermark_mask(width, height, off_br=off_br, base_radius=base_radius)
    return f"removelogo=f='{filter_path(mask)}'"


def _read_pgm_gray(pgm_path: Path) -> tuple[int, int, bytes]:
    """Parse a binary P5 PGM file into ``(width, height, pixels)``."""
    data = pgm_path.read_bytes()
    idx = 0
    tokens: list[str] = []
    while len(tokens) < 4:
        while idx < len(data) and chr(data[idx]) in " \t\r\n":
            idx += 1
        if idx >= len(data):
            raise ValueError(f"Truncated PGM header in {pgm_path.name}")
        if data[idx] == ord("#"):
            while idx < len(data) and data[idx] != 10:
                idx += 1
            continue
        start = idx
        while idx < len(data) and chr(data[idx]) not in " \t\r\n":
            idx += 1
        tokens.append(data[start:idx].decode("ascii"))
    if tokens[0] != "P5":
        raise ValueError(f"Unsupported PGM format {tokens[0]!r}")
    return int(tokens[1]), int(tokens[2]), data[idx + 1:]


def _astroid_rim_score(px: bytes, pw: int, ph: int, cx: float, cy: float, r_in: float, r_out: float) -> tuple[float, float]:
    diffs: list[int] = []
    for ax, ay in _UNIT_ASTROID:
        ix = max(0, min(pw - 1, int(round(cx + r_in * ax))))
        iy = max(0, min(ph - 1, int(round(cy + r_in * ay))))
        ox = max(0, min(pw - 1, int(round(cx + r_out * ax))))
        oy = max(0, min(ph - 1, int(round(cy + r_out * ay))))
        diffs.append(px[iy * pw + ix] - px[oy * pw + ox])
    diffs.sort()
    med = float(statistics.median(diffs))
    iqm = sum(diffs[12:36]) / 24.0
    q1 = float(diffs[8])
    return med + iqm + max(-20.0, q1), med


def _crop_corner_gray(image: Path, width: int, height: int, scale: float) -> Optional[tuple[int, int, bytes]]:
    cw = min(width, max(160, int(round(192 * scale))))
    ch = min(height, max(160, int(round(192 * scale))))
    try:
        with tempfile.TemporaryDirectory() as tmpdir:
            crop_pgm = Path(tmpdir) / "corner.pgm"
            run_ffmpeg([
                "-i", str(image),
                "-vf", f"crop={cw}:{ch}:{width - cw}:{height - ch},format=gray",
                "-frames:v", "1", "-update", "1",
                str(crop_pgm),
            ])
            pw, ph, px = _read_pgm_gray(crop_pgm)
    except (subprocess.CalledProcessError, OSError, ValueError):
        return None
    if len(px) != pw * ph or pw < 64 or ph < 64:
        return None
    return pw, ph, px


def _score_rim_candidates(px: bytes, pw: int, ph: int, scale: float) -> Optional[tuple[tuple[float, float], float]]:
    best: Optional[tuple[float, float, tuple[float, float], float]] = None
    rim_margin = 2.5 * scale
    for mark in IMAGE_WATERMARK_CANDIDATES:
        base_ox = _DEFAULT_IMAGE_SIZE[0] - mark.cx
        base_oy = _DEFAULT_IMAGE_SIZE[1] - mark.cy
        for r_base in (24.0, 26.0):
            r_in = max(4.0, r_base * scale - rim_margin)
            r_out = r_base * scale + rim_margin
            for dy in range(-5, 6):
                oy = base_oy + dy
                cy = ph - oy * scale
                if cy < r_out or cy >= ph - r_out:
                    continue
                for dx in range(-5, 6):
                    ox = base_ox + dx
                    cx = pw - ox * scale
                    if cx < r_out or cx >= pw - r_out:
                        continue
                    score, med = _astroid_rim_score(px, pw, ph, cx, cy, r_in, r_out)
                    if best is None or score > best[0]:
                        best = (score, med, (ox, oy), r_base)
    if best is not None and best[0] >= 12.0 and best[1] >= 5.0:
        return best[2], best[3]
    return None


def _score_box_fallback(px: bytes, pw: int, ph: int, scale: float) -> Optional[tuple[tuple[float, float], float]]:
    best: Optional[tuple[float, tuple[float, float], float]] = None
    inner_r = max(3, int(round(6 * scale)))
    ring_r = max(inner_r + 4, int(round(28 * scale)))
    for mark in IMAGE_WATERMARK_CANDIDATES:
        ox = _DEFAULT_IMAGE_SIZE[0] - mark.cx
        oy = _DEFAULT_IMAGE_SIZE[1] - mark.cy
        cx = int(round(pw - ox * scale))
        cy = int(round(ph - oy * scale))
        if cx < ring_r or cx >= pw - ring_r or cy < ring_r or cy >= ph - ring_r:
            continue
        inner = [px[(cy + iy) * pw + (cx + ix)] for iy in range(-inner_r, inner_r + 1) for ix in range(-inner_r, inner_r + 1)]
        ring = [px[(cy + int(round(ring_r * ay))) * pw + (cx + int(round(ring_r * ax)))] for ax, ay in _UNIT_ASTROID]
        contrast = (sum(inner) / len(inner)) - (sum(ring) / len(ring))
        if best is None or contrast > best[0]:
            best = (contrast, (ox, oy), mark.radius)
    if best is not None and best[0] >= 8.0:
        return best[1], best[2]
    return None


def _write_pill_mask(
    width: int,
    height: int,
    cache_dir: Path = _CACHE_DIR,
) -> Path:
    """PGM mask covering Nano Banana 2.1's bottom-right rounded ``AI`` pill badge."""
    scale = min(width, height) / IMAGE_WATERMARK_BASE_SHORT
    path = cache_dir / f"image_ai_pill_{width}x{height}.pgm"
    if path.exists():
        return path
    x0 = max(0, int(round(width - 85.0 * scale)))
    x1 = min(width - 1, int(round(width - 25.0 * scale)))
    y0 = max(0, int(round(height - 71.0 * scale)))
    y1 = min(height - 1, int(round(height - 29.0 * scale)))
    cy = 0.5 * (y0 + y1)
    r = max(1.0, 0.5 * (y1 - y0))
    cx_l = x0 + r
    cx_r = x1 - r
    pixels = bytearray(width * height)
    for y in range(max(0, y0 - 2), min(height, y1 + 3)):
        for x in range(max(0, x0 - 2), min(width, x1 + 3)):
            if x < cx_l:
                inside = (x - cx_l) ** 2 + (y - cy) ** 2 <= r ** 2
            elif x > cx_r:
                inside = (x - cx_r) ** 2 + (y - cy) ** 2 <= r ** 2
            else:
                inside = y0 <= y <= y1
            if inside:
                pixels[y * width + x] = 255
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_bytes(f"P5\n{width} {height}\n255\n".encode("ascii") + bytes(pixels))
    tmp.replace(path)
    return path


def _has_ai_pill_badge(px: bytes, pw: int, ph: int, scale: float) -> bool:
    """Detect whether the bottom-right ``AI`` pill badge stands out from its surrounding ring."""
    x0 = max(2, int(round(pw - 82.0 * scale)))
    x1 = min(pw - 3, int(round(pw - 28.0 * scale)))
    y0 = max(6, int(round(ph - 68.0 * scale)))
    y1 = min(ph - 3, int(round(ph - 32.0 * scale)))
    if x1 <= x0 + 4 or y1 <= y0 + 4:
        return False
    inner = [px[y * pw + x] for y in range(y0 + 3, y1 - 2) for x in range(x0 + 4, x1 - 3)]
    ring_y_top = max(0, y0 - 12)
    ring_y_bot = max(ring_y_top + 1, y0 - 3)
    ring = [px[y * pw + x] for y in range(ring_y_top, ring_y_bot) for x in range(x0, x1 + 1)]
    if not inner or not ring:
        return False
    ring_mean = sum(ring) / len(ring)
    return max(abs(max(inner) - ring_mean), abs(min(inner) - ring_mean)) >= 14.0


def _detect_image_sparkle_geometry(image: Path, width: int, height: int) -> tuple[tuple[float, float], float, bool]:
    """Locate the bottom-right Gemini sparkle and detect any Nano Banana 2.1 ``AI`` pill badge."""
    default_mark = IMAGE_WATERMARK_SPARKLE_BELUGA
    default_off = (_DEFAULT_IMAGE_SIZE[0] - default_mark.cx, _DEFAULT_IMAGE_SIZE[1] - default_mark.cy)
    scale = min(width, height) / IMAGE_WATERMARK_BASE_SHORT
    corner = _crop_corner_gray(image, width, height, scale)
    if corner is None:
        return default_off, default_mark.radius, False
    pw, ph, px = corner
    sparkle = (
        _score_rim_candidates(px, pw, ph, scale)
        or _score_box_fallback(px, pw, ph, scale)
        or (default_off, default_mark.radius)
    )
    return sparkle[0], sparkle[1], _has_ai_pill_badge(px, pw, ph, scale)


def _probe_or_default(media: Path, fallback: tuple[int, int]) -> tuple[int, int]:
    try:
        return probe_dimensions(media)
    except (subprocess.CalledProcessError, OSError, ValueError) as exc:
        logger.warning("Không đọc được kích thước %s, dùng mặt nạ %dx%d: %s", Path(media).name, *fallback, exc)
        return fallback


def flow_watermark_filter_for(video: Path) -> str:
    """Same, sized to ``video`` (falls back to 720x1280 when it cannot be probed)."""
    width, height = _probe_or_default(video, (VERTICAL_720P.width, VERTICAL_720P.height))
    return flow_watermark_filter(width, height)


def image_watermark_filter_for(image: Path) -> str:
    """Same, sized to ``image`` and centered on its detected sparkle and optional ``AI`` pill."""
    width, height = _probe_or_default(image, _DEFAULT_IMAGE_SIZE)
    off_br, base_radius, has_pill = _detect_image_sparkle_geometry(Path(image), width, height)
    sparkle = image_watermark_filter(width, height, off_br=off_br, base_radius=base_radius)
    if not has_pill:
        return sparkle
    pill_mask = _write_pill_mask(width, height)
    return f"{sparkle},removelogo=f='{filter_path(pill_mask)}'"


def remove_image_watermark(src: Path, dst: Optional[Path] = None) -> Path:
    """Erase the corner Gemini sparkle from an image file (in-place when ``dst`` is omitted)."""
    src = Path(src)
    target = Path(dst) if dst is not None else src
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_name(f".{target.stem}.clean_tmp{target.suffix}")
    quality_args = ["-q:v", "2"] if target.suffix.lower() in (".jpg", ".jpeg") else []
    try:
        run_ffmpeg([
            "-i", str(src),
            "-vf", image_watermark_filter_for(src),
            "-frames:v", "1",
            "-update", "1",
            *quality_args,
            str(tmp),
        ])
        tmp.replace(target)
    except Exception:
        tmp.unlink(missing_ok=True)
        raise
    return target


def remove_video_watermark(
    src: Path,
    dst: Optional[Path] = None,
    encode: EncodeProfile = DEFAULT_ENCODE,
) -> Path:
    """Erase the corner Flow/Gemini sparkle from a video clip while preserving audio."""
    src = Path(src)
    target = Path(dst) if dst is not None else src
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_name(f".{target.stem}.clean_tmp{target.suffix}")
    try:
        run_ffmpeg([
            "-i", str(src),
            "-vf", flow_watermark_filter_for(src),
            *encode.video_args(),
            "-c:a", "copy",
            *encode.container_args(),
            "-movflags", "+faststart",
            str(tmp),
        ])
        tmp.replace(target)
    except Exception:
        tmp.unlink(missing_ok=True)
        raise
    return target


__all__ = [
    "flow_watermark_filter",
    "flow_watermark_filter_for",
    "flow_watermark_mask",
    "image_watermark_filter",
    "image_watermark_filter_for",
    "image_watermark_mask",
    "remove_image_watermark",
    "remove_video_watermark",
]
