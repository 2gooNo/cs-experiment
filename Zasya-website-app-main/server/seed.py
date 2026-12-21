"""Demo data so the map isn't empty on first run. Issues are flagged is_demo=1
and show a "Demo" badge in the apps. Remove with:  python server.py --reset

Demo photos are generated placeholder PNGs, stored as-is: they skip the AI
photo check and the image processing that real uploads go through.
"""

import base64
import random
import struct
import zlib
from datetime import datetime, timedelta, timezone

import server

# (lat, lng, tags, description, reporters, likes, days_ago, fixed)
DEMO = [
    (47.9185, 106.9170, ["pothole"], "Их тойруугийн уулзвар дээр том нүх гарсан, машинууд огцом эргэж байна.", 12, 41, 20, False),
    (47.9212, 106.9053, ["open-manhole"], "Сургуулийн хажууд худгийн таг байхгүй. Хүүхдүүд унах аюултай!", 9, 55, 6, False),
    (47.9143, 106.9632, ["tree", "sidewalk"], "Overgrown tree blocks the sidewalk, you have to walk on the road.", 6, 18, 14, False),
    (47.9079, 106.8792, ["streetlight"], "Гудамжны гэрэл 3 долоо хоног асахгүй байна.", 4, 12, 25, False),
    (47.8932, 106.8911, ["pothole"], "Замын хажуу нурж, гүн нүх үүссэн.", 5, 9, 40, False),
    (47.9431, 106.9210, ["trash"], "Хогийн сав дүүрээд 2 долоо хоног ачигдаагүй.", 3, 7, 3, False),
    (47.9510, 106.8872, ["ice", "sidewalk"], "Шатан дээр мөс тогтсон, хөгшчүүд гулгаж унаж байна.", 7, 23, 50, True),
    (47.9285, 106.7612, ["pothole"], "Road surface completely broken for about 50 metres.", 8, 16, 12, False),
    (47.9352, 106.7501, ["other"], "Автобусны буудлын саравч эвдэрч, шил нь хагарсан.", 3, 14, 9, False),
    (47.8720, 106.8650, ["construction"], "Барилгын хашаа унасан, явган хүний замыг хаасан.", 2, 5, 2, False),
    (47.8795, 106.8998, ["traffic-sign"], "Гэрлэн дохио ажиллахгүй байна, уулзвар аюултай.", 10, 30, 1, False),
    (47.9150, 107.0203, ["open-manhole"], "Худаг задгай, дотор нь ус дүүрсэн.", 6, 19, 5, False),
    (47.9068, 107.0412, ["tree"], "Хуучин мод замын тал руу хазайсан, унах гээд байна.", 2, 6, 17, False),
    (47.9244, 106.9380, ["sidewalk"], "Явган замын хавтангууд хөндийрсөн, тэргэнцэртэй хүн явах боломжгүй.", 4, 11, 22, False),
    (47.9580, 106.9340, ["trash"], "Гэр хорооллын хогийн цэг халиж, хог зам руу тархсан.", 3, 4, 8, False),
    (47.9020, 106.8350, ["pothole", "ice"], "Нүхэнд мөс тогтож гулгаа үүссэн.", 1, 2, 4, False),
    (47.9118, 106.9290, ["streetlight"], "Гүүрэн доор харанхуй, гэрэл огт байхгүй.", 5, 20, 30, False),
    (47.9199, 106.8844, ["other"], "Цахилгааны утас доош унжсан байна.", 7, 26, 2, False),
    (47.8661, 106.9105, ["construction", "sidewalk"], "Шуудуу ухаад хаалт тавиагүй.", 3, 8, 11, True),
    (47.9402, 106.8660, ["pothole"], "Buses swerve around this pothole every morning.", 2, 3, 6, False),
    (47.7532, 107.2471, ["pothole"], "Налайх руу орох замын нүх.", 3, 5, 15, False),
    (47.7805, 108.3690, ["streetlight"], "Багануурын төв гудамжны гэрэл асдаггүй.", 1, 1, 21, False),
    (49.4873, 105.9601, ["open-manhole"], "Дархан, 14-р хорооллын худаг задгай.", 4, 10, 10, False),
    (49.0282, 104.0701, ["tree", "streetlight"], "Эрдэнэт: мод гэрлийг халхалж харанхуй болгосон.", 2, 4, 18, False),
    (48.0710, 114.5330, ["pothole"], "Чойбалсан: төв гудамжны зам эвдэрч, нүх ихэссэн.", 2, 6, 27, False),
    (48.0056, 91.6400, ["pothole"], "Ховд хотын төв зам эвдэрсэн.", 1, 2, 33, False),
    (46.2640, 102.7800, ["trash"], "Арвайхээр: хогийн цэг зам руу халисан.", 2, 3, 13, False),
]

PALETTE = {
    "pothole": ((104, 108, 114), (60, 62, 66), (28, 28, 30)),
    "open-manhole": ((120, 124, 130), (70, 72, 76), (10, 10, 12)),
    "tree": ((150, 196, 230), (86, 120, 70), (40, 110, 50)),
    "sidewalk": ((180, 176, 168), (130, 124, 116), (90, 86, 80)),
    "streetlight": ((24, 30, 60), (10, 12, 24), (250, 210, 90)),
    "trash": ((170, 190, 210), (120, 110, 90), (70, 110, 80)),
    "ice": ((220, 232, 245), (170, 190, 210), (235, 245, 255)),
    "traffic-sign": ((150, 180, 210), (80, 84, 90), (220, 60, 50)),
    "construction": ((190, 200, 210), (150, 120, 90), (240, 150, 30)),
    "other": ((170, 170, 180), (110, 110, 120), (230, 90, 40)),
    "fixed": ((205, 215, 225), (150, 155, 160), (120, 124, 128)),  # the "after" photo of a fixed demo
}


def png(tag, seed):
    """A small generated placeholder picture (gradient + blob) as PNG bytes."""
    w, h = 480, 360
    top, bottom, blob = PALETTE.get(tag, PALETTE["other"])
    rnd = random.Random(seed)
    cx, cy = rnd.randint(150, 330), rnd.randint(160, 240)
    rx, ry = rnd.randint(70, 110), rnd.randint(40, 70)
    rows = []
    for y in range(h):
        t = y / (h - 1)
        bg = bytes(int(top[i] + (bottom[i] - top[i]) * t) for i in range(3))
        row = bytearray(bg * w)
        dy = (y - cy) / ry
        if abs(dy) < 1:
            half = int(rx * (1 - dy * dy) ** 0.5)
            x0, x1 = max(0, cx - half), min(w, cx + half)
            row[x0 * 3:x1 * 3] = bytes(blob) * (x1 - x0)
        rows.append(b"\x00" + bytes(row))

    def chunk(kind, data):
        c = kind + data
        return struct.pack(">I", len(data)) + c + struct.pack(">I", zlib.crc32(c) & 0xFFFFFFFF)

    return (b"\x89PNG\r\n\x1a\n"
            + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(b"".join(rows), 6))
            + chunk(b"IEND", b""))


def iso(dt):
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


def run(db_path):
    with server.db() as conn:
        if conn.execute("SELECT COUNT(*) FROM issues").fetchone()[0]:
            print("Database not empty; skipping demo seed.")
            return
        rnd = random.Random(7)
        now = datetime.now(timezone.utc)
        for n, (lat, lng, tags, desc, reporters, likes, days, fixed) in enumerate(DEMO):
            created = now - timedelta(days=days, hours=rnd.randint(0, 20))
            first = None
            for r in range(reporters):
                photo = base64.b64encode(png(tags[0], n * 100 + r)).decode()
                body = {
                    "photo": photo,
                    "lat": lat + rnd.uniform(-0.00008, 0.00008),
                    "lng": lng + rnd.uniform(-0.00008, 0.00008),
                    "accuracy": rnd.randint(4, 20),
                    "device_id": f"demo-device-{n:02d}-{r:02d}",
                    "description": desc if r == 0 else "",
                    "tags": tags,
                }
                if first:
                    body["issue_id"] = first
                res = server.create_demo_report(conn, body)
                first = res["issue_id"]
                ts = iso(created + timedelta(days=days * r / max(reporters, 1)))
                conn.execute("UPDATE reports SET created_at=? WHERE id=?", (ts, res["report_id"]))
            for k in range(likes):  # stored like the anonymous likes from before accounts (no demo accounts)
                conn.execute("INSERT INTO likes (issue_id, device_id, created_at) VALUES (?,?,?)",
                             (first, f"demo-liker-{k:03d}", iso(now)))
            last = conn.execute("SELECT MAX(created_at) FROM reports WHERE issue_id=?", (first,)).fetchone()[0]
            conn.execute("UPDATE issues SET created_at=?, updated_at=? WHERE id=?", (iso(created), last, first))
            if fixed:  # a fix photo a moderator approved (no account: the demo has none)
                photo = server.write_upload(png("fixed", n * 100 + 99), "png")
                conn.execute(
                    """INSERT INTO fix_claims (issue_id, user_id, photo, thumb, lat, lng, accuracy, distance_m,
                                               faces_blurred, status, reviewed_by, reviewed_at, created_at)
                       VALUES (?, NULL, ?, '', ?, ?, 6, 3, 0, 'approved', 'moderator', ?, ?)""",
                    (first, photo, round(lat, 3), round(lng, 3), iso(now - timedelta(days=1)),
                     iso(now - timedelta(days=2))))
                conn.execute("UPDATE issues SET status='fixed', fixed_at=? WHERE id=?",
                             (iso(now - timedelta(days=1)), first))
            server.refresh_counts(conn, first)
    print(f"Seeded {len(DEMO)} demo issues.")
