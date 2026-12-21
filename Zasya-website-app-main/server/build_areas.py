"""Builds server/areas.json, the boundaries areas.py looks every report up in.

Two sources:
- The aimags: the National Statistical Office of Mongolia's administrative boundaries, published
  by OCHA as the Common Operational Dataset for Mongolia (CC BY-IGO):
      https://data.humdata.org/dataset/cod-ab-mng
- Ulaanbaatar's 9 districts: OpenStreetMap's district boundaries (relations OSM_DISTRICTS;
  © OpenStreetMap contributors, ODbL). The NSO file draws the borders between the central
  districts as long straight lines, up to ~350 m from where they are: places with official
  addresses (schools, ministries, khoroo offices) sat in the wrong district. OpenStreetMap's follow
  the streets and rivers that are the borders, and its outer edge of the city matches the NSO's.

To rebuild (when either source changes; check the result with the tests):
1. NSO: download mng_admin_boundaries.geojson.zip from the page above and unzip it.
2. OpenStreetMap: open this address in a browser and save the answer as a file, e.g.
   ub_districts.json (one request; Nominatim's usage policy refuses scripts without an identifying
   User-Agent, so with curl add -A "Zasya build_areas (your contact email)"):
      https://nominatim.openstreetmap.org/lookup?osm_ids=R14669140,R14669141,R14669142,R14669143,R14669144,R14669145,R14669146,R14669147,R14669148&format=json&polygon_geojson=1
3. From the project root:
      python server\\build_areas.py path\\to\\the\\unzipped\\folder path\\to\\ub_districts.json

The districts are kept as they are, every point; the aimags' outlines are simplified to
SIMPLIFY_DEG, as nobody reports a pothole on an aimag border. Ulaanbaatar itself is its districts
(no outline of its own). Coordinates are rounded to 5 decimals (about 1 m). Every area gets the
name areas.AREAS uses (the names the API, the website and the app know), found by its NSO code or
OpenStreetMap relation, not its spelling. Standard library only. Not part of the server image
(.dockerignore).
"""

import datetime
import json
import os
import sys

import areas

NSO_SOURCE = "https://data.humdata.org/dataset/cod-ab-mng"
SIMPLIFY_DEG = 0.0005  # about 40 to 55 m in Mongolia
OUT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "areas.json")

# NSO codes (adm1_pcode) -> the names in areas.AREAS
AIMAGS = {
    "MN65": "Arkhangai", "MN83": "Bayan-Olgii", "MN64": "Bayankhongor",
    "MN63": "Bulgan", "MN45": "Darkhan-Uul", "MN21": "Dornod", "MN44": "Dornogovi",
    "MN48": "Dundgovi", "MN82": "Govi-Altai", "MN42": "Govisumber", "MN23": "Khentii",
    "MN84": "Khovd", "MN67": "Khovsgol", "MN46": "Omnogovi", "MN61": "Orkhon",
    "MN62": "Ovorkhangai", "MN43": "Selenge", "MN22": "Sukhbaatar", "MN41": "Tov",
    "MN85": "Uvs", "MN81": "Zavkhan",
}
# OpenStreetMap relations of Ulaanbaatar's districts -> the names in areas.AREAS
OSM_DISTRICTS = {
    14669140: "Baganuur", 14669141: "Bagakhangai", 14669142: "Nalaikh", 14669143: "Bayanzurkh",
    14669144: "Sukhbaatar", 14669145: "Chingeltei", 14669146: "Bayangol",
    14669147: "Songinokhairkhan", 14669148: "Khan-Uul",
}


def polygons(geometry):
    """A GeoJSON Polygon or MultiPolygon as a list of polygons, each a list of rings."""
    if geometry["type"] == "Polygon":
        return [geometry["coordinates"]]
    if geometry["type"] == "MultiPolygon":
        return geometry["coordinates"]
    raise ValueError(f"unexpected geometry {geometry['type']}")


def simplify(ring, tolerance):
    """Douglas-Peucker on a closed ring; keeps at least 4 points (a triangle, closed)."""
    if tolerance <= 0 or len(ring) <= 4:
        return ring
    keep = [False] * len(ring)
    keep[0] = keep[-1] = True
    # A closed ring starts and ends on the same point: split it at its farthest point first.
    far = max(range(len(ring)), key=lambda i: (ring[i][0] - ring[0][0]) ** 2 + (ring[i][1] - ring[0][1]) ** 2)
    keep[far] = True
    stack = [(0, far), (far, len(ring) - 1)]
    while stack:
        a, b = stack.pop()
        (ax, ay), (bx, by) = ring[a][:2], ring[b][:2]
        dx, dy = bx - ax, by - ay
        length2 = dx * dx + dy * dy
        best, best_d = None, tolerance
        for i in range(a + 1, b):
            px, py = ring[i][:2]
            if length2 == 0:
                d = ((px - ax) ** 2 + (py - ay) ** 2) ** 0.5
            else:
                d = abs(dy * px - dx * py + bx * ay - by * ax) / length2 ** 0.5
            if d > best_d:
                best, best_d = i, d
        if best is not None:
            keep[best] = True
            stack += [(a, best), (best, b)]
    out = [p for p, k in zip(ring, keep) if k]
    return out if len(out) >= 4 else ring


def rings_of(geometry, tolerance):
    """The polygons of a geometry, each ring simplified and rounded to 5 decimals."""
    return [[[[round(x, 5), round(y, 5)] for x, y, *_ in simplify(ring, tolerance)] for ring in poly]
            for poly in polygons(geometry)]


def nso_shapes(features, names, tolerance):
    """The NSO features named in `names` (adm1_pcode -> name)."""
    out = {}
    for f in features:
        code = f["properties"]["adm1_pcode"]
        if code in names:
            out.setdefault(names[code], []).extend(rings_of(f["geometry"], tolerance))
    missing = sorted(set(names.values()) - set(out))
    if missing:
        raise SystemExit(f"Not in the NSO file: {', '.join(missing)}")
    return out


def osm_shapes(places):
    """Ulaanbaatar's districts from Nominatim's lookup answer (with polygon_geojson), every point."""
    out = {}
    for p in places:
        name = OSM_DISTRICTS.get(int(p["osm_id"])) if p.get("osm_type") == "relation" else None
        if name:
            out[name] = rings_of(p["geojson"], 0)
    missing = sorted(set(OSM_DISTRICTS.values()) - set(out))
    if missing:
        raise SystemExit(f"Not in the OpenStreetMap file: {', '.join(missing)}")
    return out


def main(folder, osm_file):
    with open(os.path.join(folder, "mng_admin1.geojson"), encoding="utf-8") as f:
        adm1 = json.load(f)["features"]
    with open(osm_file, encoding="utf-8") as f:
        osm = json.load(f)
    want_aimags = {p for p, d in areas.AREAS if p != areas.UB}
    want_districts = {d for p, d in areas.AREAS if p == areas.UB}
    if set(AIMAGS.values()) != want_aimags or set(OSM_DISTRICTS.values()) != want_districts:
        raise SystemExit("AIMAGS / OSM_DISTRICTS don't name exactly the areas in areas.AREAS")
    valid = sorted({f["properties"].get("valid_on") or "" for f in adm1} - {""})
    fetched = datetime.date.fromtimestamp(os.path.getmtime(osm_file)).isoformat()
    # The licences' notices travel with the file (ODbL 4.2, CC BY-IGO 4(a)): their addresses, what
    # was changed, and when the OpenStreetMap data was taken (it keeps changing).
    data = {
        "sources": {
            "provinces": "National Statistical Office of Mongolia, administrative boundaries"
                         + (f" valid from {valid[-1]}" if valid else "")
                         + f" (OCHA Common Operational Dataset, {NSO_SOURCE}); CC BY-IGO 3.0, "
                         "https://creativecommons.org/licenses/by/3.0/igo/; outlines simplified to about 50 m",
            "districts": "© OpenStreetMap contributors, ODbL 1.0 (https://opendatacommons.org/licenses/odbl/1-0/, "
                         "https://www.openstreetmap.org/copyright), relations "
                         + ", ".join(str(i) for i in OSM_DISTRICTS)
                         + f", fetched {fetched} through Nominatim, coordinates rounded to 5 decimals",
        },
        "built_by": "server/build_areas.py",
        "districts": osm_shapes(osm),
        "provinces": nso_shapes(adm1, AIMAGS, SIMPLIFY_DEG),
    }
    with open(OUT, "w", encoding="utf-8", newline="\n") as f:
        json.dump(data, f, ensure_ascii=False, separators=(",", ":"))
        f.write("\n")
    points = sum(len(r) for kind in ("provinces", "districts") for ps in data[kind].values() for p in ps for r in p)
    print(f"Wrote {OUT}: {len(data['provinces'])} provinces, {len(data['districts'])} districts, "
          f"{points} points, {os.path.getsize(OUT) // 1024} KB")


if __name__ == "__main__":
    if len(sys.argv) != 3:
        raise SystemExit(__doc__)
    main(sys.argv[1], sys.argv[2])
