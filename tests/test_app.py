import io, json, os, subprocess, sys, tempfile, time, zipfile
from pathlib import Path
from urllib.parse import parse_qs, urlparse
import pytest

T = Path(tempfile.mkdtemp()); M = T / "music"; os.environ.update(CONFIG_DIR=str(T / "cfg"), MUSIC_DIRS=str(M), CARDMIX_NO_SCAN="1")
sys.path[:0] = [str(Path(__file__).parent), str(Path(__file__).parent.parent)]
import fakes  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from PIL import Image  # noqa: E402


def tone(path, args, title, artist, album, n, sec=3, extra=()):
    path.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", f"sine=frequency={300 + 90 * n}:duration={sec}", *args,
                    "-metadata", f"title={title}", "-metadata", f"artist={artist}", "-metadata", f"album={album}", "-metadata", f"track={n}", *extra, str(path)], check=True)


@pytest.fixture(scope="session")
def c():
    A = M / "Moon Band" / "Night Sky"
    tone(A / "01.flac", ["-ar", "96000", "-sample_fmt", "s32", "-ac", "2"], "Yellow Moon", "Moon Band", "Night Sky", 1)
    tone(A / "02.mp3", ["-b:a", "128k", "-ac", "2"], "Café Stars / Part: 2", "Moon Band", "Night Sky", 2)
    tone(A / "03.m4a", ["-c:a", "alac"], "Dinosaur Dance", "Moon Band", "Night Sky", 3)
    tone(A / "04.opus", ["-c:a", "libopus"], "=SUM(A1)", "Moon Band", "Night Sky", 4)
    Image.new("RGB", (600, 600), "navy").save(A / "cover.jpg")
    B = M / "Various" / "Kids Mix"
    tone(B / "CD1" / "01.wav", [], "Bus Song", "Ann", "Kids Mix", 1); tone(B / "CD2" / "01.ogg", ["-c:a", "libvorbis"], "Train Song", "Bob", "Kids Mix", 1)
    (B / "broken.mp3").write_bytes(b"not audio"); (B / "._01.mp3").write_bytes(b"x")
    from app import main
    with TestClient(main.app) as cl: yield cl


def wait(c, r):
    assert r.status_code == 200, r.text
    j = r.json()
    for _ in range(600):
        if j["state"] != "running": return j
        time.sleep(.05); j = c.get("/api/jobs/" + j["id"]).json()
    raise AssertionError("stuck")


def ok(r): assert r.status_code == 200, r.text; return r.json()


def tid(c, q): return ok(c.get("/api/search", params={"q": q}))["tracks"][0]["id"]


def test_scan_search(c):
    j = wait(c, c.post("/api/scan")); assert j["result"] == {"tracks": 7, "new": 7}, j
    assert wait(c, c.post("/api/scan"))["result"]["new"] == 0
    r = ok(c.get("/api/search?q=yel mo")); assert r["tracks"][0]["title"] == "Yellow Moon"
    assert ok(c.get("/api/search?q=cafe"))["tracks"][0]["title"].startswith("Café")
    assert ok(c.get("/api/search?q=night"))["albums"][0]["artist"] == "Moon Band"
    assert ok(c.get("/api/search", params={"q": '"*) OR x:'}))["tracks"] == []
    k = ok(c.get("/api/search?q=kids"))["albums"][0]; assert len(ok(c.get("/api/albums/" + k["id"]))["tracks"]) == 2  # both discs, one album
    n = ok(c.get("/api/search?q=night"))["albums"][0]["id"]; assert c.get("/api/art/" + n).headers["content-type"] == "image/jpeg"
    assert ok(c.get("/api/search?q=dinosaur"))["tracks"][0]["codec"] == "alac"


def test_preview_range(c):
    r = c.get(f"/api/preview/{tid(c, 'yellow')}", headers={"Range": "bytes=0-99"}); assert r.status_code == 206 and len(r.content) == 100
    assert c.get(f"/api/preview/{tid(c, 'broken')}").status_code == 400


def card(c, *qs):
    k = ok(c.post("/api/cards", json={"name": 'Bed: "time"'})); return ok(c.post(f"/api/cards/{k['id']}/items", json={"ids": [tid(c, q) for q in qs]}))


def info(path):
    return json.loads(subprocess.run(["ffprobe", "-v", "error", "-show_streams", "-show_format", "-of", "json", str(path)], capture_output=True, text=True, check=True).stdout)


@pytest.mark.parametrize("o,codec,rate,ch", [
    ({"format": "mp3", "bitrate": "192"}, "mp3", "44100", 2), ({"format": "mp3", "mode": "vbr", "quality": "4", "channels": "mono"}, "mp3", "44100", 1),
    ({"format": "m4a", "bitrate": "96", "rate": "22050"}, "aac", "22050", 2), ({"format": "opus", "bitrate": "64"}, "opus", "48000", 2),
    ({"format": "flac", "rate": "source"}, "flac", "96000", 2), ({"format": "wav"}, "pcm_s16le", "44100", 2),
    ({"format": "mp3", "bitrate": "128", "loudness": "-16", "trim": "true"}, "mp3", "44100", 2)])
def test_transcode(c, o, codec, rate, ch, tmp_path):
    k = card(c, "yellow"); ok(c.patch("/api/cards/" + k["id"], json={"audio": {**o, "keep": "false"}}))
    j = wait(c, c.post(f"/api/cards/{k['id']}/export")); assert j["state"] == "done" and not j["warnings"], j
    z = zipfile.ZipFile(io.BytesIO(c.get("/api/download/" + j["result"]["file"]).content)); n = next(x for x in z.namelist() if "/audio/" in x)
    f = tmp_path / Path(n).name; f.write_bytes(z.read(n)); i = info(f); s = i["streams"][0]
    assert (s["codec_name"], s["sample_rate"], s["channels"]) == (codec, rate, ch) and abs(float(i["format"]["duration"]) - 3) < .2
    if o.get("mode") != "vbr" and codec == "mp3": assert abs(int(s["bit_rate"]) - int(o["bitrate"]) * 1000) < 2000


def test_loudness(c):
    from app import audio
    out = {}
    for t in ("-14", "-18"):
        o = audio.options({"loudness": t, "keep": "false"}); from app import library
        f, _ = audio.render(library.track(tid(c, "yellow")), o, "x", 1)
        e = subprocess.run(["ffmpeg", "-hide_banner", "-i", str(f), "-af", "ebur128", "-f", "null", "-"], capture_output=True, text=True).stderr
        out[t] = float(e.split("Integrated loudness:")[1].split("I:")[1].split()[0])
    assert abs(out["-14"] + 14) < 1 and abs(out["-18"] + 18) < 1, out


def test_card_flow(c):
    k = card(c, "yellow", "café", "sum", "broken"); u = [i["uid"] for i in k["items"]]
    assert k["items"][1]["keep"] and not k["items"][0]["keep"]
    b = io.BytesIO(); im = Image.new("RGB", (300, 300), "white"); im.paste((220, 30, 30), (80, 80, 220, 220)); im.save(b, "PNG")
    ic = ok(c.post("/api/icons/upload", files={"file": ("ball.png", b.getvalue())}, data={"remove_bg": "true"}))
    p = Image.open(io.BytesIO(c.get(f"/api/icons/{ic['id']}.png").content)); assert p.size == (16, 16) and p.mode == "RGBA" and p.getpixel((8, 8))[0] > 200
    ok(c.patch(f"/api/cards/{k['id']}/items/{u[0]}", json={"icon": ic["id"], "title": "Moon"}))
    assert [i["uid"] for i in ok(c.put(f"/api/cards/{k['id']}/order", json={"uids": [u[1], u[0], u[2], u[3]]}))["items"]][:2] == [u[1], u[0]]
    j = wait(c, c.post(f"/api/cards/{k['id']}/export")); assert j["state"] == "done" and len(j["warnings"]) == 1 and "broken" in j["warnings"][0]
    z = zipfile.ZipFile(io.BytesIO(c.get("/api/download/" + j["result"]["file"]).content)); names = z.namelist()
    for x in ("audio/01 - Café Stars Part 2.mp3", "audio/02 - Moon.mp3", "icons/02 - Moon.png", "cover.jpg", "HOW TO.txt", "tracklist.csv", "card-label.png"): assert f"Bed time/{x}" in names, names
    assert "'=SUM(A1)" in z.read("Bed time/tracklist.csv").decode() and Image.open(io.BytesIO(z.read("Bed time/card-label.png"))).size == (638, 1011)
    assert len(ok(c.delete(f"/api/cards/{k['id']}/items/{u[3]}"))["items"]) == 3


def test_trim_and_loudness(c, tmp_path):
    from app import audio
    f = tmp_path / "gap.wav"; subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "sine=440:duration=2,adelay=2000,apad=pad_dur=2", str(f)], check=True)
    out = tmp_path / "o.mp3"; audio._encode(f, out, audio.options({"trim": "true", "loudness": "-16"}), {"title": "x"})
    assert 2 < float(info(out)["format"]["duration"]) < 2.6 and not list(tmp_path.glob("*.trim.wav"))


def test_limits_and_fit(c):
    from app import cards
    k = card(c, "yellow")
    def big(x): x["items"] = [{**x["items"][0], "uid": str(n), "track": {**x["items"][0]["track"], "duration": 3000}} for n in range(6)]
    cards.edit(k["id"], big); ok(c.patch("/api/cards/" + k["id"], json={"audio": {"bitrate": "320"}}))
    assert ok(c.get("/api/cards/" + k["id"]))["warnings"]; v = ok(c.post(f"/api/cards/{k['id']}/fit")); assert v["audio"]["bitrate"] == "192" and not v["warnings"]


def test_ai(c):
    u = fakes.start(); ok(c.put("/api/settings", json={"comfyui_url": u, "ollama_url": u}))
    assert ok(c.get("/api/test/comfyui"))["models"] and ok(c.get("/api/test/ollama"))["models"] == ["qwen3.5:latest"]
    k = card(c, "yellow", "dinosaur"); j = wait(c, c.post(f"/api/cards/{k['id']}/generate", json={})); assert j["state"] == "done", j
    assert all(i["icon"] for i in ok(c.get("/api/cards/" + k["id"]))["items"])
    g = fakes.LOG["prompts"][-1]; assert "red balloon" in g["6"]["inputs"]["text"] and g["11"]["class_type"] == "LoraLoader"
    assert fakes.LOG["free"] == 1 and [x["keep_alive"] for x in fakes.LOG["chat"]] == ["2m", 0]
    p = Image.open(io.BytesIO(c.get(f"/api/icons/{j['result']['icons'][0]['id']}.png").content)); assert p.getpixel((0, 0))[3] == 0 and p.getpixel((8, 12))[:2] > (200, 150)
    it = k["items"][0]["uid"]; j = wait(c, c.post("/api/generate", json={"cid": k["id"], "uid": it, "engine": "ollama", "count": 1})); assert j["state"] == "done", j
    ok(c.put("/api/settings", json={"comfyui_workflow": '{"1":{"inputs":{"t":"%prompt%","s":"%seed%"}}}'})); wait(c, c.post("/api/generate", json={"cid": k["id"], "uid": it, "subject": 'a "cat"'}))
    g = fakes.LOG["prompts"][-1]["1"]["inputs"]; assert '"cat"' in g["t"] and isinstance(g["s"], int)
    ok(c.put("/api/settings", json={"comfyui_workflow": "", "comfyui_url": "", "ollama_url": ""}))


def test_default_model(monkeypatch):
    from app import generate
    class R:
        def json(self): return {"models": [{"name": n, "size": z * 1e9} for n, z in (("deepseek-r1:14b", 9), ("gemma4:26b", 17), ("qwen3.5", 6.6), ("llama3.2", 2))]}
    monkeypatch.setattr(generate, "_req", lambda *a, **k: R()); assert generate.default_model() == "qwen3.5"


def test_yoto(c, monkeypatch):
    from app import yoto
    u = fakes.start(); monkeypatch.setattr(yoto, "AUTH", u); monkeypatch.setattr(yoto, "API", u)
    k = card(c, "yellow", "café"); ic = ok(c.post("/api/icons/pixels", json={"pixels": ["#ff0000"] * 256})); ok(c.post(f"/api/cards/{k['id']}/icon-all", json={"icon": ic["id"]}))
    assert c.post("/api/yoto/connect", json={"redirect": "http://h/callback"}).status_code == 400
    ok(c.put("/api/settings", json={"yoto_client_id": "cid"})); q = parse_qs(urlparse(ok(c.post("/api/yoto/connect", json={"redirect": "http://h/callback"}))["url"]).query)
    assert q["code_challenge_method"] == ["S256"] and "user:content:manage" in q["scope"][0]
    assert c.get("/callback?code=1&state=wrong").status_code == 400
    assert c.get(f"/callback?code=1&state={q['state'][0]}", follow_redirects=False).status_code == 303
    assert oct((T / "cfg/yoto.json").stat().st_mode)[-3:] == "600"
    j = wait(c, c.post(f"/api/cards/{k['id']}/yoto")); assert j["state"] == "done" and j["result"] == {"card": "abcde", "updated": False}, j
    b = fakes.LOG["content"][-1]; ch = b["content"]["chapters"]; assert len(ch) == 2 and ch[0]["display"]["icon16x16"] == "yoto:#icon1" == ch[1]["tracks"][0]["display"]["icon16x16"] and ch[0]["tracks"][0]["trackUrl"].startswith("yoto:#T") and b["metadata"]["cover"]
    n = len(fakes.LOG["puts"]); t = yoto._tokens(); t.update(expires=0, access_token="old"); yoto._file().write_text(json.dumps(t))
    j = wait(c, c.post(f"/api/cards/{k['id']}/yoto")); assert j["result"]["updated"] and fakes.LOG["content"][-1]["cardId"] == "abcde" and len(fakes.LOG["puts"]) == n and fakes.LOG["refresh"] == ["r1"]


def test_yotoicons_parse(c):
    from app import icons
    r = icons.parse_results('''<div onclick="populate_icon_modal('278', 'animals', 'dinosaur', 'mr&#39;s t-rex', 'paw', '3185');">''')
    assert r[0]["id"] == "278" and r[0]["tags"][1] == "mr's t-rex"
    assert icons.yi_id("https://www.yotoicons.com/static/uploads/278.png") == "278"
    for bad in ("http://evil.com/static/uploads/1.png", "https://yotoicons.com.evil.com/uploads/1.png", "file:///etc/passwd"): assert c.post("/api/yotoicons", json={"ref": bad}).status_code == 400


def test_keywords(c):
    from app.icons import keywords as k
    assert k("Yellow Moon")[0] == "moon" and k("Rain on the Roof")[0] == "rain" and k("Goodnight Bears (Live)")[0] == "bear" and k("") == []


def test_safety(c, monkeypatch):
    assert c.post("/api/cards", json={"name": "x"}, headers={"Origin": "http://evil"}).status_code == 403
    for p in ("/api/download/..%2fsettings.json", "/api/icons/..%2f..%2fx.png", "/static/..%2fmain.py"): assert c.get(p).status_code == 404
    from app import main
    monkeypatch.setattr(main, "PASSWORD", "hunter22"); assert c.get("/api/cards").status_code == 401 and c.get("/", follow_redirects=False).status_code == 303
    assert c.post("/api/login", json={"password": "no"}).status_code == 403; ok(c.post("/api/login", json={"password": "hunter22"})); ok(c.get("/api/cards")); c.cookies.clear()


def test_plex_source_without_mount(c):
    u = fakes.start(); fakes.FILES["part"] = (M / "Moon Band/Night Sky/01.flac").read_bytes()
    def m(n, f, t): return {"title": t, "grandparentTitle": "G", "parentTitle": "Al", "parentRatingKey": "9", "parentThumb": "/thumb", "index": n, "duration": 3000, "Media": [{"audioCodec": "flac", "bitrate": 900, "Part": [{"file": f, "key": "/part/1", "size": 5}]}]}
    fakes.FILES["plex"] = [m(1, "/data/media/music/Moon Band/Night Sky/01.flac", "Mapped"), m(2, "/gone/x.flac", "Remote")]
    ok(c.put("/api/settings", json={"plex_url": u, "plex_token": "tok"})); assert ok(c.get("/api/settings"))["plex_token"] == ""
    assert ok(c.get("/api/test/plex"))["sections"] == ["Music"]; j = wait(c, c.post("/api/scan")); assert j["result"]["tracks"] == 2, j
    from app import library
    assert library.local_file(library.track(tid(c, "mapped"))) == M / "Moon Band/Night Sky/01.flac"
    assert library.local_file(library.track(tid(c, "remote"))) is None and c.get(f"/api/preview/{tid(c, 'remote')}").status_code == 200
    assert c.get("/api/art/p9").status_code == 200
    assert ok(c.get("/api/cards"))[0]["count"]  # cards outlive a source change
    ok(c.put("/api/settings", json={"plex_token": "bad"})); assert c.get("/api/test/plex").json()["error"] == "Plex refused the token."
