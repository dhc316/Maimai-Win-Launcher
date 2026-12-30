"""Integer cabinet coordinates; right and bottom denote outer edges."""

from dataclasses import dataclass
from math import isqrt, sqrt


# Physical reference sizes only. Calibration always uses the saved per-player
# logical screen, even when a preset is forced on a different monitor.
DISPLAY_PRESETS = {
    "auto": (None, 0, 0, "自动识别"),
    "1080p_1p": (False, 1080, 1920, "1080P 单屏"),
    "2k_1p": (False, 1440, 2560, "2K 单屏"),
    "4k_1p": (False, 2160, 3840, "4K 单屏"),
    "1080p_2p": (True, 2160, 1920, "1080P 双屏"),
    "2k_2p": (True, 2880, 2560, "2K 双屏"),
    "4k_2p": (True, 4320, 3840, "4K 双屏"),
}


@dataclass(frozen=True, slots=True)
class Rect:
    x: int
    y: int
    width: int
    height: int

    @property
    def right(self) -> int:
        return self.x + self.width

    @property
    def bottom(self) -> int:
        return self.y + self.height

    @property
    def area(self) -> int:
        return self.width * self.height

    def to_dict(self) -> dict:
        return {"x": self.x, "y": self.y, "width": self.width, "height": self.height}

    @classmethod
    def from_dict(cls, data: dict) -> "Rect":
        return cls(data["x"], data["y"], data["width"], data["height"])

    def offset(self, dx: int, dy: int) -> "Rect":
        return Rect(self.x + dx, self.y + dy, self.width, self.height)


def point_in_circle(px: float, py: float, cx: float, cy: float, r: float) -> bool:
    return r >= 0 and (px - cx) ** 2 + (py - cy) ** 2 <= r ** 2


def rect_in_circle(rect: Rect, cx: float, cy: float, radius: float, margin: int = 0) -> bool:
    return all(
        point_in_circle(x, y, cx, cy, radius - margin)
        for x in (rect.x, rect.right)
        for y in (rect.y, rect.bottom)
    )


def compute_circle_inscribed_square(
    cx: int, cy: int, radius: int, margin: int = 16, *, grid: int = 1,
) -> Rect:
    r = radius - margin
    if r < 2:
        raise ValueError("Effective radius too small")
    half = isqrt(r * r // 2)
    # At integer zoom, align both edges to logical pixels (370 -> 740 at 2x).
    if 1 < grid <= half:
        half -= half % grid
    return Rect(cx - half, cy - half, 2 * half, 2 * half)


def compute_circle_inscribed_4_3(cx: int, cy: int, radius: int, margin: int = 16) -> Rect:
    r = radius - margin
    if r < 2:
        raise ValueError("Effective radius too small")
    # Round both legs of the 3:4:5 half-diagonal triangle inward.
    half_w, half_h = 4 * r // 5, 3 * r // 5
    return Rect(cx - half_w, cy - half_h, 2 * half_w, 2 * half_h)


def compute_circle_inscribed_wide(
    cx: int, cy: int, radius: int, margin: int = 16,
    aspect_w: int = 16, aspect_h: int = 9,
) -> Rect:
    r = radius - margin
    if min(aspect_w, aspect_h) <= 0 or r < 2:
        raise ValueError("Invalid aspect or effective radius")
    width = isqrt((2 * r * aspect_w) ** 2 // (aspect_w ** 2 + aspect_h ** 2))
    height = width * aspect_h // aspect_w
    if min(width, height) < 1:
        raise ValueError("Aspect does not fit at pixel resolution")
    # Odd sizes put the farthest corner half a pixel beyond the ideal edge.
    # Keep the original height when possible, trimming only the excess width.
    half_h = (height + 1) // 2
    max_half_w = isqrt(r * r - 1 - half_h ** 2)
    if max_half_w < 1:
        raise ValueError("No safe rectangle at this aspect")
    width = min(width, 2 * max_half_w)
    return Rect(cx - (width + 1) // 2, cy - half_h, width, height)


def compute_zones(config: dict, monitor: dict, hud_visible: bool = True) -> dict:
    dx, dy = monitor.get("left", 0), monitor.get("top", 0)
    mw, mh = monitor["width"], monitor["height"]
    if min(mw, mh) < 1:
        raise ValueError("Monitor dimensions must be positive")
    screen = config.get("screen", {})
    sw, sh = screen.get("width", 1080), screen.get("height", 1920)
    if min(sw, sh) < 1:
        raise ValueError("Logical dimensions must be positive")
    preset = config.get("display_preset", "auto")
    side = config.get("dual_primary_side", "left")
    dual = DISPLAY_PRESETS[preset][0]
    if dual is None:
        dual = mw > mh and mw / mh <= 1.35
    players = 2 if dual else 1
    # Round the half width only once. An odd spare pixel remains outside
    # the stage, never between the two playing surfaces.
    available = mw // players
    if not available:
        raise ValueError("Monitor too narrow for dual-screen mode")
    if available * sh <= mh * sw:
        cw, ch = available, max(1, round(available * sh / sw))
    else:
        cw, ch = max(1, round(mh * sw / sh)), mh
    scale = cw / sw
    sx, oy = (mw - players * cw) // 2, (mh - ch) // 2
    stage = Rect(sx, oy, players * cw, ch)
    ox = sx + cw if dual and side == "right" else sx
    canvas = Rect(ox, oy, cw, ch)

    def _scale_rect(rect: Rect) -> Rect:
        x1 = min(max(ox, ox + round(rect.x * scale)), canvas.right - 1)
        y1 = min(max(oy, oy + round(rect.y * scale)), canvas.bottom - 1)
        x2 = min(max(x1 + 1, ox + round(rect.right * scale)), canvas.right)
        y2 = min(max(y1 + 1, oy + round(rect.bottom * scale)), canvas.bottom)
        return Rect(x1, y1, x2 - x1, y2 - y1)

    full = _scale_rect(Rect.from_dict(config["top_zone"]))
    dock_h = max(1, min(round(config["dock_bar"]["height"] * scale), full.height - 1))
    reserved = dock_h if hud_visible and full.height > 1 else 0
    source = config["bottom_circle"]
    radius = max(20, round(source["radius"] * scale))
    cx = ox + round(source["cx"] * scale)
    cy = oy + round(source["cy"] * scale)
    # Independent rounding can push a tangent circle one pixel past the canvas.
    if 2 * radius <= cw:
        cx = min(max(cx, ox + radius), canvas.right - radius)
    if 2 * radius <= ch:
        cy = min(max(cy, oy + radius), canvas.bottom - radius)
    margin = min(max(0, round(source.get("margin", 16) * scale)), radius - 4)
    circle = dict(cx=cx, cy=cy, radius=radius, margin=margin)
    rects = {
        "canvas": canvas,
        "dock_bar": Rect(full.x, full.y, full.width, dock_h),
        "top_full": full,
        "top": Rect(full.x, full.y + reserved, full.width, full.height - reserved),
        "circle_4_3": compute_circle_inscribed_4_3(**circle),
        "circle_square": compute_circle_inscribed_square(
            **circle, grid=int(scale) if scale.is_integer() else 1),
        "circle_wide": compute_circle_inscribed_wide(**circle),
    }
    circles = {"bottom_circle": circle}
    if dual:
        shift = cw if side == "left" else -cw
        secondary = {"secondary_" + key: rect.offset(shift, 0)
                     for key, rect in rects.items() if key != "dock_bar"}
        secondary["secondary_top"] = full.offset(shift, 0)
        rects.update(secondary)
        circles["secondary_bottom_circle"] = dict(circle, cx=cx + shift)
    rects["stage"] = stage
    rects["desktop_full"] = Rect(0, 0, mw, mh)
    relative = {key: rect.to_dict() for key, rect in rects.items()}
    absolute = {key: rect.offset(dx, dy).to_dict() for key, rect in rects.items()}
    for key, c in circles.items():
        relative[key] = c
        absolute[key] = dict(c, cx=c["cx"] + dx, cy=c["cy"] + dy)
    return {
        "monitor": monitor.copy(), "relative": relative, "absolute": absolute,
        "scale": scale, "logical_screen": {"width": sw, "height": sh},
        "is_dual_screen": dual, "display_preset": preset, "primary_side": side,
        "stage_logical": {"width": players * sw, "height": sh},
    }


def _overlap(a: Rect, b: Rect) -> int:
    w = min(a.right, b.right) - max(a.x, b.x)
    h = min(a.bottom, b.bottom) - max(a.y, b.y)
    return max(w, 0) * max(h, 0)


def classify_window_zone(win_rect: Rect, zones: dict, tolerance: int = 12) -> tuple[str, bool]:
    absolute = zones["absolute"]
    tolerance = round(tolerance * zones.get("scale", 1.0))
    # Exact secondary containment takes priority over the primary frame
    # tolerance near the seam. Preserve the old primary classification margin.
    for prefix in (("secondary_", "") if zones.get("is_dual_screen") else ("",)):
        top = Rect.from_dict(absolute[prefix + "top"])
        pad = 0 if prefix else tolerance
        if (win_rect.x >= top.x - pad and win_rect.y >= top.y - pad
                and win_rect.right <= top.right + pad and win_rect.bottom <= top.bottom + pad):
            return prefix + "top", False
        c = absolute[prefix + "bottom_circle"]
        margin = 0 if prefix else c["margin"] // 2
        if rect_in_circle(win_rect, c["cx"], c["cy"], c["radius"], margin):
            if win_rect.width * 100 <= win_rect.height * 115:
                return prefix + "circle_square", False
            if win_rect.width * 100 <= win_rect.height * 155:
                return prefix + "circle_4_3", False
            return prefix + "circle_wide", False
    return "occluded", True


def fit_rect_into_zone(
    win_rect: Rect, zone_rect: Rect, min_w: int = 240, min_h: int = 160,
) -> Rect:
    z = zone_rect
    w = min(z.width, max(win_rect.width, min_w))
    h = min(z.height, max(win_rect.height, min_h))
    if not _overlap(win_rect, z):
        return Rect(z.x + (z.width - w) // 2, z.y + (z.height - h) // 2, w, h)
    x = min(max(win_rect.x, z.x), z.right - w)
    y = min(max(win_rect.y, z.y), z.bottom - h)
    return Rect(x, y, w, h)


def _split(start: int, length: int, parts: int, gap: int):
    if parts > 1:
        gap = min(gap, (length - parts) // (parts - 1))
    usable = length - gap * (parts - 1)
    for i in range(parts):
        a = i * usable // parts
        b = (i + 1) * usable // parts
        yield start + a + i * gap, b - a


def tile_rects_in_zone(count: int, zone_rect: Rect, gap: int = 6) -> list[Rect]:
    if count <= 0:
        return []
    z = zone_rect
    if min(z.width, z.height) <= 0 or count > z.area or gap < 0:
        raise ValueError("Cannot tile positive rectangles with these constraints")
    if count == 2:
        rows = 1 if z.width > z.height else 2
    else:
        rows = round(sqrt(count * z.height / z.width))
    # Limit rows so every cell has at least one pixel on both axes.
    rows = max((count + z.width - 1) // z.width, min(rows, count, z.height))
    per_row, extra = divmod(count, rows)
    tiles = []
    for i, (y, height) in enumerate(_split(z.y, z.height, rows, gap)):
        columns = per_row + (i < extra)
        for x, width in _split(z.x, z.width, columns, gap):
            tiles.append(Rect(x, y, width, height))
    return tiles
