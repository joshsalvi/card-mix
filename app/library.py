"""Music index: tag scan of the mounted folders, or metadata from Plex."""
import hashlib
import os
import re
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import httpx
import mutagen

from . import config, db
from .jobs import UserError

EXT = {".mp3", ".m4a", ".m4b", ".aac", ".flac", ".ogg", ".oga", ".opus", ".wav", ".aif", ".aiff",
       ".wma", ".ape", ".wv", ".mpc", ".alac", ".dsf"}
ART = ("cover", "folder", "front", "album", "albumart", "poster", "thumb")
IMG = (".jpg", ".jpeg", ".png", ".webp")


def source() -> str:
    s = config.load()
    if s["library_source"] in ("folder", "plex"):
        return s["library_source"]
    return "plex" if s["plex_url"] and s["plex_token"] else "folder"


def _int(v):
    m = re.match(r"\s*(\d+)", str(v or ""))
    return int(m.group(1)) if m else 0


def read_tags(path: Path) -> dict:
    t = {"title": path.stem, "artist": "", "albumartist": "", "album": path.parent.name, "year": "",
         "track_no": _int(path.stem), "disc_no": 1, "duration": 0.0, "bitrate": 0,
         "codec": path.suffix[1:].lower()}
    if t["track_no"] > 999:
        t["track_no"] = 0
    try:
        f = mutagen.File(path, easy=True)
    except Exception:  # noqa: BLE001  damaged tags: keep the file name
        f = None
    if f is None:
        return t
    info = f.info
    t["duration"] = float(getattr(info, "length", 0) or 0)
    t["bitrate"] = int(getattr(info, "bitrate", 0) or 0)
    if path.suffix.lower() in (".m4a", ".m4b"):
        t["codec"] = "alac" if "alac" in str(getattr(info, "codec", "")) else "aac"
    tags = f.tags or {}

    def g(*keys):
        for k in keys:
            try:
                v = tags.get(k)
            except (KeyError, ValueError):
                v = None
            if v:
                v = v[0] if isinstance(v, list) else v
                if str(v).strip():
                    return str(v).strip()
        return ""

    t["title"] = g("title", "Title", "TIT2") or t["title"]
    t["artist"] = g("artist", "Author", "TPE1")
    t["albumartist"] = g("albumartist", "album artist", "WM/AlbumArtist", "TPE2")
    t["album"] = g("album", "WM/AlbumTitle", "TALB") or t["album"]
    t["year"] = g("date", "year", "WM/Year", "TDRC")[:4]
    t["track_no"] = _int(g("tracknumber", "WM/TrackNumber", "TRCK")) or t["track_no"]
    t["disc_no"] = _int(g("discnumber", "WM/PartOfSet", "TPOS")) or 1
    return t


def _folder_art(folder: Path, names: list[str]) -> str:
    imgs = [n for n in names if n.lower().endswith(IMG) and not n.startswith("._")]
    for want in ART:
        for n in imgs:
            if Path(n).stem.lower() == want:
                return "file:" + str(folder / n)
    return "file:" + str(folder / imgs[0]) if len(imgs) == 1 else ""


def _put(c, row: dict, album: dict):
    c.execute("INSERT INTO albums VALUES(:id,:title,:artist,:year,:art,:source,:added) ON CONFLICT(id) DO UPDATE SET "
              "title=excluded.title, artist=excluded.artist, year=excluded.year, art=excluded.art", album)
    c.execute("""INSERT INTO tracks(source,path,part,album_id,title,artist,album,track_no,disc_no,duration,codec,bitrate,size,mtime,seen)
      VALUES(:source,:path,:part,:album_id,:title,:artist,:album,:track_no,:disc_no,:duration,:codec,:bitrate,:size,:mtime,:seen)
      ON CONFLICT(path) DO UPDATE SET source=excluded.source, part=excluded.part, album_id=excluded.album_id,
      title=excluded.title, artist=excluded.artist, album=excluded.album, track_no=excluded.track_no,
      disc_no=excluded.disc_no, duration=excluded.duration, codec=excluded.codec, bitrate=excluded.bitrate,
      size=excluded.size, mtime=excluded.mtime, seen=excluded.seen""", row)
    tid = c.execute("SELECT id FROM tracks WHERE path=?", (row["path"],)).fetchone()["id"]
    c.execute("DELETE FROM fts WHERE rowid=?", (tid,))
    c.execute("INSERT INTO fts(rowid,title,artist,album) VALUES(?,?,?,?)",
              (tid, row["title"], f'{row["artist"]} {album["artist"]}', row["album"]))


def _finish(src: str, stamp: int):
    with db.write() as c:
        c.execute("DELETE FROM fts WHERE rowid IN (SELECT id FROM tracks WHERE seen<>? OR source<>?)", (stamp, src))
        c.execute("DELETE FROM tracks WHERE seen<>? OR source<>?", (stamp, src))
        c.execute("DELETE FROM albums WHERE id NOT IN (SELECT DISTINCT album_id FROM tracks)")
    db.set_meta("last_scan", time.time())


def _aid(*parts) -> str:
    return hashlib.sha1("|".join(parts).lower().encode()).hexdigest()[:16]


def scan_folders(job):
    roots = config.music_roots()
    if not roots:
        raise UserError("No music folder is mounted. Set the Music path in the container template.")
    stamp = int(time.time())
    with db.read() as c:
        known = {r["path"]: (r["mtime"], r["size"]) for r in
                 c.execute("SELECT path,mtime,size FROM tracks WHERE source='folder'")}
    count = new = 0
    unreadable = []

    def one(args):
        p, st, art = args
        t = read_tags(p)
        return p, st, art, t

    with ThreadPoolExecutor(4) as pool:
        for root in roots:
            for folder, dirs, names in os.walk(root, onerror=lambda e: unreadable.append(str(e.filename))):
                dirs[:] = sorted(d for d in dirs if not d.startswith((".", "@")))
                files = sorted(n for n in names if Path(n).suffix.lower() in EXT and not n.startswith("._"))
                if not files:
                    continue
                job.step(f"{count:,} tracks found, {new:,} new or changed")
                fp = Path(folder)
                art = _folder_art(fp, names)
                if not art and re.match(r"(cd|dis[ck])\s*\d+$", fp.name, re.I):
                    try:
                        art = _folder_art(fp.parent, os.listdir(fp.parent))
                    except OSError:
                        art = ""
                todo, same = [], []
                for n in files:
                    p = fp / n
                    try:
                        st = p.stat()
                    except OSError:
                        continue
                    count += 1
                    if known.get(str(p)) == (st.st_mtime, st.st_size):
                        same.append(str(p))
                    else:
                        todo.append((p, st, art))
                rows = list(pool.map(one, todo))
                new += len(rows)
                with db.write() as c:
                    c.executemany("UPDATE tracks SET seen=? WHERE path=?", [(stamp, s) for s in same])
                    for p, st, art_, t in rows:
                        artist = t["albumartist"] or ("Various Artists" if len({r[3]["artist"] for r in rows}) > 1
                                                      else t["artist"])
                        base = fp.parent if re.match(r"(cd|dis[ck])\s*\d+$", fp.name, re.I) else fp
                        aid = _aid(str(base), t["album"])
                        _put(c, dict(source="folder", path=str(p), part="", album_id=aid, title=t["title"],
                                     artist=t["artist"] or artist, album=t["album"], track_no=t["track_no"],
                                     disc_no=t["disc_no"], duration=t["duration"], codec=t["codec"],
                                     bitrate=t["bitrate"], size=st.st_size, mtime=st.st_mtime, seen=stamp),
                             dict(id=aid, title=t["album"], artist=artist, year=t["year"],
                                  art=art_ or "embed:" + str(p), source="folder", added=time.time()))
    if unreadable:
        job.warnings.append(f"{len(unreadable)} folders could not be read, first: {unreadable[0]}")
    if not count or unreadable:
        # An unmounted or half-readable share must not wipe the index.
        if not count and known:
            raise UserError("No audio files were found, so the old index was kept. Is the share mounted?")
        if unreadable:
            db.set_meta("last_scan", time.time())
            return {"tracks": count, "new": new}
    _finish("folder", stamp)
    return {"tracks": count, "new": new}


# ---------------------------------------------------------------- Plex
def plex_get(path, params=None, stream=False):
    s = config.load()
    if not (s["plex_url"] and s["plex_token"]):
        raise UserError("Add the Plex address and token in Settings.")
    h = {"X-Plex-Token": s["plex_token"], "Accept": "application/json"}
    try:
        if stream:
            return httpx.stream("GET", s["plex_url"] + path, headers=h, timeout=60)
        r = httpx.get(s["plex_url"] + path, params=params, headers=h, timeout=60)
    except httpx.HTTPError as e:
        raise UserError(f"Plex did not answer at {s['plex_url']} ({type(e).__name__}).") from e
    if r.status_code == 401:
        raise UserError("Plex refused the token.")
    if r.status_code >= 400:
        raise UserError(f"Plex answered with an error ({r.status_code}).")
    return r


def plex_sections():
    d = plex_get("/library/sections").json()["MediaContainer"].get("Directory", [])
    return [{"key": x["key"], "title": x["title"]} for x in d if x.get("type") == "artist"]


def scan_plex(job):
    want = {x.strip().lower() for x in config.load()["plex_sections"].split(",") if x.strip()}
    sections = [x for x in plex_sections() if not want or x["title"].lower() in want]
    if not sections:
        raise UserError("Plex has no matching music library.")
    stamp, count = int(time.time()), 0
    for sec in sections:
        start, total = 0, 1
        while start < total:
            job.step(f"{sec['title']}: {count:,} tracks", start, total)
            mc = plex_get(f"/library/sections/{sec['key']}/all",
                          {"type": 10, "X-Plex-Container-Start": start, "X-Plex-Container-Size": 1000}
                          ).json()["MediaContainer"]
            total = int(mc.get("totalSize", mc.get("size", 0)))
            items = mc.get("Metadata", [])
            if not items:
                break
            with db.write() as c:
                for m in items:
                    media = (m.get("Media") or [{}])[0]
                    part = (media.get("Part") or [{}])[0]
                    if not part.get("file"):
                        continue
                    aid = "p" + str(m.get("parentRatingKey", ""))
                    artist = m.get("grandparentTitle", "")
                    _put(c, dict(source="plex", path=part["file"], part=part.get("key", ""), album_id=aid,
                                 title=m.get("title") or Path(part["file"]).stem,
                                 artist=m.get("originalTitle") or artist, album=m.get("parentTitle", ""),
                                 track_no=m.get("index") or 0, disc_no=m.get("parentIndex") or 1,
                                 duration=(m.get("duration") or 0) / 1000, codec=media.get("audioCodec", ""),
                                 bitrate=(media.get("bitrate") or 0) * 1000, size=part.get("size") or 0,
                                 mtime=0, seen=stamp),
                         dict(id=aid, title=m.get("parentTitle", ""), artist=artist,
                              year=str(m.get("parentYear", "")),
                              art="plex:" + (m.get("parentThumb") or m.get("thumb") or ""),
                              source="plex", added=time.time()))
                    count += 1
            start += len(items)
    if not count:
        raise UserError("Plex returned no tracks, so the old index was kept.")
    _finish("plex", stamp)
    return {"tracks": count}


def scan(job):
    return scan_plex(job) if source() == "plex" else scan_folders(job)


# ---------------------------------------------------------------- queries
def _query(q: str) -> str:
    return " ".join(f'"{w}"*' for w in re.findall(r"\w+", q, re.U)[:8])


TRACK = ("t.id,t.title,t.artist,t.album,t.album_id,t.track_no,t.disc_no,t.duration,t.codec,t.bitrate,t.size")


def search(q: str, page=0, size=40):
    with db.read() as c:
        n = c.execute("SELECT count(*) n FROM tracks").fetchone()["n"]
        m = _query(q)
        if not m:
            albums = c.execute("SELECT id,title,artist,year FROM albums ORDER BY added DESC, title LIMIT ? OFFSET ?",
                               (size, page * size)).fetchall()
            return {"albums": [dict(a) for a in albums], "tracks": [], "indexed": n}
        am = "{artist album} : (" + m + ")"
        albums = c.execute(
            """SELECT a.id,a.title,a.artist,a.year FROM albums a JOIN
               (SELECT t.album_id aid, min(f.rank) r FROM fts f JOIN tracks t ON t.id=f.rowid
                WHERE fts MATCH ? GROUP BY t.album_id) x ON x.aid=a.id ORDER BY x.r LIMIT ? OFFSET ?""",
            (am, size, page * size)).fetchall()
        tracks = c.execute(
            f"""SELECT {TRACK} FROM fts f JOIN tracks t ON t.id=f.rowid WHERE fts MATCH ?
                ORDER BY bm25(fts, 10.0, 4.0, 2.0) LIMIT ? OFFSET ?""", (m, size, page * size)).fetchall()
        return {"albums": [dict(a) for a in albums], "tracks": [dict(t) for t in tracks], "indexed": n}


def album(aid: str):
    with db.read() as c:
        a = c.execute("SELECT id,title,artist,year FROM albums WHERE id=?", (aid,)).fetchone()
        if not a:
            return None
        t = c.execute(f"SELECT {TRACK} FROM tracks t WHERE album_id=? ORDER BY disc_no,track_no,path", (aid,))
        return {**dict(a), "tracks": [dict(x) for x in t]}


def track(tid: int):
    with db.read() as c:
        r = c.execute("SELECT * FROM tracks WHERE id=?", (tid,)).fetchone()
        return dict(r) if r else None


def album_art(aid: str):
    """(bytes, mime) or None."""
    with db.read() as c:
        r = c.execute("SELECT art FROM albums WHERE id=?", (aid,)).fetchone()
    if not r or not r["art"]:
        return None
    kind, _, ref = r["art"].partition(":")
    try:
        if kind == "file":
            return Path(ref).read_bytes(), "image/" + Path(ref).suffix[1:].lower().replace("jpg", "jpeg")
        if kind == "embed":
            return _embedded(Path(ref))
        if kind == "plex" and ref:
            r = plex_get(ref)
            return r.content, r.headers.get("content-type", "image/jpeg")
    except (OSError, UserError):
        return None
    return None


def _embedded(path: Path):
    try:
        f = mutagen.File(path)
    except Exception:  # noqa: BLE001
        return None
    if f is None:
        return None
    for p in getattr(f, "pictures", None) or []:
        return p.data, p.mime or "image/jpeg"
    tags = f.tags or {}
    for k in tags.keys():
        if str(k).startswith("APIC"):
            return tags[k].data, tags[k].mime or "image/jpeg"
    if "covr" in tags and tags["covr"]:
        v = tags["covr"][0]
        return bytes(v), "image/png" if getattr(v, "imageformat", 13) == 14 else "image/jpeg"
    if "metadata_block_picture" in tags:
        import base64
        from mutagen.flac import Picture
        p = Picture(base64.b64decode(tags["metadata_block_picture"][0]))
        return p.data, p.mime
    return None


_skip = 0


def local_file(t: dict) -> Path | None:
    """The track inside this container. Plex paths are matched by their tail, so mounts may differ."""
    global _skip
    p = Path(t["path"])
    if t["source"] == "folder":
        return p if p.is_file() else None
    parts = p.parts[1:]
    for i in [_skip, *range(len(parts))]:
        for root in config.music_roots():
            q = root.joinpath(*parts[i:]) if parts[i:] else root
            if ".." not in parts and q.is_file():
                _skip = i
                return q
    return None
