"""Cards (tracklists). The browser only ever sends ids; file paths stay on the server."""
import csv
import io
import json
import re
import threading
import time
import uuid
import zipfile
from pathlib import Path

from . import audio, config, db, icons, library
from .jobs import UserError

_lock = threading.RLock()
KEEP = ("source", "path", "part", "album_id", "title", "artist", "album", "duration", "codec", "bitrate", "size")


def _load(cid):
    with db.read() as c:
        r = c.execute("SELECT data FROM cards WHERE id=?", (cid,)).fetchone()
    if not r:
        raise UserError("That card no longer exists.")
    return json.loads(r["data"])


def _save(card):
    with db.write() as c:
        c.execute("INSERT OR REPLACE INTO cards VALUES(?,?,?)", (card["id"], json.dumps(card), time.time()))


def edit(cid, fn):
    with _lock:
        card = _load(cid)
        fn(card)
        _save(card)
    return view(card)


def raw(cid):
    return _load(cid)


def listing():
    with db.read() as c:
        rows = c.execute("SELECT data FROM cards ORDER BY updated DESC").fetchall()
    out = []
    for r in rows:
        d = json.loads(r["data"])
        out.append({"id": d["id"], "name": d["name"], "count": len(d["items"]),
                    "duration": sum(i["track"]["duration"] for i in d["items"])})
    return out


def create(name):
    card = {"id": uuid.uuid4().hex[:12], "name": clean(name) or "New card", "items": [], "audio": {},
            "cover": "", "yoto_card": ""}
    with _lock:
        _save(card)
    return view(card)


def clean(s):
    return re.sub(r"[\x00-\x1f]+", " ", str(s or "")).strip()[:120]


def delete(cid):
    with _lock:
        _load(cid)
        with db.write() as c:
            c.execute("DELETE FROM cards WHERE id=?", (cid,))
    (config.COVERS / f"{cid}.jpg").unlink(missing_ok=True)


def add(cid, ids):
    def fn(card):
        for tid in ids:
            t = library.track(int(tid))
            if not t:
                raise UserError("That track is no longer in the library. Search again.")
            if len(card["items"]) >= audio.MAX_TRACKS:
                raise UserError(f"A Yoto card holds {audio.MAX_TRACKS} tracks at most.")
            card["items"].append({"uid": uuid.uuid4().hex[:10], "track": {k: t[k] for k in KEEP},
                                  "title": t["title"], "icon": ""})
    return edit(cid, fn)


def item(card, uid):
    for i in card["items"]:
        if i["uid"] == uid:
            return i
    raise UserError("That track is no longer on the card.")


def set_icon(cid, uids, iid):
    def fn(card):
        for i in card["items"]:
            if uids is None or i["uid"] in uids:
                i["icon"] = iid
    return edit(cid, fn)


def reorder(cid, uids):
    def fn(card):
        pos = {u: n for n, u in enumerate(uids)}
        card["items"].sort(key=lambda i: pos.get(i["uid"], 10**6))
    return edit(cid, fn)


def cover_bytes(card):
    f = config.COVERS / f"{card['id']}.jpg"
    if card["cover"] == "upload" and f.exists():
        return f.read_bytes()
    aid = card["cover"] if card["cover"] not in ("", "upload") else \
        (card["items"][0]["track"]["album_id"] if card["items"] else "")
    got = library.album_art(aid) if aid else None
    if not got:
        return None
    from PIL import Image, ImageOps
    try:
        im = ImageOps.exif_transpose(Image.open(io.BytesIO(got[0]))).convert("RGB")
    except Exception:  # noqa: BLE001
        return None
    im.thumbnail((1200, 1200))
    b = io.BytesIO()
    im.save(b, "JPEG", quality=90)
    return b.getvalue()


def label_png(card) -> bytes:
    """Printable face for a Make Your Own card: 54 x 85.6 mm at 300 dpi, art on top, name and icons below."""
    from PIL import Image, ImageDraw, ImageFont, ImageOps
    w, h = 638, 1011
    im = Image.new("RGB", (w, h), (24, 32, 58))
    if (cov := cover_bytes(card)):
        im.paste(ImageOps.fit(Image.open(io.BytesIO(cov)), (w, w)), (0, 0))
    d = ImageDraw.Draw(im)
    lines, size = [], 64
    while size >= 26:
        font, lines = ImageFont.load_default(size), [""]
        for word in card["name"].split():
            trial = (lines[-1] + " " + word).strip()
            if d.textlength(trial, font) <= w - 80 or not lines[-1]:
                lines[-1] = trial
            else:
                lines.append(word)
        if len(lines) * size * 1.15 <= 190 and all(d.textlength(x, font) <= w - 80 for x in lines):
            break
        size -= 4
    for k, x in enumerate(lines[:6]):
        d.text((40, w + 34 + k * size * 1.15), x, font=font, fill="white")
    seen = list(dict.fromkeys(i["icon"] for i in card["items"] if i["icon"]))[:6]
    for k, iid in enumerate(seen):
        p = icons.path(iid)
        if p and p.exists():
            ic = Image.open(p).convert("RGBA").resize((80, 80), Image.Resampling.NEAREST)
            im.paste(ic, (40 + k * 95, h - 122), ic)
    b = io.BytesIO()
    im.save(b, "PNG", dpi=(300, 300))
    return b.getvalue()


def view(card):
    o = audio.options(card["audio"])
    total = secs = 0
    items, warn = [], []
    for n, i in enumerate(card["items"], 1):
        t = i["track"]
        size = audio.estimate(t, o)
        total += size
        secs += t["duration"]
        flag = ""
        if t["duration"] > audio.MAX_TRACK_MIN * 60:
            flag = "Longer than 60 minutes"
        elif size > audio.MAX_TRACK_MB * 1e6:
            flag = "Over 100 MB"
        items.append({"uid": i["uid"], "n": n, "title": i["title"], "icon": i["icon"], "artist": t["artist"],
                      "album": t["album"], "album_id": t["album_id"], "duration": t["duration"], "codec": t["codec"],
                      "bitrate": t["bitrate"], "est": size, "flag": flag,
                      "keep": audio.keeps(o, t["codec"], (t["bitrate"] or 0) / 1000, t["duration"], t["size"])})
    if total > audio.MAX_CARD_MB * 1e6:
        warn.append("Over Yoto's 500 MB limit for one card. Use a lower bitrate or fewer tracks.")
    if secs > audio.MAX_CARD_MIN * 60:
        warn.append("Over Yoto's 5 hour limit for one card. Split it into two.")
    if any(i["flag"] for i in items):
        warn.append("Some tracks are over the limit for a single track (100 MB or 60 minutes).")
    return {"id": card["id"], "name": card["name"], "items": items, "audio": o, "cover": card["cover"],
            "cover_v": int(time.time()) if card["cover"] == "upload" else 0,
            "bytes": total, "duration": secs, "warnings": warn, "yoto_card": card["yoto_card"]}


def fit(cid):
    """Highest bitrate that keeps the card under 500 MB."""
    def fn(card):
        o = audio.options(card["audio"])
        rates = audio.FORMATS[o["format"]][3]
        if not rates:
            o["format"], rates = "mp3", audio.FORMATS["mp3"][3]
        for b in sorted(rates, reverse=True):
            o.update(mode="cbr", bitrate=str(b))
            sizes = [audio.estimate(i["track"], o) for i in card["items"]]
            if sum(sizes) <= audio.MAX_CARD_MB * 0.98e6 and all(s <= audio.MAX_TRACK_MB * 0.98e6 for s in sizes):
                break
        else:
            raise UserError("Even the lowest bitrate is too big for one card. Remove some tracks.")
        card["audio"].update(o)
    return edit(cid, fn)


# ---------------------------------------------------------------- download
def safe(name, limit=80):
    s = re.sub(r'[<>:"/\\|?*\x00-\x1f]+', " ", name)
    return re.sub(r"\s+", " ", s).strip(" .")[:limit].strip(" .") or "untitled"


HOWTO = """HOW TO PUT "{name}" ON A YOTO CARD

1. Unzip this folder on a computer.
2. Open https://my.yotoplay.com/my-cards and sign in with your Yoto account.
3. Press New Playlist, then add every file from the "audio" folder. The numbers keep them in order.
4. Name the playlist. Add cover.jpg as its picture if you like.
5. For each track: press the round icon beside it, open My Icons, upload the file with the same number from the
   "icons" folder, then press it to use it.
6. Save.
7. In the Yoto app: open the playlist, press the three dots, choose Link to a Card, and put a Make Your Own card
   in the player. A green tick means it worked.

card-label.png is a sticker for the blank card. Print it at 100% (54 x 85.6 mm).

Yoto's limits for one card: 100 tracks, 500 MB, 5 hours. For one track: 100 MB, 60 minutes.
The icons are 16x16 PNGs with a transparent background. Black does not light up on the player.

{tracks}
"""


def export(job, cid):
    card = raw(cid)
    if not card["items"]:
        raise UserError("Add some tracks first.")
    o = audio.options(card["audio"])
    n = len(card["items"])
    width = max(2, len(str(n)))
    audio.prune()
    out = config.CACHE / f"export-{job.id}.zip"
    root = safe(card["name"])
    rows, ok = [], 0
    try:
        with zipfile.ZipFile(out, "w", zipfile.ZIP_STORED) as z:
            for k, i in enumerate(card["items"], 1):
                job.step(f"Preparing {i['title']}", k - 1, n)
                stem = f"{k:0{width}d} - {safe(i['title'])}"
                name = ""
                try:
                    f, _ = audio.render(i["track"], o, i["title"], k)
                    name = f"{stem}{f.suffix}"
                    z.write(f, f"{root}/audio/{name}")
                    ok += 1
                    if f.stat().st_size > audio.MAX_TRACK_MB * 1e6:
                        job.warnings.append(f"{i['title']} is over Yoto's 100 MB limit for a track.")
                except UserError as e:
                    job.warnings.append(f"{i['title']}: {e}")
                icon = icons.path(i["icon"])
                has = bool(icon and icon.exists())
                if has:
                    z.write(icon, f"{root}/icons/{stem}.png")
                meta = icons.get(i["icon"]) if has else None
                rows.append([k, i["title"], i["track"]["artist"], i["track"]["album"], round(i["track"]["duration"]),
                             name, f"{stem}.png" if has else "", (meta or {}).get("link", ""), (meta or {}).get("author", "")])
            if not ok:
                raise UserError(job.warnings[0] if job.warnings else "Nothing could be prepared.")
            if (cov := cover_bytes(card)):
                z.writestr(f"{root}/cover.jpg", cov)
            z.writestr(f"{root}/card-label.png", label_png(card))
            s = io.StringIO()
            w = csv.writer(s)
            w.writerow(["number", "title", "artist", "album", "seconds", "audio file", "icon file", "icon link", "icon author"])
            # A leading = + - @ would run as a formula in a spreadsheet.
            w.writerows([["'" + c if isinstance(c, str) and c[:1] in "=+-@" and c else c for c in r] for r in rows])
            z.writestr(f"{root}/tracklist.csv", "\ufeff" + s.getvalue())
            z.writestr(f"{root}/HOW TO.txt", HOWTO.format(
                name=card["name"], tracks="\n".join(f"{r[0]:>3}. {r[1]}{'' if r[6] else '   (no icon)'}" for r in rows)))
    except BaseException:
        out.unlink(missing_ok=True)
        raise
    job.step("Ready", n, n)
    return {"file": out.name, "name": f"{root}.zip", "size": out.stat().st_size, "tracks": ok}
