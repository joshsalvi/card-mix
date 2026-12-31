"""Yoto account: browser sign-in (PKCE) and playlist upload. https://yoto.dev"""
import base64
import hashlib
import json
import secrets
import threading
import time
from urllib.parse import parse_qs, urlencode, urlparse

import httpx

from . import audio, cards, config, icons
from .jobs import UserError

AUTH, API = "https://login.yotoplay.com", "https://api.yotoplay.com"
SCOPE = "user:content:manage user:icons:manage offline_access"
_pending: dict[str, dict] = {}
_lock = threading.Lock()


def _file():
    return config.CONFIG / "yoto.json"


def _tokens():
    try:
        return json.loads(_file().read_text())
    except (OSError, ValueError):
        return {}


def connected():
    return bool(_tokens().get("refresh_token"))


def disconnect():
    _file().unlink(missing_ok=True)


def begin(redirect: str) -> str:
    cid = config.load()["yoto_client_id"]
    if not cid:
        raise UserError("Add your Yoto client ID in Settings first.")
    u = urlparse(redirect)
    if u.scheme not in ("http", "https") or u.path != "/callback":
        raise UserError("That callback address is not valid.")
    ver, state = secrets.token_urlsafe(48), secrets.token_urlsafe(24)
    for k in [k for k, v in _pending.items() if time.time() - v["t"] > 900]:
        del _pending[k]
    _pending[state] = {"ver": ver, "redirect": redirect, "t": time.time(), "cid": cid}
    ch = base64.urlsafe_b64encode(hashlib.sha256(ver.encode()).digest()).rstrip(b"=").decode()
    return AUTH + "/authorize?" + urlencode({
        "audience": API, "scope": SCOPE, "response_type": "code", "client_id": cid, "code_challenge": ch,
        "code_challenge_method": "S256", "redirect_uri": redirect, "state": state})


def finish(url_or_query: str):
    q = parse_qs(urlparse(url_or_query.strip()).query)
    if q.get("error"):
        raise UserError("Yoto said: " + (q.get("error_description") or q["error"])[0][:200])
    p = _pending.pop((q.get("state") or [""])[0], None)
    code = (q.get("code") or [""])[0]
    if not p or not code:
        raise UserError("That sign-in is no longer valid. Start again.")
    _save(_post({"grant_type": "authorization_code", "client_id": p["cid"], "code_verifier": p["ver"],
                 "code": code, "redirect_uri": p["redirect"]}), p["cid"])


def _post(data):
    try:
        r = httpx.post(AUTH + "/oauth/token", data=data, timeout=30)
    except httpx.HTTPError as e:
        raise UserError("Yoto's sign-in server did not answer.") from e
    if r.status_code >= 400:
        if r.status_code in (400, 401, 403) and data["grant_type"] == "refresh_token":
            disconnect()
            raise UserError("Yoto signed this app out. Connect again in Settings.")
        try:
            why = r.json().get("error_description", "")
        except ValueError:
            why = ""
        raise UserError(f"Yoto refused the sign-in ({r.status_code}). {why[:200]}".strip())
    return r.json()


def _save(t, cid, old=""):
    config.write_private(_file(), json.dumps({
        "access_token": t["access_token"], "refresh_token": t.get("refresh_token") or old, "client_id": cid,
        "expires": time.time() + int(t.get("expires_in", 3600))}))


def token(force=False) -> str:
    with _lock:  # refresh tokens work once, so never refresh twice at the same time
        t = _tokens()
        if not t.get("refresh_token"):
            raise UserError("Connect your Yoto account in Settings first.")
        if force or time.time() > t["expires"] - 120:
            _save(_post({"grant_type": "refresh_token", "client_id": t["client_id"],
                         "refresh_token": t["refresh_token"]}), t["client_id"], t["refresh_token"])
            t = _tokens()
        return t["access_token"]


def _api(method, path, **kw):
    for attempt in range(4):
        try:
            r = httpx.request(method, API + path, timeout=kw.get("timeout", 60),
                              params=kw.get("params"), json=kw.get("json"), content=kw.get("content"),
                              headers={"Authorization": "Bearer " + token(force=kw.get("fresh", False)),
                                       "Accept": "application/json", **kw.get("headers", {})})
        except httpx.HTTPError as e:
            # A lost reply to "create" may still have made the card, so that one is never sent twice.
            if attempt == 3 or kw.get("once"):
                raise UserError("Yoto's server did not answer.") from e
            time.sleep(2 ** attempt)
            continue
        if r.status_code == 401 and not kw.get("fresh"):
            kw["fresh"] = True
            continue
        kw["fresh"] = False
        if r.status_code == 429 or (r.status_code >= 500 and not kw.get("once")):
            if attempt < 3:
                time.sleep(2 ** (attempt + 1))
                continue
        return r
    return r


def _json(r, what):
    if r.status_code >= 400:
        raise UserError(f"Yoto refused {what} ({r.status_code}). {r.text[:200]}".strip())
    try:
        return r.json()
    except ValueError as e:
        raise UserError(f"Yoto's answer about {what} could not be read.") from e


def _upload_audio(job, path, name):
    sha = hashlib.sha256()
    with open(path, "rb") as f:
        while b := f.read(1 << 20):
            sha.update(b)
    up = _json(_api("GET", "/media/transcode/audio/uploadUrl", params={"sha256": sha.hexdigest(), "filename": name}),
               "the upload")["upload"]
    if up.get("uploadUrl"):  # null means Yoto already has this exact file
        mime = next(v[2] for v in audio.FORMATS.values() if v[1] == path.suffix[1:])
        try:
            with open(path, "rb") as f:
                r = httpx.put(up["uploadUrl"], content=f, timeout=900,
                              headers={"Content-Type": mime, "Content-Length": str(path.stat().st_size)})
        except httpx.HTTPError as e:
            raise UserError(f"The upload of {name} was cut off. Try again: finished tracks are skipped.") from e
        if r.status_code >= 400:
            raise UserError(f"Yoto's storage refused {name} ({r.status_code}).")
    end = time.time() + 600
    while time.time() < end:
        job.step()
        r = _api("GET", f"/media/upload/{up['uploadId']}/transcoded", params={"loudnorm": "false"})
        if r.status_code == 200:
            t = r.json().get("transcode") or {}
            if t.get("transcodedSha256"):
                return t
        elif r.status_code not in (202, 404):
            _json(r, name)
        time.sleep(1.5)
    raise UserError(f"Yoto took over 10 minutes to process {name}. Try again later.")


def _upload_icon(iid):
    r = _api("POST", "/media/displayIcons/user/me/upload", params={"autoConvert": "false", "filename": iid},
             content=icons.path(iid).read_bytes(), headers={"Content-Type": "image/png"})
    return "yoto:#" + _json(r, "an icon")["displayIcon"]["mediaId"]


def push(job, cid):
    card = cards.raw(cid)
    v = cards.view(card)
    if not card["items"]:
        raise UserError("Add some tracks first.")
    if v["warnings"]:
        raise UserError(v["warnings"][0])
    token()
    o = audio.options(card["audio"])
    n = len(card["items"])
    done_icons, chapters, secs, size = {}, [], 0, 0
    for k, i in enumerate(card["items"], 1):
        job.step(f"Preparing {i['title']}", k - 1, n)
        f, _ = audio.render(i["track"], o, i["title"], k)
        job.step(f"Uploading {i['title']}")
        t = _upload_audio(job, f, f"{k:02d} - {cards.safe(i['title'])}{f.suffix}")
        info = t.get("transcodedInfo") or {}
        icon = None
        p = icons.path(i["icon"])
        if p and p.exists():
            if i["icon"] not in done_icons:
                done_icons[i["icon"]] = _upload_icon(i["icon"])
            icon = done_icons[i["icon"]]
        d, b = info.get("duration") or round(i["track"]["duration"]), info.get("fileSize") or f.stat().st_size
        secs, size = secs + d, size + b
        ch = info.get("channels")
        chapters.append({"key": f"{k:02d}", "title": i["title"], "overlayLabel": str(k),
                         "display": {"icon16x16": icon},
                         "tracks": [{"key": "01", "title": i["title"], "trackUrl": "yoto:#" + t["transcodedSha256"],
                                     "duration": d, "fileSize": b, "format": info.get("format") or "mp3", "type": "audio",
                                     "channels": ch if ch in ("stereo", "mono") else ("mono" if ch == 1 else "stereo"),
                                     "overlayLabel": str(k), "display": {"icon16x16": icon}}]})
    meta = {"media": {"duration": secs, "fileSize": size, "readableFileSize": round(size / 1048576, 1)}}
    if (cov := cards.cover_bytes(card)):
        job.step("Uploading the cover")
        r = _api("POST", "/media/coverImage/user/me/upload", params={"autoconvert": "true", "coverType": "default"},
                 content=cov, headers={"Content-Type": "image/jpeg"})
        if r.status_code < 400:
            meta["cover"] = {"imageL": r.json()["coverImage"]["mediaUrl"]}
        else:
            job.warnings.append("Yoto did not accept the cover picture. The playlist was made without it.")
    job.step("Saving the playlist")
    body = {"title": card["name"], "content": {"chapters": chapters, "playbackType": "linear"}, "metadata": meta}
    if card["yoto_card"]:
        body["cardId"] = card["yoto_card"]
    r = _api("POST", "/content", json=body, once=True)
    if card["yoto_card"] and r.status_code in (403, 404):  # deleted on Yoto's side
        body.pop("cardId")
        r = _api("POST", "/content", json=body, once=True)
    out = _json(r, "the playlist")
    yid = (out.get("card") or out).get("cardId", "")
    cards.edit(cid, lambda c: c.update(yoto_card=yid))
    job.step("Done", n, n)
    return {"card": yid, "updated": bool(body.get("cardId"))}
