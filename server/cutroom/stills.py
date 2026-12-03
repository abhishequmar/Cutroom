"""Full-resolution stills from the original file, to check a crop's sharpness.

The preview only shows proxies, so a tight crop can look fine there and soft in the
export. ``check_frame`` pulls one frame from the original at the clip's source time,
applies the crop (fractions of the upright frame; FFmpeg turns rotated footage
upright before filters run), and reports how much the export will enlarge it.

Two pictures are written in one FFmpeg run: the crop at full size, and a smaller
view (at most ``VIEW_MAX`` pixels on its long side) that Claude can look at.
"""

from __future__ import annotations

import os
import re
import subprocess
from pathlib import Path

from .media.ffmpeg import Tools, _base
from .models import Clip, Crop, Format

STILL_PREFIX = "still-"
VIEW_MAX = 1568
# Enlarging by more than this shows as softness in the export.
SOFT_SCALE = 1.25
KEEP_STILLS = 12
TIMEOUT = 180


def source_time(clip: Clip, at: float | None) -> float:
    """Seconds in the source for ``at`` timeline seconds into the clip (default: its middle)."""
    if at is None:
        return clip.in_ + clip.source_length / 2
    # Stay a frame short of the out point so there is always a frame to pull.
    return min(clip.source_at(max(0.0, at)), max(clip.in_, clip.out - 0.04))


def crop_pixels(size: tuple[int, int], crop: Crop) -> tuple[int, int]:
    return round(size[0] * crop.w), round(size[1] * crop.h)


def report(size: tuple[int, int], crop: Crop, fmt: Format) -> dict:
    """How the crop compares to the output: its pixel size and how much it is enlarged."""
    cw, ch = crop_pixels(size, crop)
    scale = max(fmt.width / cw, fmt.height / ch)
    out: dict = {
        "sourceSize": list(size),
        "cropPixels": [cw, ch],
        "outputSize": [fmt.width, fmt.height],
        "scale": round(scale, 2),
    }
    if scale > SOFT_SCALE:
        out["warning"] = (
            f"The crop is {cw}×{ch} px of the original, so filling {fmt.width}×{fmt.height} "
            f"enlarges it {scale:.1f}×. Expect it to look soft; widen the crop to keep it sharp."
        )
    else:
        out["sharpness"] = f"The crop is {cw}×{ch} px of the original, enough for {fmt.width}×{fmt.height}."
    return out


def still_name(clip_id: str, seconds: float, view: bool = False) -> str:
    return f"{STILL_PREFIX}{clip_id}-{round(seconds * 1000)}{'-view' if view else ''}.jpg"


def is_still_name(name: str) -> bool:
    return re.fullmatch(rf"{STILL_PREFIX}[A-Za-z0-9_-]+-\d+(-view)?\.jpg", name) is not None


def crop_filter(crop: Crop) -> str:
    if crop == Crop():
        return "null"
    # Even sizes keep every JPEG and YUV path happy.
    return (
        f"crop=trunc(iw*{crop.w:.6f}/2)*2:trunc(ih*{crop.h:.6f}/2)*2:"
        f"trunc(iw*{crop.x:.6f}):trunc(ih*{crop.y:.6f})"
    )


def still_command(tools: Tools, src: Path, seconds: float, crop: Crop, full: Path, view: Path) -> list[str]:
    graph = (
        f"[0:v]{crop_filter(crop)},split[a][b];"
        f"[b]scale=w='min({VIEW_MAX},iw)':h='min({VIEW_MAX},ih)':force_original_aspect_ratio=decrease[v]"
    )
    return [
        *_base(tools), "-ss", f"{seconds:.3f}", "-i", str(src), "-filter_complex", graph,
        "-map", "[a]", "-frames:v", "1", "-q:v", "2", "-f", "image2", str(full),
        "-map", "[v]", "-frames:v", "1", "-q:v", "3", "-f", "image2", str(view),
    ]  # fmt: skip


def prune(folder: Path, keep: int = KEEP_STILLS) -> None:
    """Keep only the newest stills in a clip's cache folder."""
    stills = sorted(
        (p for p in folder.glob(f"{STILL_PREFIX}*.jpg") if not p.stem.endswith("-view")),
        key=lambda p: p.stat().st_mtime,
        reverse=True,
    )
    for old in stills[keep:]:
        for p in (old, old.with_name(old.stem + "-view.jpg")):
            p.unlink(missing_ok=True)


def run(cmd: list[str]) -> None:
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) | getattr(subprocess, "BELOW_NORMAL_PRIORITY_CLASS", 0)
    res = subprocess.run(
        cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=TIMEOUT,
        creationflags=flags if os.name == "nt" else 0,
    )  # fmt: skip
    if res.returncode != 0:
        lines = [ln for ln in res.stderr.splitlines() if ln.strip()]
        raise RuntimeError(lines[-1][:300] if lines else f"FFmpeg stopped with code {res.returncode}")
