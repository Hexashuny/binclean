# -*- coding: utf-8 -*-
"""Seed BinClean with demo reports (illustrated placeholder photos).

Usage:
    python3 seed_demo.py            # seed once (skips if DB already has data)
    python3 seed_demo.py --reset    # remove previously seeded demo rows, then re-seed

Demo rows are tracked by id in the `meta` table so --reset never touches
reports created through the app.
"""
import argparse
import io
import json
import os
import random
import sqlite3
import sys
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

BASE = Path(__file__).resolve().parent
sys.path.insert(0, str(BASE))
import app as binclean  # noqa: E402  (initialises schema + users)

W, H = 1280, 800


def font(size: int):
    try:
        return ImageFont.load_default(size=size)
    except TypeError:  # Pillow < 10.1
        return ImageFont.load_default()


def gradient(top, bottom):
    im = Image.new("RGB", (1, H))
    for y in range(H):
        t = y / (H - 1)
        im.putpixel((0, y), tuple(int(a + (b - a) * t) for a, b in zip(top, bottom)))
    return im.resize((W, H))


def draw_scene(label: str, cleaned: bool) -> bytes:
    rnd = random.Random(label)
    if cleaned:
        im = gradient((206, 236, 221), (240, 250, 244))
        ground, road = (196, 214, 201), (206, 218, 208)
    else:
        im = gradient((222, 226, 221), (238, 233, 224))
        ground, road = (188, 178, 160), (172, 164, 148)
    d = ImageDraw.Draw(im)
    d.rectangle([0, 560, W, H], fill=ground)
    d.rectangle([0, 648, W, H], fill=road)

    bx, by, bw, bh = 520, 360, 260, 300
    body = (16, 122, 84) if cleaned else (24, 92, 66)
    lid = (22, 142, 98) if cleaned else (34, 110, 80)
    d.ellipse([bx + 40, by + bh - 18, bx + 96, by + bh + 38], fill=(40, 40, 42))
    d.ellipse([bx + bw - 96, by + bh - 18, bx + bw - 40, by + bh + 38], fill=(40, 40, 42))
    d.rounded_rectangle([bx, by + 40, bx + bw, by + bh], 26, fill=body)
    d.rounded_rectangle([bx - 16, by, bx + bw + 16, by + 52], 16, fill=lid)
    d.rounded_rectangle([bx + bw // 2 - 22, by - 20, bx + bw // 2 + 22, by + 8], 8, fill=lid)
    for i in range(3):
        x = bx + 70 + i * 60
        d.line([x, by + 90, x, by + bh - 40], fill=(12, 70, 50), width=8)

    if cleaned:
        for _ in range(18):
            x = rnd.randint(bx - 150, bx + bw + 170)
            y = rnd.randint(by - 40, by + bh - 60)
            s = rnd.randint(5, 11)
            d.line([x - s, y, x + s, y], fill=(255, 255, 255), width=3)
            d.line([x, y - s, x, y + s], fill=(255, 255, 255), width=3)
    else:
        for _ in range(14):
            x = rnd.randint(bx - 160, bx + bw + 180)
            y = rnd.randint(560, 748)
            r = rnd.randint(14, 34)
            d.ellipse([x - r, y - r, x + r, y + r],
                      fill=rnd.choice([(58, 58, 62), (84, 74, 58), (66, 88, 66)]))
        for _ in range(9):
            x = rnd.randint(bx + 30, bx + bw - 30)
            y = rnd.randint(by + 120, by + bh - 30)
            r = rnd.randint(4, 10)
            d.ellipse([x - r, y - r, x + r, y + r], fill=(12, 64, 46))

    # No text label baked in — the UI overlays its own Before/After chrome.
    f2 = font(22)
    d.text((W - 330, H - 44), "BinClean · demo photo", font=f2,
           fill=(96, 112, 102) if cleaned else (104, 96, 84))
    buf = io.BytesIO()
    im.save(buf, "JPEG", quality=84, optimize=True)
    return buf.getvalue()


DEMO = [
    dict(username="priya", title="Overflowing bin near MVIT Gate 2",
         desc="The bin outside gate 2 is overflowing and spilling onto the footpath. Strong smell in the mornings.",
         pin="562157", lat=13.1544, lon=77.6113, hours=3, status="reported"),
    dict(username="arjun", title="Bin not emptied behind Hostel Block C",
         desc="Same bin, third day in a row. Bags are piling up next to it now.",
         pin="562157", lat=13.1511, lon=77.6072, hours=9, status="reported"),
    dict(username="user", title="Garbage pile at Chikkabanavara bus stop",
         desc="Waste dumped beside the bus shelter. Please clear it before the weekend rush.",
         pin="560090", lat=13.0996, lon=77.5101, hours=27, status="reported"),
    dict(username="meera", title="Market bin overflowing — Rajanukunte main road",
         desc="Vegetable waste dumped around the community bin behind the market. Flies everywhere.",
         pin="560064", lat=13.1758, lon=77.5590, hours=52, status="reported"),
    dict(username="kiran", title="Construction debris near the lake path",
         desc="Bags of debris blocking half the walking path along the lake.",
         pin="560064", lat=13.1180, lon=77.6220, hours=8, status="reported"),
    dict(username="priya", title="Community bin cleaned — temple street",
         desc="Bin was overflowing after the festival. Crew cleaned and disinfected it.",
         pin="562157", lat=13.1490, lon=77.6180, hours=70, status="cleaned", after=5),
    dict(username="user", title="Canteen bin restored after lunch rush",
         desc="Bin near the canteen was full by 2pm. Cleared and washed the same evening.",
         pin="562157", lat=13.1525, lon=77.6098, hours=120, status="cleaned", after=6),
    dict(username="arjun", title="Street corner bin deep-cleaned",
         desc="Odour complaint from residents. Bin pressure-washed and sanitised.",
         pin="560064", lat=13.1602, lon=77.5740, hours=164, status="cleaned", after=30),
    dict(username="meera", title="Bus stand bin emptied and washed",
         desc="Overflow after the morning rush, cleaned before the evening peak.",
         pin="560090", lat=13.1042, lon=77.5152, hours=204, status="cleaned", after=9),
]


def reset_demo(conn: sqlite3.Connection) -> None:
    row = conn.execute("SELECT v FROM meta WHERE k='demo_ids'").fetchone()
    if row:
        for rid in json.loads(row["v"]):
            r = conn.execute(
                "SELECT image, cleaned_image FROM reports WHERE id=?", (rid,)
            ).fetchone()
            if r:
                binclean.delete_image(r["image"])
                binclean.delete_image(r["cleaned_image"])
            conn.execute("DELETE FROM reports WHERE id=?", (rid,))
        conn.execute("DELETE FROM meta WHERE k='demo_ids'")
        print(f"removed {len(json.loads(row['v']))} previously seeded demo reports")
    # Pre-tracking seeds can't be told apart from user reports — leave them.


def run(force: bool = False) -> None:
    binclean.UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(binclean.DB_PATH) as conn:
        conn.row_factory = sqlite3.Row
        if not force:
            if conn.execute("SELECT COUNT(*) c FROM reports").fetchone()["c"] >= 8:
                print("skip: database already has reports")
                return
            if conn.execute("SELECT 1 FROM meta WHERE k='demo_seeded'").fetchone():
                print("skip: demo already seeded")
                return

        def ensure_user(uname: str) -> int:
            row = conn.execute("SELECT id, name FROM users WHERE username=?", (uname,)).fetchone()
            display = "Demo Citizen" if uname == "user" else uname.capitalize()
            if row:
                if not (row["name"] or "").strip():
                    conn.execute("UPDATE users SET name=? WHERE id=?", (display, row["id"]))
                return row["id"]
            return conn.execute(
                "INSERT INTO users (username, password_hash, name) VALUES (?,?,?)",
                (uname, binclean.hash_password(os.urandom(16).hex()), display),
            ).lastrowid

        now = datetime.now(timezone.utc)
        demo_ids = []
        for item in DEMO:
            uid = ensure_user(item["username"])
            created = now - timedelta(hours=item["hours"])
            img_name = binclean.save_image(draw_scene(item["title"][:38], cleaned=False))
            cleaned_img = None
            cleaned_at = None
            if item["status"] == "cleaned":
                cleaned_img = binclean.save_image(draw_scene("After — cleaned", cleaned=True))
                cleaned_at = (created + timedelta(hours=item.get("after", 6))).strftime("%Y-%m-%d %H:%M:%S")
            rid = conn.execute(
                """INSERT INTO reports (user_id, username, title, description, pincode,
                       latitude, longitude, image, cleaned_image, status, created_at, cleaned_at)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?)""",
                (uid, item["username"], item["title"], item["desc"], item["pin"],
                 item["lat"], item["lon"], img_name, cleaned_img, item["status"],
                 created.strftime("%Y-%m-%d %H:%M:%S"), cleaned_at),
            ).lastrowid
            demo_ids.append(rid)
        conn.execute(
            "INSERT OR REPLACE INTO meta (k, v) VALUES ('demo_seeded','1')"
        )
        conn.execute(
            "INSERT OR REPLACE INTO meta (k, v) VALUES ('demo_ids', ?)",
            (json.dumps(demo_ids),),
        )
    print(f"seeded {len(DEMO)} demo reports into {binclean.DB_PATH}")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--reset", action="store_true", help="remove seeded demos first")
    a = ap.parse_args()
    if a.reset:
        with sqlite3.connect(binclean.DB_PATH) as conn:
            conn.row_factory = sqlite3.Row
            reset_demo(conn)
    run(force=a.reset)
