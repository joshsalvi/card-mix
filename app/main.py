import hashlib
import hmac
import io
import logging
import os
import re
import secrets
import threading
import time
from contextlib import asynccontextmanager
from pathlib import Path
from urllib.parse import urlparse

from fastapi import Body, FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from PIL import Image, ImageOps

from . import audio, cards, config, db, generate, icons, jobs, library, yoto
from .jobs import UserError

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
logging.getLogger("httpx").setLevel(logging.WARNING)
STATIC = Path(__file__).parent / "static"
PASSWORD = os.environ.get("APP_PASSWORD", "")
MAX_BODY = 25_000_000


def _secret() -> bytes:
    f = config.CONFIG / "session.key"
    if not f.exists():
        config.write_private(f, secrets.token_hex(32))
    return f.read_text().encode()


def _sign(exp: int) -> str:
    return hmac.new(_secret(), f"{exp}:{PASSWORD}".encode(), hashlib.sha256).hexdigest()


def signed_in(req: Request) -> bool:
    if not PASSWORD:
        return True
    exp, _, sig = req.cookies.get("cardmix", "").partition(".")
    return exp.isdigit() and int(exp) > time.time() and hmac.compare_digest(sig, _sign(int(exp)))


def _scheduler():
    time.sleep(3)
    while True:
        try:
            hours = float(config.load()["scan_hours"] or 0)
            last = float(db.get_meta("last_scan", "0"))
            if last == 0 or (hours and time.time() - last > hours * 3600):
                if library.source() == "plex" or config.music_roots():
                    jobs.start("scan", library.scan)
        except (UserError, ValueError):
            pass
        time.sleep(900)


@asynccontextmanager
async def life(_):
    config.init_dirs()
    db.init()
    _secret()
    audio.prune()
    if os.environ.get("CARDMIX_NO_SCAN") != "1":
        threading.Thread(target=_scheduler, daemon=True).start()
    yield


app = FastAPI(title="Cardmix", docs_url=None, redoc_url=None, openapi_url=None, lifespan=life)
CSP = ("default-src 'self'; img-src 'self' data: blob: https://www.yotoicons.com; media-src 'self'; "
       "style-src 'self' 'unsafe-inline'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'")


@app.middleware("http")
async def guard(req: Request, call_next):
    p = req.url.path
    if req.method not in ("GET", "HEAD"):
        origin = req.headers.get("origin")
        if origin and urlparse(origin).netloc != req.headers.get("x-forwarded-host", req.headers.get("host")):
            return JSONResponse({"error": "Request from another site refused."}, 403)
        if int(req.headers.get("content-length") or 0) > MAX_BODY:
            return JSONResponse({"error": "That file is over 25 MB."}, 413)
    public = p in ("/login", "/api/health", "/api/login") or p in ("/static/style.css", "/static/icon.png", "/static/login.js")
    if not public and not signed_in(req):
        if p.startswith("/api/"):
            return JSONResponse({"error": "Sign in first."}, 401)
        return RedirectResponse("/login", 303)
    r = await call_next(req)
    r.headers["Content-Security-Policy"] = CSP
    r.headers["X-Content-Type-Options"] = "nosniff"
    r.headers["Referrer-Policy"] = "no-referrer"
    if p == "/" or p.startswith("/static/"):
        r.headers["Cache-Control"] = "no-cache"
    return r


@app.exception_handler(UserError)
async def user_error(_, e):
    return JSONResponse({"error": str(e)}, 400)


@app.exception_handler(HTTPException)
async def http_error(_, e):
    return JSONResponse({"error": str(e.detail)}, e.status_code)


# ------------------------------------------------------------ pages
@app.get("/")
def home():
    return FileResponse(STATIC / "index.html")


@app.get("/login")
def login_page():
    return FileResponse(STATIC / "login.html")


_tries: list[float] = []


@app.post("/api/login")
def login(req: Request, password: str = Body(embed=True)):
    now = time.time()
    _tries[:] = [t for t in _tries if now - t < 300]
    if len(_tries) >= 10:
        raise HTTPException(429, "Too many tries. Wait five minutes.")
    if not PASSWORD or not hmac.compare_digest(password.encode(), PASSWORD.encode()):
        _tries.append(now)
        raise HTTPException(403, "Wrong password.")
    exp = int(now + 30 * 86400)
    r = JSONResponse({"ok": True})
    r.set_cookie("cardmix", f"{exp}.{_sign(exp)}", max_age=30 * 86400, httponly=True, samesite="lax",
                 secure=req.headers.get("x-forwarded-proto", req.url.scheme) == "https")
    return r


@app.get("/callback")
def callback(req: Request):
    try:
        yoto.finish("?" + str(req.url.query))
    except UserError as e:
        import html
        return HTMLResponse(f'<link rel="stylesheet" href="/static/style.css"><main class="lone"><h1>Yoto sign-in failed</h1>'
                            f'<p>{html.escape(str(e))}</p><p><a href="/#settings">Back to settings</a></p></main>', 400)
    return RedirectResponse("/#settings", 303)


# ------------------------------------------------------------ status, settings
@app.get("/api/health")
def health():
    with db.read() as c:
        c.execute("SELECT 1")
    return {"ok": True, "version": config.VERSION}


@app.get("/api/status")
def status():
    with db.read() as c:
        n = c.execute("SELECT count(*) t, (SELECT count(*) FROM albums) a FROM tracks").fetchone()
    scan = jobs.running("scan")
    s = config.load()
    return {"tracks": n["t"], "albums": n["a"], "scan": scan.view() if scan else None, "version": config.VERSION,
            "last_scan": float(db.get_meta("last_scan", "0")), "source": library.source(),
            "folders": [str(p) for p in config.music_roots()], "yoto": yoto.connected(),
            "ai": bool(s["comfyui_url"] or s["ollama_url"]), "comfyui": bool(s["comfyui_url"]),
            "ollama": bool(s["ollama_url"]), "formats": {k: v[3] for k, v in audio.FORMATS.items()}}


@app.get("/api/settings")
def get_settings():
    return config.public()


@app.put("/api/settings")
def put_settings(d: dict = Body()):
    for k in ("plex_url", "comfyui_url", "ollama_url"):
        if d.get(k) and not re.match(r"https?://[^\s/]+", str(d[k])):
            raise UserError("Addresses start with http:// or https://.")
    for k in ("scan_hours", "comfyui_steps"):
        if k in d and not re.fullmatch(r"\d{1,4}", str(d[k]).strip() or "x"):
            raise UserError("Hours and steps must be whole numbers.")
    if any(k.startswith("audio_") for k in d):
        audio.options({k[6:]: v for k, v in d.items() if k.startswith("audio_")})
    config.save(d)
    return config.public()


@app.get("/api/test/{what}")
def test(what: str):
    if what == "plex":
        return {"ok": True, "sections": [s["title"] for s in library.plex_sections()]}
    if what == "comfyui":
        return generate.comfy_status()
    if what == "ollama":
        return {"ok": True, "models": generate.ollama_models()}
    raise HTTPException(404, "Unknown test.")


@app.post("/api/scan")
def scan():
    return jobs.start("scan", library.scan).view()


@app.get("/api/jobs/{jid}")
def job(jid: str):
    j = jobs.get(jid)
    if not j:
        raise HTTPException(404, "That job is gone, probably because the container restarted.")
    return j.view()


@app.delete("/api/jobs/{jid}")
def cancel(jid: str):
    if j := jobs.get(jid):
        j.stop.set()
    return {"ok": True}


# ------------------------------------------------------------ library
@app.get("/api/search")
def search(q: str = "", page: int = 0):
    return library.search(q, max(0, page))


@app.get("/api/albums/{aid}")
def album(aid: str):
    a = library.album(aid)
    if not a:
        raise HTTPException(404, "That album is no longer in the library.")
    return a


def _picture(data: bytes, px: int) -> bytes:
    im = ImageOps.exif_transpose(Image.open(io.BytesIO(data))).convert("RGB")
    im.thumbnail((px, px))
    b = io.BytesIO()
    im.save(b, "JPEG", quality=84)
    return b.getvalue()


@app.get("/api/art/{aid}")
def art(aid: str):
    if not re.fullmatch(r"[0-9a-zA-Z]{1,40}", aid):
        raise HTTPException(404, "No such album.")
    f = config.CACHE / f"art-{aid}.jpg"
    if not f.exists() or time.time() - f.stat().st_mtime > 7 * 86400:
        got = library.album_art(aid)
        try:
            data = _picture(got[0], 320) if got else None
        except Exception:  # noqa: BLE001  broken picture file
            data = None
        if not data:
            return Response(status_code=404, headers={"Cache-Control": "max-age=3600"})
        tmp = f.with_name(f"part-{secrets.token_hex(6)}")
        tmp.write_bytes(data)
        tmp.replace(f)
    return FileResponse(f, media_type="image/jpeg", headers={"Cache-Control": "max-age=86400"})


@app.get("/api/preview/{tid}")
def preview(tid: int):
    t = library.track(tid)
    if not t:
        raise HTTPException(404, "That track is no longer in the library.")
    return FileResponse(audio.preview(t), media_type="audio/mpeg", headers={"Cache-Control": "max-age=3600"})


# ------------------------------------------------------------ cards
@app.get("/api/cards")
def card_list():
    return cards.listing()


@app.post("/api/cards")
def card_new(name: str = Body(embed=True)):
    return cards.create(name)


@app.get("/api/cards/{cid}")
def card_get(cid: str):
    return cards.view(cards.raw(cid))


@app.patch("/api/cards/{cid}")
def card_patch(cid: str, d: dict = Body()):
    if "audio" in d:
        audio.options(d["audio"])

    def fn(c):
        if d.get("name") is not None:
            c["name"] = cards.clean(d["name"]) or c["name"]
        if "audio" in d:
            c["audio"].update({k: str(v) for k, v in d["audio"].items()})
        if "cover" in d and re.fullmatch(r"[0-9a-zA-Z]{0,40}", str(d["cover"])):
            c["cover"] = d["cover"]
        if d.get("forget_yoto"):
            c["yoto_card"] = ""
    return cards.edit(cid, fn)


@app.delete("/api/cards/{cid}")
def card_delete(cid: str):
    cards.delete(cid)
    return {"ok": True}


@app.post("/api/cards/{cid}/items")
def items_add(cid: str, ids: list[int] = Body(embed=True)):
    return cards.add(cid, ids[:500])


@app.patch("/api/cards/{cid}/items/{uid}")
def item_patch(cid: str, uid: str, d: dict = Body()):
    def fn(c):
        i = cards.item(c, uid)
        if d.get("title") is not None:
            i["title"] = cards.clean(d["title"]) or i["track"]["title"]
        if "icon" in d:
            if d["icon"] and not icons.get(d["icon"]):
                raise UserError("That icon no longer exists.")
            i["icon"] = d["icon"]
    return cards.edit(cid, fn)


@app.delete("/api/cards/{cid}/items/{uid}")
def item_delete(cid: str, uid: str):
    return cards.edit(cid, lambda c: c.update(items=[i for i in c["items"] if i["uid"] != uid]))


@app.get("/api/cards/{cid}/items/{uid}/preview")
def item_preview(cid: str, uid: str):
    return FileResponse(audio.preview(cards.item(cards.raw(cid), uid)["track"]), media_type="audio/mpeg")


@app.put("/api/cards/{cid}/order")
def order(cid: str, uids: list[str] = Body(embed=True)):
    return cards.reorder(cid, uids)


@app.post("/api/cards/{cid}/icon-all")
def icon_all(cid: str, icon: str = Body(embed=True)):
    if icon and not icons.get(icon):
        raise UserError("That icon no longer exists.")
    return cards.set_icon(cid, None, icon)


@app.post("/api/cards/{cid}/fit")
def fit(cid: str):
    return cards.fit(cid)


@app.get("/api/cards/{cid}/cover")
def cover(cid: str):
    b = cards.cover_bytes(cards.raw(cid))
    return Response(b, media_type="image/jpeg", headers={"Cache-Control": "no-cache"}) if b else Response(status_code=404)


@app.get("/api/cards/{cid}/label.png")
def label(cid: str):
    c = cards.raw(cid)
    return Response(cards.label_png(c), media_type="image/png", headers={
        "Cache-Control": "no-cache", "Content-Disposition": "inline"})


@app.post("/api/cards/{cid}/cover")
def cover_upload(cid: str, file: UploadFile = File()):
    cards.raw(cid)
    try:
        data = _picture(file.file.read(MAX_BODY), 1200)
    except Exception as e:  # noqa: BLE001
        raise UserError("That file is not a picture this app can read.") from e
    (config.COVERS / f"{cid}.jpg").write_bytes(data)
    return cards.edit(cid, lambda c: c.update(cover="upload"))


@app.post("/api/cards/{cid}/generate")
def gen_missing(cid: str, engine: str = Body("auto", embed=True), replace: bool = Body(False, embed=True)):
    card = cards.raw(cid)
    tasks = [{"track": i["track"], "title": i["title"], "uid": i["uid"]} for i in card["items"]
             if replace or not i["icon"]]
    if not tasks:
        raise UserError("Every track already has an icon.")
    def done(t, ic):
        cards.set_icon(cid, [t["uid"]], ic["id"])
    if engine == "yotoicons":
        return jobs.start("match", icons.match_all, tasks, done).view()
    generate.engine(engine)
    return jobs.start("icons", generate.generate, tasks, engine, done).view()


@app.post("/api/cards/{cid}/export")
def export(cid: str):
    return jobs.start("export", cards.export, cid).view()


@app.get("/api/download/{name}")
def download(name: str, filename: str = "yoto-card.zip"):
    f = config.CACHE / name
    if not re.fullmatch(r"export-[0-9a-f]{12}\.zip", name) or not f.exists():
        raise HTTPException(404, "That download has expired. Prepare it again.")
    return FileResponse(f, media_type="application/zip", filename=cards.safe(filename))


# ------------------------------------------------------------ icons
@app.get("/api/icons")
def icon_list():
    return icons.recent()


@app.get("/api/icons/{iid}.png")
def icon_png(iid: str, name: str = ""):
    p = icons.path(iid)
    if not p or not p.exists():
        raise HTTPException(404, "No such icon.")
    extra = {"filename": cards.safe(name) + ".png"} if name else {}
    return FileResponse(p, media_type="image/png", headers={"Cache-Control": "max-age=31536000, immutable"}, **extra)


@app.post("/api/icons/upload")
def icon_upload(file: UploadFile = File(), remove_bg: bool = Form(True)):
    data = file.file.read(MAX_BODY)
    return icons.store(icons.to_icon(data, remove_bg), "upload", Path(file.filename or "").stem)


@app.post("/api/icons/pixels")
def icon_pixels(pixels: list[str] = Body(embed=True), label: str = Body("", embed=True)):
    if len(pixels) != 256 or not all(p == "" or re.fullmatch(r"#[0-9a-fA-F]{6}", p) for p in pixels):
        raise UserError("That is not a 16x16 icon.")
    im = Image.new("RGBA", (16, 16))
    for n, p in enumerate(pixels):
        if p:
            im.putpixel((n % 16, n // 16), (int(p[1:3], 16), int(p[3:5], 16), int(p[5:7], 16), 255))
    return icons.store(im, "drawn", label)


@app.get("/api/yotoicons")
def yi(q: str, page: int = 1):
    return icons.search_any(q, max(1, page))


@app.post("/api/yotoicons")
def yi_import(ref: str = Body(embed=True), label: str = Body("", embed=True), author: str = Body("", embed=True)):
    return icons.yi_import(ref, label, author)


@app.post("/api/generate")
def gen_one(cid: str = Body(embed=True), uid: str = Body(embed=True), subject: str = Body("", embed=True),
            engine: str = Body("auto", embed=True), count: int = Body(1, embed=True)):
    i = cards.item(cards.raw(cid), uid)
    generate.engine(engine)
    subj = cards.clean(subject)
    n = max(1, min(4, count))

    def work(job):
        s = subj or (generate.subject_for(i["track"], i["title"], unload=generate.engine(engine) == "comfyui")
                     if config.load()["ollama_url"] else i["title"])
        return {**generate.generate(job, [{"track": i["track"], "title": i["title"], "subject": s} for _ in range(n)],
                                    engine), "subject": s}
    return jobs.start("icon", work).view()


# ------------------------------------------------------------ Yoto account
@app.post("/api/yoto/connect")
def yoto_connect(redirect: str = Body(embed=True)):
    return {"url": yoto.begin(redirect)}


@app.post("/api/yoto/finish")
def yoto_finish(url: str = Body(embed=True)):
    yoto.finish(url)
    return {"ok": True}


@app.post("/api/yoto/disconnect")
def yoto_disconnect():
    yoto.disconnect()
    return {"ok": True}


@app.post("/api/cards/{cid}/yoto")
def yoto_push(cid: str):
    return jobs.start("yoto", yoto.push, cid).view()


app.mount("/static", StaticFiles(directory=STATIC), name="static")
