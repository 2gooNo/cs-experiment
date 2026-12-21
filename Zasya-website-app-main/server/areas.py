"""Administrative area lookup for Mongolia.

A point's aimag comes from the National Statistical Office of Mongolia's official boundaries
(CC BY-IGO; outlines simplified to about 50 m), and in Ulaanbaatar its district from
OpenStreetMap's district boundaries (© OpenStreetMap contributors, ODbL), which follow the streets
and rivers that are the borders; the NSO's draw the central ones as straight lines, hundreds of
metres off in places. Both are in areas.json, made by build_areas.py. A point in none of the areas
(a sliver where two outlines don't quite meet, or just over the border) goes to the area whose
boundary is nearest. Standard library only; the boundaries are read on first use.
"""

import json
import math
import os
import threading

UB = "Ulaanbaatar"
# The "province" of a place abroad. Only App Review's reviewer account may report from there;
# such issues are demo issues, deleted after 7 days (server.purge_reviewer_reports).
OUTSIDE = "Outside Mongolia"

# (province, district): every area, in display order (all_areas()). areas.json has a boundary for
# each, under these names.
AREAS = [
    # Ulaanbaatar city districts
    (UB, "Bayanzurkh"),
    (UB, "Bayangol"),
    (UB, "Sukhbaatar"),
    (UB, "Chingeltei"),
    (UB, "Khan-Uul"),
    (UB, "Songinokhairkhan"),
    (UB, "Nalaikh"),
    (UB, "Baganuur"),
    (UB, "Bagakhangai"),
    # Aimags
    ("Arkhangai", None),
    ("Bayan-Olgii", None),
    ("Bayankhongor", None),
    ("Bulgan", None),
    ("Darkhan-Uul", None),
    ("Dornod", None),
    ("Dornogovi", None),
    ("Dundgovi", None),
    ("Govi-Altai", None),
    ("Govisumber", None),
    ("Khentii", None),
    ("Khovd", None),
    ("Khovsgol", None),
    ("Omnogovi", None),
    ("Orkhon", None),
    ("Ovorkhangai", None),
    ("Selenge", None),
    ("Sukhbaatar", None),
    ("Tov", None),
    ("Uvs", None),
    ("Zavkhan", None),
]

# Rough bounding box of Mongolia, used to reject obviously wrong coordinates.
BBOX = (41.5, 87.7, 52.2, 120.0)  # min_lat, min_lng, max_lat, max_lng

BOUNDARIES_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "areas.json")

_shapes = None  # [(province, district, (min_lng, min_lat, max_lng, max_lat), rings)], districts first
_shapes_lock = threading.Lock()


def in_mongolia(lat, lng):
    return BBOX[0] <= lat <= BBOX[2] and BBOX[1] <= lng <= BBOX[3]


def distance_m(lat1, lng1, lat2, lng2):
    """Haversine distance in metres."""
    r = 6371000.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp = p2 - p1
    dl = math.radians(lng2 - lng1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.asin(math.sqrt(a))


def load_shapes(path=BOUNDARIES_PATH):
    """areas.json as a list of (province, district, bounding box, rings): one entry per polygon,
    Ulaanbaatar's districts before the aimags. Each polygon is its outline and then its holes, as
    (lng, lat) points."""
    with open(path, encoding="utf-8") as f:
        data = json.load(f)
    out = []
    for kind in ("districts", "provinces"):
        for name, polygons in data[kind].items():
            province, district = (UB, name) if kind == "districts" else (name, None)
            for polygon in polygons:
                rings = [[(float(x), float(y)) for x, y in ring] for ring in polygon]
                xs, ys = [x for x, _ in rings[0]], [y for _, y in rings[0]]
                out.append((province, district, (min(xs), min(ys), max(xs), max(ys)), rings))
    return out


def shapes():
    global _shapes
    if _shapes is None:
        with _shapes_lock:
            if _shapes is None:
                _shapes = load_shapes()
    return _shapes


def in_box(box, x, y):
    return box[0] <= x <= box[2] and box[1] <= y <= box[3]


def box_distance(box, x, y):
    """How far (x, y) is from the bounding box, measured as boundary_distance() measures: never
    more than its distance from anything inside the box."""
    k = math.cos(math.radians(y))
    return math.hypot(max(box[0] - x, 0.0, x - box[2]) * k, max(box[1] - y, 0.0, y - box[3]))


def inside(rings, x, y):
    """Whether (x, y) is inside the polygon: in its outline and in none of its holes (even-odd)."""
    result = False
    for ring in rings:
        x1, y1 = ring[-1]
        for x2, y2 in ring:
            if (y1 > y) != (y2 > y) and x < (x2 - x1) * (y - y1) / (y2 - y1) + x1:
                result = not result
            x1, y1 = x2, y2
    return result


def boundary_distance(rings, x, y):
    """How far (x, y) is from the polygon's nearest edge, in degrees of latitude (longitude is
    scaled by cos(latitude), which is plenty for comparing areas next to each other)."""
    k = math.cos(math.radians(y))
    best = math.inf
    for ring in rings:
        x1, y1 = ring[-1]
        for x2, y2 in ring:
            ax, ay = (x1 - x) * k, y1 - y
            dx, dy = (x2 - x1) * k, y2 - y1
            length2 = dx * dx + dy * dy
            t = 0.0 if length2 == 0 else max(0.0, min(1.0, -(ax * dx + ay * dy) / length2))
            px, py = ax + t * dx, ay + t * dy
            best = min(best, px * px + py * py)
            x1, y1 = x2, y2
    return math.sqrt(best)


def locate(lat, lng):
    """(province, district or None) of a point in Mongolia: the area it is in, or the one whose
    boundary is nearest when it is in none of them."""
    x, y = lng, lat
    all_shapes = shapes()
    for province, district, box, rings in all_shapes:
        if in_box(box, x, y) and inside(rings, x, y):
            return province, district
    # Nearest boundary: the boxes nearest first, until a box is farther than the best edge so far.
    best, found = math.inf, all_shapes[0]
    for gap, shape in sorted(((box_distance(s[2], x, y), s) for s in all_shapes), key=lambda p: p[0]):
        if gap >= best:
            break
        d = boundary_distance(shape[3], x, y)
        if d < best:
            best, found = d, shape
    return found[0], found[1]


def all_areas():
    """Province -> list of districts (empty for aimags), in display order."""
    out = {}
    for province, district in AREAS:
        out.setdefault(province, [])
        if district:
            out[province].append(district)
    return out
