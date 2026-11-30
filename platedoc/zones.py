"""Measurement-zone plan (测区) for the bench/fixture use of issued plates.

The plate is a transparent-backed practice sheet bound along its LEFT edge
(装订边, binding edge).  Columns of COLUMN_PX are counted from the binding
edge, 1-based.  A zone plan names columns that are approved *measurement*
zones; every measurement column automatically gets a mirror twin column on
the far side which is observation-only (观察区).  In the design the two
columns look exactly alike (左右两列镜像相同), so neither the artwork nor a
left/right note in the publication can tell the head which one it is over --
only the registered geometry plus live face evidence can.

Each zone carries its *orientation in the original plate* (各测区在原片的朝向):
a local frame (origin, u, v) and its handedness.  The mirror twin's frame is
the mirror image, so its handedness is -1.

Zones are registration data only; they never alter plate pixels, and in
particular never touch the protected colour-discrimination patches.
"""
from .content import PLATE_W, PLATE_H

BINDING_EDGE = "left"
COLUMN_PX = 96                      # 3 blocks per column
ZONE_BAND = (320, 560)              # vertical band kept clear of protected patches

# Default plan: the second column from the binding edge is the blue
# measurement zone (原片距装订边第二列是蓝色测量区).
DEFAULT_ZONE_PLAN = [
    {"name": "blue", "role": "measure", "column": 2},
]

FIXTURE_W, FIXTURE_H = PLATE_W, PLATE_H     # sheet seats 1:1 in the fixture


def column_count():
    return PLATE_W // COLUMN_PX


def zone_rect(column, band=ZONE_BAND):
    """Pixel rect [x0,y0,x1,y1] of a 1-based column from the binding edge."""
    x0 = (column - 1) * COLUMN_PX
    return [x0, band[0], x0 + COLUMN_PX, band[1]]


def mirror_column(column):
    """Column that is the left-right mirror of `column` about the plate centre."""
    return column_count() + 1 - column


def build_zones(plan=None):
    """Expand a plan into measure zones + their mirror (observe) twins.

    Returns a list of zone dicts with rect, frame (orientation in the
    original plate) and handedness.
    """
    plan = DEFAULT_ZONE_PLAN if plan is None else plan
    zones = []
    for z in plan:
        col = z["column"]
        rect = zone_rect(col)
        zones.append({
            "name": z["name"],
            "role": z.get("role", "measure"),
            "column_from_binding": col,
            "rect": rect,
            "frame": {"origin": [rect[0], rect[1]], "u": [1, 0], "v": [0, 1],
                      "handedness": 1},
            "mirror_of": None,
        })
        mcol = mirror_column(col)
        mrect = zone_rect(mcol)
        zones.append({
            "name": z["name"],
            "role": "observe",
            "column_from_binding": mcol,
            "rect": mrect,
            # mirrored frame: origin at the corner nearest the outer edge,
            # u points away from that edge (i.e. towards -x in the original)
            "frame": {"origin": [mrect[2], mrect[1]], "u": [-1, 0],
                      "v": [0, 1], "handedness": -1},
            "mirror_of": z["name"],
        })
    return zones


def zone_at(zones, ox, oy):
    """The zone containing original-plate point (ox,oy), or None."""
    for z in zones:
        x0, y0, x1, y1 = z["rect"]
        if x0 <= ox < x1 and y0 <= oy < y1:
            return z
    return None


def seat_transform(face):
    """Registered fixture->original map T_face for a correctly seated sheet.

    The fixture slot seats the sheet corner at the fixture origin with the
    binding edge on the fixture's left.  Front-up: identity.  Back-up: the
    sheet is flipped left-right, so fixture x maps to FX-1-x in the original.
    """
    if face == "front":
        return lambda fx, fy: (fx, fy)
    if face == "back":
        return lambda fx, fy: (FIXTURE_W - 1 - fx, fy)
    raise ValueError("unknown face %r" % (face,))


def map_head(face, fixture_xy):
    """Map a fixture head position to original-plate coordinates."""
    x, y = seat_transform(face)(fixture_xy[0], fixture_xy[1])
    return [int(round(x)), int(round(y))]
