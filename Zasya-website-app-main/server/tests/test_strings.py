"""The words people read: no em dash anywhere (pages, scripts, the app, emails, server messages,
the README and docs), no "ач холбогдол" (the score is "Оноо"), and the texts the website and the app
share are the same on both, word for word: the 10 tags in their order, "How it works", the fix
photo and "Report post" texts. Retired keys are gone, and Mongolian and English have the same keys.

Run from the project root:
    server\\.venv\\Scripts\\python.exe -m unittest discover -s server\\tests -p test_strings.py -v

Standard library only. The files are read as text; the comparison of the website's strings
(web/i18n.js) with the app's (mobile/src/i18n.js) runs them with Node (tests/strings_check.mjs) and
is skipped when Node.js isn't installed (ZASYA_NODE may point to node.exe).
"""

import glob
import json
import os
import shutil
import subprocess
import unittest

SERVER_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ROOT = os.path.dirname(SERVER_DIR)
HELPER = os.path.join(SERVER_DIR, "tests", "strings_check.mjs")
EM_DASH = chr(0x2014)

# Every file whose text people (or a reviewer) read; web/vendor, node_modules and server/.venv aren't ours.
READ_BY_PEOPLE = ("web/*.html", "web/*.js", "web/*.css", "mobile/App.js", "mobile/app.json", "mobile/locales/*.json",
                  "mobile/src/**/*.js", "server/*.py", "server/tests/*.py", "server/tests/*.mjs",
                  "server/config.env.example", "company.txt", "README.md", "docs/*.md")
SCORE_WORDS = ("web/*.html", "web/i18n.js", "mobile/src/i18n.js")

TAGS = ("pothole", "open-manhole", "tree", "sidewalk", "streetlight", "trash", "ice", "traffic-sign", "construction",
        "other")
TAG_LABELS = {
    "mn": ("Замын нүх", "Задгай худаг", "Мод, бут", "Явган зам", "Гудамжны гэрэл", "Хог", "Мөс, гулгаа",
           "Тэмдэг, гэрлэн дохио", "Барилгын аюул", "Бусад"),
    "en": ("Pothole", "Open manhole", "Tree / overgrowth", "Sidewalk", "Streetlight", "Trash", "Ice",
           "Traffic sign / light", "Construction hazard", "Other"),
}

# key: (Mongolian, English): the same text in web/i18n.js and mobile/src/i18n.js
SHARED = {
    "score": ("Оноо", "Score"),
    "legend_pending": ("Шалгагдаж буй", "Being checked"),
    "home_view": ("Засъя: Улаанбаатар руу буцах", "Zasya: back to Ulaanbaatar"),
    "err_email_not_verified": ("Эхлээд и-мэйл хаягаа баталгаажуулна уу: ирсэн шуудангаа шалгана уу.",
                               "Confirm your email address first: check your inbox."),
    "about": ("Энэ юу вэ?", "How it works"),
    "about_title": ("Засъя гэж юу вэ?", "What is Zasya?"),
    "data_credit": ("Аймгийн хил: Үндэсний статистикийн хороо (CC BY-IGO). Улаанбаатарын дүүргийн хил: © OpenStreetMap-ийн оролцогчид (ODbL); энэ өгөгдлийн хуулбарыг холбоо барих хаягаар хүсвэл үнэгүй илгээнэ.",
                    "Aimag borders: National Statistical Office of Mongolia (CC BY-IGO). Ulaanbaatar’s district borders: © OpenStreetMap contributors (ODbL); write to the contact address for a free copy of this data."),
    "how_report": ("Иргэд Засъя аппаар зам дээрх нүх, задгай худаг, замыг хаасан мод зэрэг аюул, эвдрэлийн зургийг "
                   "байршилтай нь илгээдэг.",
                   "Citizens use the Zasya app to send a photo of a hazard, such as a pothole, an open manhole or a "
                   "tree blocking the way, with its exact location."),
    "how_tags": ("Ангилал: {tags}.", "Categories: {tags}."),
    "how_score": ("Нэг асуудлыг олон хүн мэдээлэх тусам тэр асуудал жагсаалтад дээшилнэ. Ойролцоо газар мэдээлэхэд "
                  "апп өмнө нь мэдээлэгдсэн асуудлуудыг харуулж, шинэ бичлэг үүсгэхийн оронд таны сонгосон асуудалд "
                  "мэдээллийг нэмдэг.",
                  "The more people report the same problem, the higher it moves up the list. When someone reports "
                  "near an existing issue, the app shows the issues already reported nearby and adds the report to "
                  "the one they pick instead of creating a duplicate."),
    "how_formula": ("Оноо = мэдээлсэн хүний тоо \u00d7 3 + дэмжлэгийн тоо.", "Score = people who reported \u00d7 3 + likes."),
    "how_fixed": ("Асуудал засагдсан бол хэн нэгэн газар дээр нь очиж Засъя аппаар зураг авч илгээнэ. Тэр зургийг "
                  "өмнөх зургуудтай харьцуулж шалгасны дараа л асуудал «Засагдсан» болно. Ихэвчлэн хянагч шалгадаг "
                  "бөгөөд зарим серверт ойлгомжтой тохиолдлыг AI автоматаар зөвшөөрч болно. Шалгагдаж байх хооронд "
                  "асуудал «Шийдэгдээгүй» хэвээр байна. Шинээр мэдээлэгдвэл асуудал дахин нээгдэнэ.",
                  "When an issue is fixed, someone goes to the place and sends a photo with the Zasya app. The issue "
                  "moves to Fixed only after that photo is checked against the earlier ones, usually by a moderator "
                  "(on some servers an automatic AI check can approve clear cases). While it is being checked, the "
                  "issue stays Open. A new report reopens it."),
    "how_flag": ("Зохисгүй зураг харвал «Зургийг мэдээлэх», худал, давхардсан, буруу байршилтай эсвэл доромжилсон "
                 "нийтлэл харвал «Нийтлэлийг мэдэгдэх» дээр дарна уу. Хянагчид шалгаж шийднэ.",
                 "If a photo doesn\u2019t belong, use \u201cReport photo\u201d. If a whole post is fake, a duplicate, in "
                 "the wrong place or offensive, use \u201cReport post\u201d. Our moderators review it and decide."),
    "how_officials": ("Дүүрэг, аймгийн албан хаагчдад: бүртгэл шаардлагагүй. Засъя вэбсайт дээр байршлаар шүүж, "
                      "«Хамгийн яаралтай»-аар эрэмбэлээд (хамгийн өндөр оноотой нь эхэндээ) CSV татаж авна уу.",
                      "For district and aimag officials: no account needed. On the Zasya website, filter by area, "
                      "sort by \u201cMost urgent\u201d (highest score first) and download a CSV."),
    "how_account": ("Асуудал мэдээлэх, засварын зураг илгээх (Засъя аппад) болон дэмжих (вэбсайт эсвэл аппад) нь "
                    "и-мэйл хаягаа баталгаажуулсан бүртгэл шаарддаг. Газрын зураг, жагсаалт үзэх, CSV татах, зураг "
                    "эсвэл нийтлэлийн талаар хянагчдад мэдэгдэхэд бүртгэл хэрэггүй.",
                    "Sending a report or a fix photo (in the Zasya app) and liking an issue (on the website or in the "
                    "app) need an account with a confirmed email address. Browsing the map and the list, downloading "
                    "the CSV and reporting a photo or a post need none."),
    "fix_pending_badge": ("Засвар шалгагдаж байна", "Fix being checked"),
    "fix_pending_body": ("Засагдсаныг харуулсан зураг ирсэн. Одоо шалгагдаж байна.",
                         "Someone sent a photo showing it\u2019s fixed. It is being checked."),
    "fix_mine_pending": ("Таны зураг шалгагдаж байна", "Your photo is being checked"),
    "fix_pending_help": ("Зөвшөөрөгдвөл асуудал «Засагдсан» болно.", "Once it\u2019s approved, the issue moves to Fixed."),
    "fix_mine_rejected": ("Таны илгээсэн засварын зургийг хүлээн аваагүй.", "Your fix photo wasn\u2019t accepted."),
    "after_photo": ("Засагдсаны дараах зураг", "After the fix"),
    "fixed_note": ("Шинээр мэдээлэгдвэл асуудал дахин нээгдэнэ.", "A new report reopens it."),
    "post_flag": ("Нийтлэлийг мэдэгдэх", "Report post"),
    "post_flag_title": ("Энэ нийтлэлд юу буруу байна вэ?", "What\u2019s wrong with this post?"),
    "post_flag_fake": ("Бодит биш, худал", "Not real or fake"),
    "post_flag_duplicate": ("Өөр асуудлын давхардал", "Duplicate of another issue"),
    "post_flag_wrong_place": ("Байршил буруу", "Wrong place"),
    "post_flag_inappropriate": ("Доромжилсон, зохисгүй", "Offensive or inappropriate"),
    "post_flag_other": ("Бусад шалтгаан", "Other reason"),
    "post_flag_thanks": ("Баярлалаа. Хянагчид энэ нийтлэлийг шалгана.", "Thanks. Our moderators will review this post."),
    "post_flagged_already": ("Та мэдэгдсэн", "You reported this"),
}
REMOVED = ("priority", "fixed_vote", "fixed_voted", "fixed_progress")
REMOVED_WEB = ("fixed_help", "about_body", "about_account", "about_moderation", "about_ai", "about_close", "about_blur")


def files(patterns):
    found = []
    for pattern in patterns:
        found += sorted(glob.glob(os.path.join(ROOT, *pattern.split("/")), recursive=True))
    return [path for path in found if os.path.isfile(path) and "node_modules" not in path.split(os.sep)]


def read(path):
    with open(path, encoding="utf-8") as f:
        return f.read()


def find_node():
    for candidate in (os.environ.get("ZASYA_NODE"), shutil.which("node"),
                      os.path.join(os.environ.get("ProgramFiles", r"C:\Program Files"), "nodejs", "node.exe")):
        if candidate and os.path.isfile(candidate):
            return candidate
    return None


def strings_in(value, where=""):
    """(place, text) of every string in a table from strings_check.mjs, at any depth."""
    if isinstance(value, str):
        yield where, value
    elif isinstance(value, list):
        for n, item in enumerate(value):
            yield from strings_in(item, f"{where}[{n}]")
    elif isinstance(value, dict):
        for key, item in value.get("values", value).items():
            yield from strings_in(item, f"{where}.{key}")


class TextFileTests(unittest.TestCase):
    def test_no_em_dash_anywhere_people_read(self):
        checked = files(READ_BY_PEOPLE)
        self.assertGreater(len(checked), 30)
        found = []
        for path in checked:
            for n, line in enumerate(read(path).splitlines(), 1):
                if EM_DASH in line:
                    found.append(f"{os.path.relpath(path, ROOT)}:{n}: {line.strip()[:100]}")
        self.assertEqual(found, [], "em dashes left:\n" + "\n".join(found))

    def test_the_score_is_not_ach_holbogdol(self):
        found = [os.path.relpath(path, ROOT) for path in files(SCORE_WORDS) if "ач холбогд" in read(path).casefold()]
        self.assertEqual(found, [])


class SharedStringTests(unittest.TestCase):
    out = None

    @classmethod
    def setUpClass(cls):
        node = find_node()
        if node is None:
            raise unittest.SkipTest("Node.js not found (set ZASYA_NODE to node.exe)")
        run = subprocess.run([node, HELPER], capture_output=True, encoding="utf-8", timeout=120)
        if run.returncode:
            raise AssertionError(f"strings_check.mjs failed:\n{run.stderr}")
        cls.out = json.loads(run.stdout)

    def tables(self):
        """(name, Mongolian table, English table) of the website and the app."""
        web, app = self.out["web"], self.out["mobile"]
        return (("web", web["mn"], web["en"]), ("app", app["STRINGS"]["mn"], app["STRINGS"]["en"]))

    def test_the_ten_tags_in_order(self):
        web, app = self.out["web"], self.out["mobile"]
        self.assertEqual(tuple(app["TAGS"]), TAGS)
        for lang in ("mn", "en"):
            labels = web[lang]["values"]["tag_label"]
            self.assertEqual(tuple(labels["keys"]), TAGS, f"web {lang}")
            self.assertEqual(tuple(labels["values"][t] for t in TAGS), TAG_LABELS[lang], f"web {lang}")
            self.assertEqual(tuple(app["TAG_LABELS"][lang]["keys"]), TAGS, f"app {lang}")
            self.assertEqual(tuple(app["TAG_LABELS"][lang]["values"][t] for t in TAGS), TAG_LABELS[lang], f"app {lang}")
        self.assertNotIn("TAG_ICONS", app["exports"])

    def test_shared_texts_are_word_for_word_the_same(self):
        for name, mn, en in self.tables():
            for key, (mn_text, en_text) in SHARED.items():
                self.assertEqual(mn["values"].get(key), mn_text, f"{name} mn {key}")
                self.assertEqual(en["values"].get(key), en_text, f"{name} en {key}")

    def test_retired_keys_are_gone(self):
        for name, mn, en in self.tables():
            gone = REMOVED + (REMOVED_WEB if name == "web" else ())
            for lang, table in (("mn", mn), ("en", en)):
                self.assertEqual(sorted(set(gone) & set(table["keys"])), [], f"{name} {lang}")

    def test_mongolian_and_english_have_the_same_keys(self):
        """English may have plural keys of its own (ending in _one); nothing else differs."""
        for name, mn, en in self.tables():
            self.assertEqual(sorted(set(mn["keys"]) - set(en["keys"])), [], f"{name}: only in Mongolian")
            extra = sorted(k for k in set(en["keys"]) - set(mn["keys"]) if not k.endswith("_one"))
            self.assertEqual(extra, [], f"{name}: only in English")

    def test_no_em_dash_in_any_text(self):
        everything = [("web", self.out["web"]), ("app", self.out["mobile"]["all"])]
        found = [f"{name}{where}: {text[:80]}" for name, table in everything for where, text in strings_in(table)
                 if EM_DASH in text]
        self.assertEqual(found, [])


if __name__ == "__main__":
    unittest.main()
