"""Fitting crops to the sequence format. Pure, so it is testable on its own.

Used by the commands (a new clip gets a frame that fills the format; changing the
format refits every clip) and by the MCP `set_crop` tool.

A crop is fractions of the source frame. For it to fill the output without bars or
stretching, its shape in pixels must match the format: ``w*W / (h*H) == out_w / out_h``.
"""

from __future__ import annotations

FORMAT_SIZES: dict[str, tuple[int, int]] = {
    "16:9": (3840, 2160),
    "9:16": (2160, 3840),
    "1:1": (2160, 2160),
    "4:5": (2160, 2700),
}

# Shapes closer than this count as matching.
SHAPE_TOLERANCE = 0.02


def _r(x: float) -> float:
    return round(x, 4)


def snap_crop(
    size: tuple[int, int],
    output: tuple[int, int],
    x: float | None = None,
    y: float | None = None,
    w: float | None = None,
    h: float | None = None,
) -> tuple[dict[str, float], str | None]:
    """Return ``(crop, note)``. Missing sides follow the format's shape; missing x/y centre it.

    ``note`` explains anything adjusted, or a shape that doesn't match the format.
    """
    src_w, src_h = size
    shape = output[0] / output[1]
    # h for a given w (and back) so that the crop's pixel shape equals the output's.
    h_for = lambda w_: w_ * src_w / (src_h * shape)  # noqa: E731
    w_for = lambda h_: h_ * src_h * shape / src_w  # noqa: E731
    notes: list[str] = []

    if w is None and h is None:
        w, h = 1.0, h_for(1.0)
        if h > 1:
            w, h = w_for(1.0), 1.0
    elif h is None:
        assert w is not None
        h = h_for(w)
        if h > 1:
            w, h = w_for(1.0), 1.0
            notes.append(f"w was reduced to {_r(w)}: a {output[0]}×{output[1]} frame that wide doesn't fit the shot")
    elif w is None:
        w = w_for(h)
        if w > 1:
            w, h = 1.0, h_for(1.0)
            notes.append(f"h was reduced to {_r(h)}: a {output[0]}×{output[1]} frame that tall doesn't fit the shot")
    else:
        actual = (w * src_w) / (h * src_h)
        if abs(actual / shape - 1) > SHAPE_TOLERANCE:
            notes.append(
                f"This frame's shape ({actual:.3f}:1) doesn't match the {output[0]}×{output[1]} format "
                f"({shape:.3f}:1), so the export won't fill it exactly. Give only w or h to match it."
            )

    w, h = _r(min(w, 1.0)), _r(min(h, 1.0))
    cx = (1 - w) / 2 if x is None else x
    cy = (1 - h) / 2 if y is None else y
    nx, ny = min(max(cx, 0.0), 1 - w), min(max(cy, 0.0), 1 - h)
    if x is not None and abs(nx - x) > 1e-4 or y is not None and abs(ny - y) > 1e-4:
        notes.append("The frame was moved to stay inside the shot")
    return {"x": _r(nx), "y": _r(ny), "w": w, "h": h}, ("; ".join(notes) or None)


def full_crop(size: tuple[int, int], output: tuple[int, int]) -> dict[str, float]:
    """The largest centred frame of the output's shape."""
    return snap_crop(size, output)[0]


def same_shape(a: tuple[int, int], b: tuple[int, int]) -> bool:
    return abs((a[0] / a[1]) / (b[0] / b[1]) - 1) <= 1e-3


def refit(
    size: tuple[int, int], crop: dict[str, float], old: tuple[int, int], new: tuple[int, int]
) -> dict[str, float]:
    """Fit a crop made for the ``old`` output shape to the ``new`` one.

    Keeps its centre and how far it is zoomed in against the largest frame of its old
    shape, so 16:9 → 9:16 → 16:9 comes back to (nearly) the same frame.
    """
    before = full_crop(size, old)
    after = full_crop(size, new)
    zoom = min(1.0, max(crop["w"] / before["w"], crop["h"] / before["h"]))
    w, h = _r(after["w"] * zoom), _r(after["h"] * zoom)
    cx, cy = crop["x"] + crop["w"] / 2, crop["y"] + crop["h"] / 2
    x = min(max(cx - w / 2, 0.0), 1 - w)
    y = min(max(cy - h / 2, 0.0), 1 - h)
    return {"x": _r(x), "y": _r(y), "w": w, "h": h}
