"""Stand-ins for Plex, ComfyUI, Ollama and Yoto, so tests need no network."""
import hashlib, io, json, threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse
from PIL import Image, ImageDraw

LOG = {"content": [], "puts": {}, "polls": {}, "refresh": [], "prompts": [], "free": 0, "icons": 0, "chat": []}
FILES = {}


def png():
    im = Image.new("RGB", (512, 512), (2, 2, 4)); d = ImageDraw.Draw(im)
    d.ellipse((90, 90, 420, 420), fill=(255, 200, 40)); d.rectangle((180, 200, 220, 250), fill=(30, 30, 60))
    b = io.BytesIO(); im.save(b, "PNG"); return b.getvalue()


class H(BaseHTTPRequestHandler):
    def log_message(self, *a): pass
    def out(self, d, code=200, mime="application/json"):
        b = d if isinstance(d, bytes) else json.dumps(d).encode()
        self.send_response(code); self.send_header("Content-Type", mime); self.send_header("Content-Length", str(len(b))); self.end_headers(); self.wfile.write(b)
    def body(self): return self.rfile.read(int(self.headers.get("Content-Length") or 0))
    def bearer(self): return self.headers.get("Authorization") == "Bearer good"

    def do_GET(self):
        u = urlparse(self.path); q = {k: v[0] for k, v in parse_qs(u.query).items()}; p = u.path
        if p.startswith(("/library", "/thumb", "/part")) and self.headers.get("X-Plex-Token") != "tok": return self.out({}, 401)
        if p == "/library/sections": return self.out({"MediaContainer": {"Directory": [{"key": "3", "title": "Music", "type": "artist"}, {"key": "1", "title": "Films", "type": "movie"}]}})
        if p == "/library/sections/3/all": return self.out({"MediaContainer": {"totalSize": len(FILES["plex"]), "Metadata": FILES["plex"][int(q["X-Plex-Container-Start"]):][:1000]}})
        if p == "/thumb": return self.out(png(), mime="image/png")
        if p == "/part/1": return self.out(FILES["part"], mime="audio/flac")
        if p == "/system_stats": return self.out({"system": {"comfyui_version": "x"}, "devices": [{"name": "fake"}]})
        if p == "/object_info/CheckpointLoaderSimple": return self.out({"CheckpointLoaderSimple": {"input": {"required": {"ckpt_name": [["sd_xl_base_1.0.safetensors"], {}]}}}})
        if p == "/object_info/LoraLoader": return self.out({"LoraLoader": {"input": {"required": {"lora_name": ["COMBO", {"options": ["pixel-art-xl.safetensors"]}]}}}})
        if p.startswith("/object_info/"): return self.out({})
        if p.startswith("/history/"): return self.out({"p1": {"outputs": {"9": {"images": [{"filename": "a.png", "subfolder": "", "type": "temp"}]}}, "status": {"completed": True}}})
        if p == "/view": return self.out(png(), mime="image/png")
        if p == "/api/tags": return self.out({"models": [{"name": "qwen3.5:latest"}]})
        if not self.bearer(): return self.out({}, 401)
        if p == "/media/transcode/audio/uploadUrl":
            have = q["sha256"] in LOG["puts"]
            return self.out({"upload": {"uploadId": q["sha256"], "uploadUrl": None if have else f"http://127.0.0.1:{self.server.server_port}/put/{q['sha256']}"}})
        if p.startswith("/media/upload/"):
            i = p.split("/")[3]; LOG["polls"][i] = LOG["polls"].get(i, 0) + 1
            if LOG["polls"][i] < 2: return self.out({"transcode": {}}, 202)
            return self.out({"transcode": {"transcodedSha256": "T" + i[:8], "transcodedInfo": {"duration": 3, "fileSize": 1000, "channels": "stereo", "format": "aac"}}})
        self.out({}, 404)

    def do_PUT(self):
        b = self.body(); i = self.path.split("/")[-1]; assert hashlib.sha256(b).hexdigest() == i; LOG["puts"][i] = len(b); self.out({})

    def do_POST(self):
        p = urlparse(self.path).path; b = self.body()
        if p == "/prompt": LOG["prompts"].append(json.loads(b)["prompt"]); return self.out({"prompt_id": "p1"})
        if p == "/free": LOG["free"] += 1; return self.out({})
        if p == "/api/chat":
            d = json.loads(b); LOG["chat"].append(d)
            c = {"palette": {"a": "#ff0000"}, "rows": ["." * 4 + "a" * 8 + "." * 4] * 16} if "rows" in json.dumps(d["format"]) else {"object": "red balloon"}
            return self.out({"message": {"content": json.dumps(c)}})
        if p == "/oauth/token":
            q = {k: v[0] for k, v in parse_qs(b.decode()).items()}
            if q["grant_type"] == "refresh_token":
                if q["refresh_token"] in LOG["refresh"]: return self.out({"error": "used"}, 403)
                LOG["refresh"].append(q["refresh_token"])
            return self.out({"access_token": "good", "refresh_token": f"r{len(LOG['refresh']) + 1}", "expires_in": 86400})
        if not self.bearer(): return self.out({}, 401)
        if p == "/media/displayIcons/user/me/upload":
            assert Image.open(io.BytesIO(b)).size == (16, 16); LOG["icons"] += 1; return self.out({"displayIcon": {"mediaId": f"icon{LOG['icons']}"}})
        if p == "/media/coverImage/user/me/upload": return self.out({"coverImage": {"mediaId": "c", "mediaUrl": "https://x/c.jpg"}})
        if p == "/content": LOG["content"].append(json.loads(b)); return self.out({"card": {"cardId": "abcde"}})
        self.out({}, 404)


def start():
    s = ThreadingHTTPServer(("127.0.0.1", 0), H); threading.Thread(target=s.serve_forever, daemon=True).start()
    return f"http://127.0.0.1:{s.server_port}"
