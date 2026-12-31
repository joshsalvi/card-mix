"""16x16 icons: clean-up, storage, yotoicons.com search."""
import hashlib
import html
import io
import re
import time
from collections import Counter, deque

import httpx
from PIL import Image, ImageOps, UnidentifiedImageError

from . import config, db
from .jobs import UserError

Image.MAX_IMAGE_PIXELS = 40_000_000
YI = "https://www.yotoicons.com"
UA = {"User-Agent": f"cardmix/{config.VERSION} (+https://github.com/joshsalvi/card-mix)"}
N = 16


def _near(a, b, tol):
    return abs(a[0] - b[0]) <= tol and abs(a[1] - b[1]) <= tol and abs(a[2] - b[2]) <= tol


def drop_background(im: Image.Image, tol=38) -> Image.Image:
    """Make the flat colour that touches the edges transparent. Leaves images with transparency alone."""
    im = im.convert("RGBA")
    if im.getextrema()[3][0] < 128:
        return im
    w, h = im.size
    px = im.load()
    edge = [(x, y) for x in range(w) for y in (0, h - 1)] + [(x, y) for y in range(h) for x in (0, w - 1)]
    bg = Counter(tuple(c // 16 for c in px[x, y][:3]) for x, y in edge).most_common(1)[0]
    if bg[1] < len(edge) * 0.45:
        return im  # no flat background to remove
    ref = tuple(c * 16 + 8 for c in bg[0])
    q = deque(p for p in edge if _near(px[p], ref, tol))
    seen = set(q)
    while q:
        x, y = q.popleft()
        px[x, y] = (0, 0, 0, 0)
        for n in ((x + 1, y), (x - 1, y), (x, y + 1), (x, y - 1)):
            if n not in seen and 0 <= n[0] < w and 0 <= n[1] < h and _near(px[n], ref, tol):
                seen.add(n)
                q.append(n)
    return im


def _square(im, pad=0.0):
    box = im.getchannel("A").point(lambda a: 255 if a >= 128 else 0).getbbox()
    if not box:
        raise UserError("Nothing was left of the picture once its background was removed.")
    im = im.crop(box)
    side = max(1, round(max(im.size) * (1 + pad)))
    out = Image.new("RGBA", (side, side))
    out.paste(im, ((side - im.width) // 2, side - im.height if pad == 0 else (side - im.height) // 2))
    return out


def shrink(im: Image.Image, colours=14) -> Image.Image:
    """Down to 16x16 by taking the most common colour of each cell, which keeps edges crisp."""
    k = 8
    big = im.resize((N * k, N * k), Image.Resampling.BOX if im.width >= N * k else Image.Resampling.NEAREST)
    alpha = big.getchannel("A").load()
    flat = Image.new("RGB", big.size)
    flat.paste(big.convert("RGB"), mask=big.getchannel("A"))
    pal = flat.quantize(colours, method=Image.Quantize.MEDIANCUT, dither=Image.Dither.NONE).convert("RGB").load()
    out = Image.new("RGBA", (N, N))
    for cy in range(N):
        for cx in range(N):
            cell = [pal[x, y] for y in range(cy * k, cy * k + k) for x in range(cx * k, cx * k + k)
                    if alpha[x, y] >= 128]
            if len(cell) * 2 >= k * k:
                out.putpixel((cx, cy), (*Counter(cell).most_common(1)[0][0], 255))
    return out


def to_icon(data: bytes, remove_bg=True) -> Image.Image:
    try:
        im = Image.open(io.BytesIO(data))
        im.seek(0)
        im = ImageOps.exif_transpose(im).convert("RGBA")
    except (UnidentifiedImageError, OSError, ValueError, Image.DecompressionBombError) as e:
        raise UserError("That file is not a picture this app can read. Use PNG, GIF, JPG or WebP.") from e
    if im.size == (N, N):
        im.putalpha(im.getchannel("A").point(lambda a: 255 if a >= 128 else 0))
        return im
    if max(im.size) > 512:
        im.thumbnail((512, 512), Image.Resampling.LANCZOS)
    if remove_bg:
        im = _square(drop_background(im))
    elif im.width != im.height:
        im = ImageOps.pad(im, (max(im.size),) * 2, color=(0, 0, 0, 0))
    return shrink(im)


def store(im: Image.Image, source: str, label="", link="", author="") -> dict:
    im = im.convert("RGBA")
    clean = Image.new("RGBA", (N, N))
    clean.paste(im, mask=im.getchannel("A"))
    opaque = [clean.getpixel((x, y)) for y in range(N) for x in range(N) if clean.getpixel((x, y))[3]]
    if not opaque:
        raise UserError("That icon is empty.")
    iid = hashlib.sha1(clean.tobytes()).hexdigest()[:16]
    clean.save(config.ICONS / f"{iid}.png", optimize=True)
    with db.write() as c:
        c.execute("INSERT OR IGNORE INTO icons VALUES(?,?,?,?,?,?)",
                  (iid, source, label[:120], link[:300], author[:80], time.time()))
    dark = sum(max(p[:3]) < 40 for p in opaque) / len(opaque)
    return {**get(iid), "dark": dark > 0.6}


def get(iid: str):
    with db.read() as c:
        r = c.execute("SELECT * FROM icons WHERE id=?", (iid,)).fetchone()
        return dict(r) if r else None


def path(iid: str):
    return config.ICONS / f"{iid}.png" if re.fullmatch(r"[0-9a-f]{16}", iid or "") else None


def recent(limit=120):
    with db.read() as c:
        return [dict(r) for r in c.execute("SELECT * FROM icons ORDER BY created DESC LIMIT ?", (limit,))]


# ---------------------------------------------------------------- yotoicons.com
_cache: dict = {}


def _yi(path_, params=None):
    try:
        r = httpx.get(YI + path_, params=params, headers=UA, timeout=20)
    except httpx.HTTPError as e:
        raise UserError("yotoicons.com did not answer. Try again in a minute.") from e
    if r.status_code == 404:
        raise UserError("yotoicons.com has no icon with that number.")
    if r.status_code != 200:
        raise UserError(f"yotoicons.com answered with an error ({r.status_code}).")
    return r


def parse_results(page: str) -> list[dict]:
    out = []
    for m in re.finditer(r'populate_icon_modal\((.*?)\);"', page):
        args = [html.unescape(a).replace("\\'", "'") for a in re.findall(r"'((?:\\'|[^'])*)'", m.group(1))]
        if len(args) == 6 and args[0].isdigit():
            out.append({"id": args[0], "category": args[1], "tags": [t for t in args[2:4] if t],
                        "author": args[4], "downloads": int(args[5]) if args[5].isdigit() else 0,
                        "url": f"{YI}/static/uploads/{args[0]}.png"})
    return out


def yi_search(q: str, page=1) -> dict:
    q = q.strip()[:60]
    key = (q.lower(), page)
    hit = _cache.get(key)
    if hit and time.time() - hit[0] < 3600:
        return hit[1]
    icons = parse_results(_yi("/icons", {"tag": q, "sort": "popular", "type": "singles", "page": page}).text)
    out = {"icons": icons, "page": page,
           "site": str(httpx.URL(YI + "/icons", params={"tag": q, "sort": "popular", "type": "singles"}))}
    if len(_cache) > 300:
        _cache.clear()
    _cache[key] = (time.time(), out)
    return out


def yi_id(ref: str) -> str:
    """An icon number, or a link to its picture. Only yotoicons.com is ever fetched."""
    m = re.fullmatch(r"\s*(\d{1,9})\s*", ref) or re.fullmatch(
        r"\s*(?:https?://)?(?:www\.)?yotoicons\.com/(?:static/)?uploads/(\d{1,9})\.png(?:\?.*)?\s*", ref, re.I)
    if not m:
        raise UserError("Paste a link like https://www.yotoicons.com/static/uploads/278.png "
                        "(on the site: open the icon, then copy the Download link).")
    return m.group(1)


def yi_import(ref: str, label="", author="") -> dict:
    n = yi_id(ref)
    link = f"{YI}/static/uploads/{n}.png"
    return store(to_icon(_yi(f"/static/uploads/{n}.png").content), "yotoicons", label, link, author)


STOP = set("a an the of and or to in on at for with my your our his her its is are be was i you we he she it me us "
           "from by feat ft remastered remaster version live edit mix song theme part pt vol no".split())


# Words that describe rather than name the thing: tried last.
WEAK = set("red blue green yellow orange purple pink black white brown gray grey golden silver little big small old new "
           "good goodnight happy sad sleepy busy baby sweet dear every all one two three time day love like let come go "
           "goes going gone here there where what who when why how this that song dance parade roof".split())


def keywords(title: str) -> list[str]:
    """Words of a title worth searching for, most promising first."""
    t = re.sub(r"\(.*?\)|\[.*?\]", " ", title.lower())
    words = list(dict.fromkeys(w for w in re.findall(r"[^\W\d_]+", t) if len(w) > 2 and w not in STOP))
    words = [w[:-1] if w.endswith("s") and not w.endswith("ss") and len(w) > 4 else w for w in words]
    return sorted(words, key=lambda w: (w in WEAK, -len(w)))[:4]


def best_match(title: str):
    """Top icon for a song title: only one whose tags hold a word from the title. None when nothing fits."""
    for w in keywords(title):
        found = yi_search(w)["icons"]
        for ic in found:  # an icon tagged exactly "moon" beats one tagged "sailor moon"
            if {w, w + "s"} & {t.strip().lower() for t in ic["tags"]}:
                return ic
        for ic in found:
            tags = re.findall(r"[^\W\d_]+", " ".join([ic["category"], *ic["tags"]]).lower())
            if w in tags or w + "s" in tags:
                return ic
    return None


def search_any(q: str, page=1) -> dict:
    """Like yi_search, but a phrase without results falls back to its best single word."""
    r = yi_search(q, page)
    if not r["icons"] and page == 1:
        for w in keywords(q):
            if w != q.strip().lower():
                r2 = yi_search(w)
                if r2["icons"]:
                    return {**r2, "q": w}
    return {**r, "q": q.strip()}


def match_all(job, tasks, on_icon):
    n, made = len(tasks), []
    for k, t in enumerate(tasks):
        job.step(f"Looking for {t['title']}", k, n)
        ic = best_match(t["title"])
        if not ic:
            job.warnings.append(f"{t['title']}: no fitting icon on yotoicons.com")
            continue
        got = yi_import(ic["id"], ", ".join(ic["tags"]), ic["author"])
        made.append(got)
        on_icon(t, got)
        time.sleep(0.4)  # be gentle with a small community site
    job.step("Done", n, n)
    return {"icons": made}
