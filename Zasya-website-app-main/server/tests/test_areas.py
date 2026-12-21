"""Tests for the aimag and district of a place (areas.py; areas.json: the aimags from the National
Statistical Office's boundaries, Ulaanbaatar's districts from OpenStreetMap's): Ulaanbaatar's
districts, also next to their borders, and the aimags, a place in no area (just over the border, or
in a sliver between two outlines), that every area the API names has a boundary, and that a start
corrects the issues an older version placed by the nearest district or aimag centre.

Run from the project root:
    server\\.venv\\Scripts\\python.exe -m unittest discover -s server\\tests -p test_areas.py -v

Standard library only (it uses test_auth.py's fixtures), so it also runs with a plain python.exe.
All data goes to a temp directory.
"""

import atexit
import json
import os
import shutil
import unittest
from unittest import mock

import test_auth
from test_auth import report_body

server = test_auth.server
areas = server.areas
UB = areas.UB

# Places away from any border, and the area each is in.
PLACES = {
    # A report the old nearest-centre rule put in Sukhbaatar: it is in Bayanzurkh.
    (47.910308, 106.939172): (UB, "Bayanzurkh"),
    (47.9188, 106.9176): (UB, "Sukhbaatar"),      # Sukhbaatar Square
    (47.9105, 106.9605): (UB, "Bayanzurkh"),      # Narantuul market
    (47.9220, 106.9890): (UB, "Bayanzurkh"),      # 13th microdistrict
    (47.8853, 106.9174): (UB, "Khan-Uul"),        # Zaisan
    (47.6469, 106.8197): ("Tov", None),           # Chinggis Khaan airport: not in the city
    (49.4867, 105.9228): ("Darkhan-Uul", None),   # Darkhan
    (49.0278, 104.0444): ("Orkhon", None),        # Erdenet
    (48.0710, 114.5236): ("Dornod", None),        # Choibalsan
    (43.7230, 111.9000): ("Dornogovi", None),     # Zamyn-Uud
}
# Places near a border between central districts whose official address names their district, where
# the NSO's straight-line borders gave the neighbouring one (the reason the districts come from
# OpenStreetMap). Coordinates from the places' own pages or their OpenStreetMap buildings.
NEAR_BORDERS = {
    (47.9187994, 106.9304658): "Bayanzurkh",  # University of Finance and Economics: "БЗД 3-р хороо, Энхтайваны өргөн чөлөө-5"
    (47.918442, 106.931796): "Bayanzurkh",    # Government Building IX: "Bayanzurkh District, 16a Peace Avenue"
    (47.9148826, 106.9315424): "Bayanzurkh",  # School No. 21 (Bayanzurkh, 6th khoroo)
    (47.9174925, 106.9322962): "Bayanzurkh",  # Kindergarten No. 59 (Bayanzurkh, 6th khoroo)
    (47.9161622, 106.9323086): "Bayanzurkh",  # Bayanzurkh's 6th khoroo office
    (47.92018, 106.85566): "Bayangol",        # Medtrauma hospital (Bayangol, 7th khoroo)
    (47.93238, 106.85832): "Bayangol",        # Bayangol's 21st khoroo building
    (47.90374, 106.87684): "Khan-Uul",        # PSC LLC: "Хан-Уул дүүрэг, 3-р хороо, Үйлдвэрийн гудамж 68/01"
    (47.90177, 106.85013): "Bayangol",        # Khusug Trade JSC (Bayangol, 20th khoroo)
}
# Each area's reference point as the NSO publishes it (center_lat, center_lon in its boundaries).
NSO_POINTS = {
    (UB, "Baganuur"): (47.826, 108.3477), (UB, "Bagakhangai"): (47.3717, 107.4472),
    (UB, "Bayangol"): (47.9098, 106.8525), (UB, "Bayanzurkh"): (47.9648, 107.1507),
    (UB, "Chingeltei"): (48.0272, 106.889), (UB, "Nalaikh"): (47.8222, 107.4284),
    (UB, "Songinokhairkhan"): (48.0599, 106.6601), (UB, "Sukhbaatar"): (48.0524, 106.9668),
    (UB, "Khan-Uul"): (47.8064, 106.7236),
    ("Arkhangai", None): (47.9934, 100.5182), ("Bayan-Olgii", None): (48.2764, 89.6803),
    ("Bayankhongor", None): (45.1723, 99.7494), ("Bulgan", None): (48.8364, 103.3896),
    ("Darkhan-Uul", None): (49.523, 106.1598), ("Dornod", None): (48.2736, 114.1582),
    ("Dornogovi", None): (44.5196, 109.6106), ("Dundgovi", None): (45.4809, 106.0785),
    ("Govi-Altai", None): (45.2643, 95.7922), ("Govisumber", None): (46.4566, 108.5808),
    ("Khentii", None): (47.7348, 110.3949), ("Khovd", None): (46.979, 92.7891),
    ("Khovsgol", None): (50.2019, 100.2547), ("Omnogovi", None): (43.4084, 103.7362),
    ("Orkhon", None): (49.0415, 104.2924), ("Ovorkhangai", None): (45.7355, 102.5263),
    ("Selenge", None): (49.5049, 107.549), ("Sukhbaatar", None): (46.278, 113.9007),
    ("Tov", None): (47.773, 105.6234), ("Uvs", None): (49.6519, 92.8318),
    ("Zavkhan", None): (48.3048, 96.239),
}


def square(x, y, size=1.0):
    """A closed square ring with its lower left corner at (x, y)."""
    return [(x, y), (x + size, y), (x + size, y + size), (x, y + size), (x, y)]


def shape(province, district, *rings):
    xs, ys = [x for x, _ in rings[0]], [y for _, y in rings[0]]
    return (province, district, (min(xs), min(ys), max(xs), max(ys)), list(rings))


class LocateTests(unittest.TestCase):
    def test_known_places(self):
        for (lat, lng), want in PLACES.items():
            self.assertEqual(areas.locate(lat, lng), want, (lat, lng))

    def test_places_next_to_district_borders(self):
        for (lat, lng), want in NEAR_BORDERS.items():
            self.assertEqual(areas.locate(lat, lng), (UB, want), (lat, lng))

    def test_every_area_holds_its_own_reference_point(self):
        self.assertEqual(set(NSO_POINTS), set(areas.AREAS))
        for want, (lat, lng) in NSO_POINTS.items():
            self.assertEqual(areas.locate(lat, lng), want, want)

    def test_every_area_has_a_boundary_under_its_name(self):
        with open(areas.BOUNDARIES_PATH, encoding="utf-8") as f:
            data = json.load(f)
        self.assertEqual({(UB, d) for d in data["districts"]} | {(p, None) for p in data["provinces"]},
                         set(areas.AREAS))
        self.assertIn("Statistical Office of Mongolia", data["sources"]["provinces"])
        self.assertIn("CC BY-IGO", data["sources"]["provinces"])
        self.assertIn("© OpenStreetMap contributors, ODbL", data["sources"]["districts"])
        self.assertEqual({(p, d) for p, d, _, _ in areas.shapes()}, set(areas.AREAS))

    def test_the_list_of_areas_is_unchanged(self):
        # /api/meta's "areas": what the website's and the app's area pickers show, in this order.
        listed = areas.all_areas()
        self.assertEqual(listed[UB], ["Bayanzurkh", "Bayangol", "Sukhbaatar", "Chingeltei", "Khan-Uul",
                                      "Songinokhairkhan", "Nalaikh", "Baganuur", "Bagakhangai"])
        self.assertEqual(list(listed)[:2], [UB, "Arkhangai"])
        self.assertEqual(len(listed), 22)
        self.assertTrue(all(v == [] for k, v in listed.items() if k != UB))

    def test_just_over_the_border(self):
        # In Mongolia's rough box (so not "Outside Mongolia") but in Russia or China: the nearest aimag.
        self.assertEqual(areas.locate(50.3550, 106.4500), ("Selenge", None))    # Kyakhta, Russia
        self.assertEqual(areas.locate(43.6530, 111.9770), ("Dornogovi", None))  # Erenhot, China
        self.assertEqual(areas.locate(51.9, 119.5), ("Dornod", None))           # the box's far corner

    def test_nearest_boundary_when_in_no_area(self):
        a = shape("A", None, square(0, 0))
        b = shape("B", None, square(1.2, 0))         # a 0.2 wide gap between A and B
        c = shape("C", None, square(10, 10), square(10.25, 10.25, 0.5))  # with a hole
        with mock.patch.object(areas, "_shapes", [a, b, c]):
            self.assertEqual(areas.locate(0.5, 0.5), ("A", None))
            self.assertEqual(areas.locate(0.5, 1.5), ("B", None))
            self.assertEqual(areas.locate(0.5, 1.05), ("A", None))   # in the gap, nearer A
            self.assertEqual(areas.locate(0.5, 1.15), ("B", None))   # nearer B
            self.assertEqual(areas.locate(-3, -3), ("A", None))      # far away: still the nearest
            self.assertEqual(areas.locate(10.1, 10.1), ("C", None))
            self.assertEqual(areas.locate(10.5, 10.5), ("C", None))  # in C's hole: C is nearest

    def test_the_nearest_boundary_search_misses_nothing(self):
        # locate() skips areas whose box is farther than the best edge so far: it must find what
        # looking at every area finds, for places in no area (a grid over Mongolia's rough box).
        checked = 0
        for i in range(12):
            for j in range(12):
                lat, lng = 41.6 + i * 0.9, 87.8 + j * 2.7
                if any(areas.in_box(s[2], lng, lat) and areas.inside(s[3], lng, lat) for s in areas.shapes()):
                    continue
                full = min(areas.shapes(), key=lambda s: areas.boundary_distance(s[3], lng, lat))
                self.assertEqual(areas.locate(lat, lng), (full[0], full[1]), (lat, lng))
                checked += 1
        self.assertGreater(checked, 20)

    def test_holes(self):
        ring = square(0, 0, 4)
        hole = square(1, 1, 2)
        self.assertTrue(areas.inside([ring, hole], 0.5, 0.5))
        self.assertFalse(areas.inside([ring, hole], 2, 2))
        self.assertFalse(areas.inside([ring, hole], 5, 2))

    def test_outside_mongolia(self):
        self.assertEqual(server.place(37.3349, -122.0090), (areas.OUTSIDE, None))  # Cupertino
        self.assertEqual(server.place(*test_auth.UB), (UB, "Sukhbaatar"))


class RelocateTests(test_auth.AuthCase):
    def issue(self, lat, lng):
        with server.db() as conn:
            return server.create_demo_report(conn, report_body(lat=lat, lng=lng))["issue_id"]

    def area(self, issue_id):
        return tuple(self.rows("SELECT province, district FROM issues WHERE id = ?", issue_id)[0])

    def test_a_new_report_gets_the_district_it_is_in(self):
        issue = self.issue(47.910308, 106.939172)
        self.assertEqual(self.area(issue), (UB, "Bayanzurkh"))
        status, detail, _ = self.get(f"/api/issues/{issue}")
        self.assertEqual((status, detail["province"], detail["district"]), (200, UB, "Bayanzurkh"))

    def test_a_start_corrects_issues_placed_by_an_older_version(self):
        moved = self.issue(47.910308, 106.939172)
        right = self.issue(47.8853, 106.9174)
        aimag = self.issue(49.4867, 105.9228)
        with server.db() as conn:   # App Review's demo issue: stays "Outside Mongolia"
            abroad = conn.execute("""INSERT INTO issues (lat, lng, province, district, created_at, updated_at, is_demo)
                                     VALUES (37.3349, -122.0090, ?, NULL, 't', 't', 1)""", (areas.OUTSIDE,)).lastrowid
        with server.db() as conn:   # what the nearest-centre rule stored
            conn.execute("UPDATE issues SET district = 'Sukhbaatar' WHERE id = ?", (moved,))
            conn.execute("UPDATE issues SET province = 'Selenge', district = NULL WHERE id = ?", (aimag,))
        server.init_db()
        self.assertEqual(self.area(moved), (UB, "Bayanzurkh"))
        self.assertEqual(self.area(right), (UB, "Khan-Uul"))
        self.assertEqual(self.area(aimag), ("Darkhan-Uul", None))
        self.assertEqual(self.area(abroad), (areas.OUTSIDE, None))
        status, body, _ = self.get("/api/issues?status=all&district=Bayanzurkh")
        self.assertEqual((status, [i["id"] for i in body["issues"]]), (200, [moved]))
        with server.db() as conn:   # every start: nothing more changes
            self.assertEqual(server.relocate_issues(conn), 0)

    def test_the_server_image_carries_the_boundaries(self):
        root = os.path.dirname(test_auth.SERVER_DIR)
        with open(os.path.join(root, "Dockerfile"), encoding="utf-8") as f:
            dockerfile = f.read()
        self.assertIn("COPY server/areas.json server/", dockerfile)
        self.assertIn("areas.shapes()", dockerfile)   # the build fails if they can't be read
        with open(os.path.join(root, ".dockerignore"), encoding="utf-8") as f:
            ignored = f.read().split()
        self.assertNotIn("server/areas.json", ignored)
        self.assertIn("server/build_areas.py", ignored)


def setUpModule():
    os.makedirs(test_auth.TMP, exist_ok=True)
    # This file runs before test_auth.py, whose tests need the temp directory (it removes it once
    # they are done): remove it only when the whole run is over, also when this file runs alone.
    atexit.register(lambda: shutil.rmtree(test_auth.TMP, ignore_errors=True))
