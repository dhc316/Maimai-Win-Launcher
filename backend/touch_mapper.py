"""Exclusive touch input. Geometry adapted from MuNET-OSS/AquaMai
TouchSensorMapper.cs (Apache-2.0), translated to absolute canvas coordinates.
"""

from time import perf_counter
from typing import NamedTuple

from .touch_serial import TOUCH_ZONES, mask_to_zones


_POLYGONS = (
    # A1
    ((936, 39), (1031, 76), (1146, 144), (994, 349),
     (931, 349), (835, 308), (786, 260), (821, 11)),
    # A2
    ((1352, 393), (1394, 487), (1430, 619), (1182, 654),
     (1133, 606), (1091, 511), (1091, 442), (1293, 292)),
    # A3
    ((1397, 936), (1361, 1032), (1293, 1150), (1092, 999),
     (1092, 930), (1133, 834), (1181, 786), (1429, 820)),
    # A4
    ((1046, 1351), (953, 1393), (823, 1427), (786, 1175),
     (834, 1127), (930, 1092), (998, 1092), (1150, 1292)),
    # A5
    ((395, 1351), (488, 1393), (618, 1427), (654, 1175),
     (607, 1127), (511, 1092), (443, 1092), (291, 1293)),
    # A6
    ((48, 935), (84, 1031), (149, 1150), (349, 999),
     (349, 929), (312, 833), (264, 785), (16, 820)),
    # A7
    ((94, 392), (52, 486), (16, 618), (264, 653),
     (313, 605), (349, 510), (349, 442), (148, 291)),
    # A8
    ((505, 39), (410, 76), (295, 149), (448, 349),
     (510, 349), (606, 308), (654, 260), (619, 11)),
    # B1
    ((720, 424), (798, 346), (929, 401), (929, 511),
     (900, 541), (790, 541), (720, 476)),
    # B2
    ((1017, 720), (1095, 643), (1040, 511), (930, 511),
     (900, 541), (900, 650), (965, 720)),
    # B3
    ((1020, 721), (1098, 799), (1040, 929), (930, 929),
     (900, 901), (900, 792), (965, 721)),
    # B4
    ((721, 1013), (808, 1099), (929, 1041), (929, 930),
     (898, 901), (792, 901), (721, 966)),
    # B5
    ((720, 1013), (633, 1099), (512, 1041), (512, 930),
     (543, 901), (649, 901), (720, 966)),
    # B6
    ((427, 721), (349, 799), (407, 929), (512, 929),
     (542, 901), (542, 792), (482, 721)),
    # B7
    ((427, 720), (345, 638), (400, 511), (510, 511),
     (540, 541), (540, 650), (482, 720)),
    # B8
    ((720, 424), (642, 346), (511, 401), (511, 511),
     (540, 541), (650, 541), (720, 476)),
    # C1
    ((720, 583), (780, 583), (860, 663), (860, 783),
     (780, 863), (720, 863), (720, 583)),
    # C2
    ((720, 863), (660, 863), (579, 782), (580, 664),
     (660, 583), (720, 583), (720, 863)),
    # D1
    ((620, 11), (670, 8), (720, 6), (770, 8),
     (820, 11), (785, 259), (720, 194), (655, 259)),
    # D2
    ((1148, 144), (1182, 176), (1220, 211), (1254, 248),
     (1290, 291), (1091, 441), (1091, 349), (995, 349)),
    # D3
    ((1430, 620), (1433, 668), (1435, 720), (1433, 770),
     (1429, 819), (1182, 785), (1247, 720), (1182, 655)),
    # D4
    ((1292, 1151), (1260, 1187), (1225, 1225), (1188, 1259),
     (1151, 1291), (1000, 1092), (1092, 1092), (1092, 1000)),
    # D5
    ((820, 1427), (772, 1430), (720, 1432), (670, 1430),
     (621, 1427), (655, 1175), (720, 1240), (785, 1175)),
    # D6
    ((290, 1292), (254, 1260), (216, 1225), (182, 1188),
     (150, 1151), (349, 1000), (349, 1092), (441, 1092)),
    # D7
    ((15, 819), (12, 771), (10, 719), (12, 669),
     (16, 620), (263, 654), (198, 719), (263, 784)),
    # D8
    ((149, 290), (181, 254), (216, 216), (253, 182),
     (294, 150), (447, 349), (349, 349), (349, 441)),
    # E1
    ((607, 308), (720, 195), (833, 308), (720, 421)),
    # E2
    ((930, 350), (930, 510), (1090, 510), (1090, 350),
     (930, 350)),
    # E3
    ((1020, 720), (1133, 607), (1246, 720), (1133, 833)),
    # E4
    ((930, 930), (930, 1090), (1090, 1090), (1090, 930),
     (930, 930)),
    # E5
    ((607, 1126), (720, 1013), (833, 1126), (720, 1239)),
    # E6
    ((350, 930), (350, 1090), (510, 1090), (510, 930),
     (350, 930)),
    # E7
    ((200, 720), (313, 607), (426, 720), (313, 833)),
    # E8
    ((350, 350), (350, 510), (510, 510), (510, 350),
     (350, 350)),
)


def _intersects(points, x, y, radius):
    inside = False
    r2 = radius * radius
    x0, y0 = points[-1]
    for x1, y1 in points:
        dx, dy = x1 - x0, y1 - y0
        px, py = x - x0, y - y0
        if radius > 0:
            if px * px + py * py <= r2:
                return True
            # Interior projection only: endpoints handled above, including
            # the repeated closing vertex of C1/C2 and the square sensors.
            length2 = dx * dx + dy * dy
            if 0 < px * dx + py * dy < length2 and (px * dy - py * dx) ** 2 <= r2 * length2:
                return True
        if (y0 > y) != (y1 > y) and px < dx * py / dy:
            inside = not inside
        x0, y0 = x1, y1
    return inside


class TouchSensorMapper:
    def __init__(self, min_x=18432, min_y=0, max_x=0, max_y=32767, radius=20,
                 flip=True, a=0, b=25, c=0, d=0, e=30):
        if min_x == max_x or min_y == max_y:
            raise ValueError("Empty touch coordinate range")
        self.min_x, self.min_y = min_x, min_y
        self.width, self.height = max_x - min_x, max_y - min_y
        self.flip = flip
        extra = dict(A=a, B=b, C=c, D=d, E=e)
        self._sensors = []
        for i, (name, polygon) in enumerate(zip(TOUCH_ZONES, _POLYGONS, strict=True)):
            r = max(0, radius + extra[name[0]])
            xs, ys = zip(*polygon)
            self._sensors.append((min(xs)-r, max(xs)+r, min(ys)-r, max(ys)+r, polygon, r, 1 << i))

    def parse_touch_point(self, x, y) -> int:
        x = (x - self.min_x) * 1440 / self.width
        y = (y - self.min_y) * 1440 / self.height
        if not (0 <= x <= 1440 and 0 <= y <= 1440):
            return 0
        if self.flip:
            x, y = y, x
        mask = 0
        for left, right, top, bottom, points, r, bit in self._sensors:
            if left <= x <= right and top <= y <= bottom and _intersects(points, x, y, r):
                mask |= bit
        return mask


class TouchUpdate(NamedTuple):
    x: int
    y: int
    finger_id: int
    is_pressed: bool


class ExclusiveTouchTracker:
    """Per-connection finger state. Frames replace contacts; deltas do not."""

    def __init__(self, mapper=None, *, timeout_ms=None, clock=perf_counter):
        self.mapper = mapper or TouchSensorMapper()
        self._timeout = None if timeout_ms is None else timeout_ms / 1000
        self.timestamp = clock
        self.reset()

    def reset(self):
        self._contacts = {}
        self.mask = 0

    def _commit(self):
        previous = self.mask
        self.mask = 0
        for bits, _ in self._contacts.values():
            self.mask |= bits
        return mask_to_zones(self.mask & ~previous), mask_to_zones(self.mask)

    def expired_since(self, updated):
        return self._timeout is not None and self.timestamp() - updated > self._timeout

    def expire(self):
        now = self.timestamp()
        if self._timeout is not None:
            for finger, (_, updated) in list(self._contacts.items()):
                if now - updated > self._timeout:
                    del self._contacts[finger]
        return self._commit()

    def _apply(self, updates):
        now = self.timestamp()
        for x, y, finger, pressed in updates:
            if not 0 <= finger < 256:
                continue
            if pressed:
                self._contacts[finger] = self.mapper.parse_touch_point(x, y), now
            else:
                self._contacts.pop(finger, None)
        return self._commit()

    def handle_finger(self, x, y, finger_id, is_pressed):
        return self._apply([(x, y, finger_id, is_pressed)])

    def handle_releases(self, updates):
        return self._apply(u for u in updates if not u[3])

    def handle_frame(self, updates):
        self._contacts.clear()
        return self._apply(updates)
