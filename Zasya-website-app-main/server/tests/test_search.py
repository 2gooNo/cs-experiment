"""Tests for the list search (GET /api/issues?q=, and the CSV): q finds an issue when any of its
visible reports' descriptions contains it, in any letter case, in Cyrillic (Mongolian ө and ү
included) as in Latin, with й and ё in one code point or two; % and _ are only characters; a blank
q is no filter; q works together with every other filter; the words of an author someone blocked
find nothing for them; and zfold(), which the query uses, is on every connection the server opens.

Run from the project root:
    server\\.venv\\Scripts\\python.exe -m unittest discover -s server\\tests -p test_search.py -v

Standard library only (it uses test_auth.py's fixtures), so it also runs with a plain python.exe.
All data goes to a temp directory.
"""

import ast
import csv
import io
import os
import shutil
import sqlite3
import unicodedata
import unittest
from urllib.parse import urlencode

import test_auth
from test_auth import UB, bearer, report_body

auth, server = test_auth.auth, test_auth.server
DARKHAN = (49.4867, 105.9228)  # another aimag, for the province filter


def split(text):
    """The text with й, ё (and any other such letter) as two code points: a letter and a mark."""
    return unicodedata.normalize("NFD", text)


def setUpModule():
    # test_auth.py deletes its temp directory once its own tests are done; these use it as well.
    os.makedirs(test_auth.TMP, exist_ok=True)


def tearDownModule():
    shutil.rmtree(test_auth.TMP, ignore_errors=True)


class SearchCase(test_auth.AuthCase):
    def setUp(self):
        super().setUp()
        self.made = 0

    def issue(self, *descriptions, tags=("pothole",), lat=None, lng=None):
        """A demo issue (away from the others) with one report per description, in that order:
        (issue id, [report ids])."""
        self.made += 1
        lat, lng = lat or UB[0] + 0.002 * self.made, lng or UB[1]
        reports = []
        with server.db() as conn:
            for k, text in enumerate(descriptions):
                extra = {"issue_id": reports[0]["issue_id"]} if reports else {}
                reports.append(server.create_demo_report(conn, report_body(
                    f"search-{self.made:04d}-{k}", lat=lat, lng=lng, description=text, tags=list(tags), **extra)))
        return reports[0]["issue_id"], [r["report_id"] for r in reports]

    def listed(self, q=None, headers=None, **params):
        """The ids GET /api/issues lists for q and the other parameters, in its order."""
        query = {**params, **({"q": q} if q is not None else {})}
        status, body, _ = self.get("/api/issues?" + urlencode(query), headers)
        self.assertEqual(status, 200, body)
        return [i["id"] for i in body["issues"]]

    def found(self, q=None, headers=None, **params):
        return set(self.listed(q, headers, **params))

    def exported(self, q, headers=None):
        """The ids in GET /api/issues.csv for q, in its order."""
        status, body, _ = self.get("/api/issues.csv?" + urlencode({"q": q}), headers)
        self.assertEqual(status, 200)
        return [int(r["id"]) for r in csv.DictReader(io.StringIO(body.decode("utf-8-sig")))]

    def report_action(self, report_id, action):
        with server.DB_LOCK, server.db() as conn:
            server.admin_report_action(conn, report_id, action)


# ---------------------------------------------------------------- letter case

class CaseTests(SearchCase):
    def test_cyrillic_in_any_case(self):
        hole, _ = self.issue("Том НҮХ байна")
        road, _ = self.issue("зам эвдэрсэн")
        light, _ = self.issue("Гэрэл асахгүй")
        for q in ("нүх", "НҮХ", "Нүх", "нҮх", "том нүх"):
            self.assertEqual(self.found(q), {hole}, q)
        for q in ("зам", "ЗАМ", "Зам", "ЗАМ ЭВДЭРСЭН"):
            self.assertEqual(self.found(q), {road}, q)
        self.assertEqual(self.found("ГЭРЭЛ"), {light})
        self.assertEqual(self.found("а"), {hole, road, light})  # all three have an а
        self.assertEqual(self.found("модон"), set())

    def test_mongolian_letters(self):
        flood, _ = self.issue("Өвөл ҮЕР болсон, Ёроолд ус")
        hill, _ = self.issue("Овоо уулын зам")
        for q in ("өвөл", "ӨВӨЛ", "Өвөл", "үер", "ҮЕР", "Үер", "ёроолд", "ЁРООЛД"):
            self.assertEqual(self.found(q), {flood}, q)
        self.assertEqual(self.found("ОВОО"), {hill})
        # ө is not о, ү is not у, ё is not е: folding only removes case
        for q in ("овол", "уер", "ероолд"):
            self.assertEqual(self.found(q), set(), q)
        self.assertEqual(self.found("УУЛ"), {hill})  # у finds only у

    def test_letters_in_two_parts(self):
        """й and ё sent as и or е plus a combining mark (some keyboards and pastes do that; the text
        is stored as sent) are the same letters as the one-part ones, both ways."""
        parts, (rid,) = self.issue(split("Байна ёроолд"))
        whole, _ = self.issue("Бас байна, Ёроолд")
        self.assertEqual(len(self.rows("SELECT description FROM reports WHERE id = ?", rid)[0][0]), 14)
        for q in ("байна", "БАЙНА", "ёроолд", "ЁРООЛД", split("байна"), split("ЁРООЛД")):
            self.assertEqual(self.found(q), {parts, whole}, q)
        self.assertEqual(self.found("байна ёроолд"), {parts})
        self.assertEqual(self.found(split("БАС БАЙНА")), {whole})
        # still not и or е: the mark is part of the letter, not a letter after it
        for q in ("и", "е", "баи", "ероолд", "̆"):
            self.assertEqual(self.found(q), set(), repr(q))

    def test_latin_in_any_case(self):
        school, _ = self.issue("Pothole near the SCHOOL")
        mixed, _ = self.issue("Hospital-ийн урд том нүх")
        for q in ("school", "SCHOOL", "School", "pothole", "POTHOLE", "near THE"):
            self.assertEqual(self.found(q), {school}, q)
        self.assertEqual(self.found("HOSPITAL-ИЙН"), {mixed})
        self.assertEqual(self.found("hospital-ийн урд"), {mixed})

    def test_q_is_trimmed(self):
        hole, _ = self.issue("Том нүх")
        self.assertEqual(self.found("  НҮХ  "), {hole})
        self.assertEqual(self.found("\tнүх\n"), {hole})
        self.assertEqual(self.found("том  нүх"), set())  # only the ends: two spaces are not one


# ---------------------------------------------------------------- characters taken literally

class LiteralTests(SearchCase):
    def test_percent_and_underscore_are_only_characters(self):
        percent, _ = self.issue("Зам 50% эвдэрсэн")
        plain, _ = self.issue("Зам 50 хувь эвдэрсэн")
        under, _ = self.issue("Код A_1 гэрэл")
        other, _ = self.issue("Код AB1 гэрэл")
        self.assertEqual(self.found(), {percent, plain, under, other})
        self.assertEqual(self.found("%"), {percent})
        self.assertEqual(self.found("50%"), {percent})
        self.assertEqual(self.found("%%"), set())
        self.assertEqual(self.found("_"), {under})
        self.assertEqual(self.found("a_1"), {under})
        self.assertEqual(self.found("A_1"), {under})
        # what LIKE's wildcards would have matched: nothing here has these characters
        for q in ("5_", "a%1", "%зам%", "к_д", "зам%эвдэрсэн"):
            self.assertEqual(self.found(q), set(), q)

    def test_other_characters(self):
        quoted, _ = self.issue("Хаалга «Их тойруу» 'B' \\ C:\\зам")
        for q in ("«их тойруу»", "'b'", "\\", "c:\\ЗАМ"):
            self.assertEqual(self.found(q), {quoted}, q)


# ---------------------------------------------------------------- which reports count

class VisibilityTests(SearchCase):
    def test_any_visible_report_matches(self):
        tree, _ = self.issue("Эхний тайлбар", "Хоёр дахь: МОД унасан", tags=["tree"])
        self.assertEqual(self.found("мод"), {tree})
        self.assertEqual(self.found("ЭХНИЙ"), {tree})

    def test_hidden_reports_never_match(self):
        shared, (first, secret) = self.issue("Энгийн тайлбар", "НУУЦ үг энд")
        alone, (only,) = self.issue("Бас НУУЦ")
        self.assertEqual(self.found("нууц"), {shared, alone})
        self.report_action(secret, "hide")
        self.report_action(only, "hide")  # its only report: the whole issue is hidden
        self.assertEqual(self.found("нууц"), set())
        self.assertEqual(self.found("Нууц", status="all"), set())
        self.assertEqual(self.found("энгийн"), {shared})  # the issue itself is still there
        self.assertEqual(self.found(), {shared})
        self.report_action(secret, "restore")
        self.assertEqual(self.found("НУУЦ"), {shared})
        self.report_action(first, "delete")
        self.assertEqual(self.found("энгийн"), set())
        self.assertEqual(self.found("нууц"), {shared})


# ---------------------------------------------------------------- no search

class BlankTests(SearchCase):
    def test_empty_or_blank_q_is_no_filter(self):
        a, _ = self.issue("Том нүх")
        b, _ = self.issue("")
        everything = self.listed()
        self.assertEqual(set(everything), {a, b})
        for q in ("", " ", "   ", "\t", "\n "):
            self.assertEqual(self.listed(q), everything, repr(q))
            self.assertEqual(self.listed(q, sort="newest"), self.listed(sort="newest"), repr(q))
        with server.db() as conn:
            self.assertEqual([i["id"] for i in server.query_issues(conn, {"q": ["  "]})],
                             [i["id"] for i in server.query_issues(conn, {})])


# ---------------------------------------------------------------- with the other filters

class CombinedTests(SearchCase):
    def test_with_every_other_filter(self):
        hole, _ = self.issue("Том НҮХ", tags=["pothole"])
        tree, _ = self.issue("нүх, мод", tags=["tree"])
        busy, _ = self.issue("Нүх гүн", "НҮХ дахиад", "бас нүх", tags=["pothole", "trash"])
        fixed, _ = self.issue("Засагдсан нүх", tags=["pothole"])
        old, _ = self.issue("Хуучин нүх", tags=["pothole"])
        far, _ = self.issue("Дархан нүх", tags=["ice"], lat=DARKHAN[0], lng=DARKHAN[1])
        road, _ = self.issue("Зам эвдэрсэн", tags=["pothole"])
        with server.db() as conn:
            conn.execute("UPDATE issues SET status = 'fixed', fixed_at = created_at WHERE id = ?", (fixed,))
            conn.execute("UPDATE issues SET created_at = '2020-01-01T00:00:00Z' WHERE id = ?", (old,))
        far_province = self.rows("SELECT province FROM issues WHERE id = ?", far)[0][0]
        self.assertNotEqual(far_province, "Ulaanbaatar")

        holes = {hole, tree, busy, old, far}  # open ones
        self.assertEqual(self.found("НҮХ"), holes)
        self.assertEqual(self.found("нүх", status="all"), holes | {fixed})
        self.assertEqual(self.found("нүх", status="fixed"), {fixed})
        self.assertEqual(self.found("Нүх", tag="pothole"), {hole, busy, old})
        self.assertEqual(self.found("нүх", tag="tree,trash"), {tree, busy})
        self.assertEqual(self.found("зам", tag="tree"), set())
        self.assertEqual(self.found("нүх", min_reports="2"), {busy})
        self.assertEqual(self.found("нүх", days="7"), holes - {old})
        self.assertEqual(self.found("нүх", province="Ulaanbaatar"), holes - {far})
        self.assertEqual(self.found("нүх", province=far_province), {far})
        self.assertEqual(self.found("зам", province=far_province), set())
        south, north = UB[0] + 0.001, UB[0] + 0.005  # around the first two issues only
        self.assertEqual(self.found("НҮХ", bbox=f"{south},{UB[1] - 0.01},{north},{UB[1] + 0.01}"), {hole, tree})
        self.assertEqual(self.listed("нүх", sort="reports")[0], busy)
        self.assertEqual(self.listed("нүх", sort="oldest")[0], old)

    def test_csv(self):
        hole, _ = self.issue("Том НҮХ")
        self.issue("Зам эвдэрсэн")
        self.assertEqual(self.exported("нүх"), [hole])

    def test_a_blockers_own_list(self):
        """The list of someone who blocked an author is made for them alone (not from the cache):
        it searches the same way."""
        self.signup("Dorj", "dorj@example.mn")
        dorj = bearer(self.app_token("Dorj"))
        hole, _ = self.issue("Том НҮХ")
        _, (theirs,) = self.issue("Бас нүх")
        status, body, _ = self.post(f"/api/reports/{theirs}/block", {"device_id": "phone-dorj"}, dorj)
        self.assertEqual(status, 200, body)
        status, body, res = self.get("/api/issues?" + urlencode({"q": "нҮх"}), dorj)
        self.assertEqual((status, res.getheader("Cache-Control")), (200, "private, no-store"))
        self.assertEqual({i["id"] for i in body["issues"]}, {hole})

    def test_a_blocked_authors_words_find_nothing(self):
        """An issue stays in the list of someone who blocked one of its authors while another report
        is left, shown with that report's text. Words only the blocked author wrote must not find it:
        the row would match for no visible reason, and tell them what that person wrote."""
        self.signup("Dorj", "dorj@example.mn")
        dorj = bearer(self.app_token("Dorj"))
        shared, (_, theirs) = self.issue("Том нүх", "НУУЦ доромжлол, том нүх")
        alone, _ = self.issue("Бас нууц")
        status, body, _ = self.post(f"/api/reports/{theirs}/block", {"device_id": "phone-dorj"}, dorj)
        self.assertEqual(status, 200, body)
        self.assertEqual(self.found("нууц", dorj), {alone})
        self.assertEqual(self.found("доромжлол", dorj, status="all"), set())
        self.assertEqual(self.exported("нууц", dorj), [alone])
        self.assertEqual(self.found("том нүх", dorj), {shared})  # the issue itself is still there
        status, body, _ = self.get("/api/issues?" + urlencode({"q": "нүх"}), dorj)
        self.assertEqual([i["description"] for i in body["issues"]], ["Том нүх"])
        # for everyone else, the blocked author's words find it as before
        self.assertEqual(self.found("нууц"), {shared, alone})
        self.assertEqual(self.exported("доромжлол"), [shared])


# ---------------------------------------------------------------- the list cache

class NumberTests(SearchCase):
    def test_out_of_range_numbers(self):
        """days=99999999999 overflowed the date arithmetic and min_reports beyond 2^63 SQLite's
        integers: the connection closed without an answer. Now they are capped; a number that
        isn't ASCII digits ('²', which str.isdigit() passes) is no filter, as letters are."""
        hole, _ = self.issue("Том нүх")
        for days in ("99999999999", "9" * 5000, "0" * 30 + "7", "²", "abc", ""):
            self.assertEqual(self.found(days=days), {hole}, days)
        self.assertEqual(self.found(min_reports="99999999999999999999"), set())
        self.assertEqual(self.found(min_reports="1"), {hole})
        self.assertEqual(self.found(limit="99999999999999999999"), {hole})
        self.assertEqual(self.found(limit="0"), set())
        self.assertEqual(self.found(limit="²"), {hole})
        self.assertEqual(server.whole_number("00012", 100), 12)
        self.assertEqual(server.whole_number("1" * 40, 100), 100)
        self.assertIsNone(server.whole_number("-5", 100))


class CacheTests(SearchCase):
    def test_each_q_has_its_own_list(self):
        hole, _ = self.issue("Том нүх")
        road, _ = self.issue("Зам эвдэрсэн")
        answers = {}
        for q in ("НҮХ", "нүх", "зам", "ЗАМ", "нүх", "НҮХ"):  # each twice: the second from the cache
            status, body, res = self.get("/api/issues?" + urlencode({"q": q}))
            self.assertEqual(status, 200)
            answers.setdefault(q, set()).add((tuple(i["id"] for i in body["issues"]), res.getheader("ETag")))
        self.assertEqual({q: len(a) for q, a in answers.items()}, {"НҮХ": 1, "нүх": 1, "зам": 1, "ЗАМ": 1})
        (holes, hole_tag), = answers["нүх"]
        (roads, road_tag), = answers["зам"]
        self.assertEqual((holes, roads), ((hole,), (road,)))
        self.assertNotEqual(hole_tag, road_tag)
        # another case of the same text: the same list, so the same ETag (a 304 for the other one)
        self.assertEqual(answers["НҮХ"], answers["нүх"])
        self.assertEqual(answers["ЗАМ"], answers["зам"])
        status, _, _ = self.get("/api/issues?" + urlencode({"q": "НҮХ"}), {"If-None-Match": hole_tag})
        self.assertEqual(status, 304)
        # a write makes every list current again
        newer, _ = self.issue("Бас нэг НҮХ")
        self.assertEqual(self.found("нүх"), {hole, newer})


# ---------------------------------------------------------------- zfold() itself

class FoldTests(SearchCase):
    def test_fold(self):
        self.assertEqual(server.fold("ӨВӨЛ Үер ЁС Straße ÀÉ"), "өвөл үер ёс strasse àé")
        self.assertEqual(server.fold(split("ЙЁ À")), "йё à")  # in one code point each again
        self.assertEqual(server.fold(""), "")
        for value in (None, 5, b"\xd0\x9d"):
            self.assertEqual(server.fold(value), value)

    def test_on_every_connection(self):
        with server.db() as conn:
            self.assertEqual(tuple(conn.execute("SELECT zfold('НҮХ Өвөл'), zfold(NULL), zfold('')").fetchone()),
                             ("нүх өвөл", None, ""))
        conn = server.connect(":memory:")
        try:
            self.assertEqual(conn.execute("SELECT zfold('ҮЕР')").fetchone()[0], "үер")
            # deterministic: SQLite allows only such functions in an index
            conn.execute("CREATE TABLE t (x TEXT)")
            conn.execute("CREATE INDEX t_folded ON t (zfold(x))")
        finally:
            conn.close()
        plain = sqlite3.connect(":memory:")
        try:
            with self.assertRaises(sqlite3.OperationalError):  # what server.connect() adds
                plain.execute("SELECT zfold('a')")
        finally:
            plain.close()
        # and the server calls sqlite3.connect() nowhere else (backups, restore, checkpoints, the keeper)
        with open(server.__file__, encoding="utf-8") as f:
            tree = ast.parse(f.read())
        def calls(node):
            return [n for n in ast.walk(node) if isinstance(n, ast.Call) and ast.unparse(n.func) == "sqlite3.connect"]
        connect = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "connect")
        self.assertEqual((len(calls(tree)), len(calls(connect))), (1, 1))


if __name__ == "__main__":
    unittest.main()
