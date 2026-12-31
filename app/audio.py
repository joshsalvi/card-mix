"""ffmpeg: previews and transcoding."""
import hashlib
import json
import os
import re
import subprocess
import tempfile
import threading
import time
from pathlib import Path

from . import config, library
from .jobs import UserError

FORMATS = {
    # codec, extension, mime, bitrates (kbps), VBR quality flags
    "mp3": ("libmp3lame", "mp3", "audio/mpeg", [64, 96, 128, 160, 192, 224, 256, 320]),
    "m4a": ("aac", "m4a", "audio/mp4", [64, 96, 128, 160, 192, 256, 320]),
    "opus": ("libopus", "opus", "audio/ogg", [48, 64, 96, 128, 160, 192, 256]),
    "flac": ("flac", "flac", "audio/flac", []),
    "wav": ("pcm_s16le", "wav", "audio/wav", []),
}
VBR_KBPS = {"0": 245, "2": 190, "4": 165, "5": 130, "7": 100}  # LAME averages
MAX_TRACK_MB, MAX_TRACK_MIN, MAX_CARD_MB, MAX_CARD_MIN, MAX_TRACKS = 100, 60, 500, 300, 100
_gate = threading.Semaphore(2)
_locks: dict[str, threading.Lock] = {}
_locks_guard = threading.Lock()


def options(over: dict | None = None) -> dict:
    s = config.load()
    o = {k[6:]: s[k] for k in config.AUDIO_KEYS}
    o.update({k: str(v) for k, v in (over or {}).items() if k in o})
    return check(o)


def check(o: dict) -> dict:
    if o["format"] not in FORMATS:
        raise UserError("Unknown audio format.")
    if o["mode"] not in ("cbr", "vbr") or o["quality"] not in VBR_KBPS:
        raise UserError("Unknown bitrate mode.")
    if FORMATS[o["format"]][3] and int(o["bitrate"]) not in FORMATS[o["format"]][3]:
        o["bitrate"] = str(min(FORMATS[o["format"]][3], key=lambda b: abs(b - int(o["bitrate"]))))
    if o["rate"] not in ("source", "22050", "32000", "44100", "48000"):
        raise UserError("Unknown sample rate.")
    if o["channels"] not in ("stereo", "mono", "source"):
        raise UserError("Unknown channel setting.")
    if o["loudness"] not in ("off", "-14", "-16", "-18"):
        raise UserError("Unknown loudness target.")
    o["trim"] = "true" if o["trim"] == "true" else "false"
    o["keep"] = "true" if o["keep"] == "true" else "false"
    return o


def run(args: list[str], timeout=1800) -> subprocess.CompletedProcess:
    try:
        with _gate:
            p = subprocess.run(args, capture_output=True, text=True, errors="replace", timeout=timeout,
                               stdin=subprocess.DEVNULL)
    except subprocess.TimeoutExpired as e:
        raise UserError("ffmpeg took too long on this file, so it was skipped.") from e
    if p.returncode:
        tail = [x for x in p.stderr.strip().splitlines() if x.strip()][-1:] or ["no message"]
        raise UserError(f"ffmpeg could not read this file: {tail[0][:200]}")
    return p


def probe(path: Path) -> dict:
    p = run(["ffprobe", "-v", "error", "-select_streams", "a:0", "-show_entries",
             "stream=codec_name,bit_rate,channels,sample_rate:format=duration,bit_rate,size", "-of", "json", str(path)], 60)
    d = json.loads(p.stdout or "{}")
    if not d.get("streams"):
        raise UserError("This file has no audio in it.")
    s, f = d["streams"][0], d.get("format", {})
    return {"codec": s.get("codec_name", ""), "channels": int(s.get("channels") or 2),
            "rate": int(s.get("sample_rate") or 0), "duration": float(f.get("duration") or 0),
            "bitrate": int(s.get("bit_rate") or f.get("bit_rate") or 0), "size": int(f.get("size") or 0)}


class Source:
    """Context manager: a readable local path, fetched from Plex when the folder isn't mounted."""

    def __init__(self, track):
        self.track, self.tmp = track, None

    def __enter__(self) -> Path:
        p = library.local_file(self.track)
        if p:
            return p
        if self.track["source"] != "plex" or not self.track.get("part"):
            raise UserError(f"File not found: {self.track['path']}")
        fd, name = tempfile.mkstemp(dir=config.CACHE, suffix=Path(self.track["path"]).suffix)
        self.tmp = Path(name)
        try:
            with os.fdopen(fd, "wb") as f, library.plex_get(self.track["part"], stream=True) as r:
                if r.status_code >= 400:
                    raise UserError(f"Plex would not send the file ({r.status_code}).")
                for chunk in r.iter_bytes(1 << 20):
                    f.write(chunk)
        except BaseException:
            self.tmp.unlink(missing_ok=True)
            raise
        return self.tmp

    def __exit__(self, *_):
        if self.tmp:
            self.tmp.unlink(missing_ok=True)


def keeps(o: dict, codec: str, kbps: float, duration: float, size: int) -> bool:
    """True when the original already fits, so no second lossy pass is needed."""
    if o["keep"] != "true" or o["loudness"] != "off" or o["trim"] == "true" or o["channels"] == "mono":
        return False
    same = {"mp3": "mp3", "m4a": "aac", "opus": "opus", "flac": "flac"}.get(o["format"]) == codec
    limit = int(o["bitrate"]) if o["mode"] == "cbr" or o["format"] != "mp3" else VBR_KBPS[o["quality"]]
    fits = not FORMATS[o["format"]][3] or kbps <= limit * 1.05
    return same and fits and size <= MAX_TRACK_MB * 1e6


def estimate(t: dict, o: dict) -> int:
    """Bytes this track will take after transcoding."""
    if keeps(o, t["codec"], (t["bitrate"] or 0) / 1000, t["duration"], t["size"]):
        return t["size"]
    if o["format"] == "flac":
        return int(t["duration"] * 850_000 / 8) if t["codec"] not in ("flac", "alac") else t["size"]
    if o["format"] == "wav":
        rate = 44100 if o["rate"] == "source" else int(o["rate"])
        return int(t["duration"] * rate * 2 * (1 if o["channels"] == "mono" else 2))
    kbps = VBR_KBPS[o["quality"]] if o["mode"] == "vbr" and o["format"] == "mp3" else int(o["bitrate"])
    return int(t["duration"] * kbps * 125)


def _loud_filter(src: Path, target: str) -> str:
    base = f"loudnorm=I={target}:TP=-1.5:LRA=11"
    p = run(["ffmpeg", "-hide_banner", "-nostats", "-i", str(src), "-map", "0:a:0",
             "-af", base + ":print_format=json", "-f", "null", "-"])
    m = re.search(r"\{[^{}]*\"input_i\"[^{}]*\}", p.stderr)
    if m:
        d = json.loads(m.group(0))
        if all(re.fullmatch(r"-?\d+(\.\d+)?", d.get(k, "")) for k in
               ("input_i", "input_tp", "input_lra", "input_thresh", "target_offset")):
            return (f"{base}:measured_I={d['input_i']}:measured_TP={d['input_tp']}:measured_LRA={d['input_lra']}"
                    f":measured_thresh={d['input_thresh']}:offset={d['target_offset']}:linear=true")
    return base  # silence and the like


def _encode(src: Path, dst: Path, o: dict, tags: dict):
    if o["trim"] != "true":
        return _encode_one(src, dst, o, tags)
    # Trimmed first, on its own: areverse followed by a measured loudnorm hangs ffmpeg.
    cut = "silenceremove=start_periods=1:start_threshold=-55dB:start_silence=0.15"
    tmp = dst.with_name(dst.name + ".trim.wav")
    try:
        run(["ffmpeg", "-v", "error", "-y", "-i", str(src), "-map", "0:a:0", "-vn", "-map_metadata", "-1",
             "-af", f"{cut},areverse,{cut},areverse", "-c:a", "pcm_s24le", str(tmp)])
        _encode_one(tmp, dst, o, tags)
    finally:
        tmp.unlink(missing_ok=True)


def _encode_one(src: Path, dst: Path, o: dict, tags: dict):
    codec, ext, _, rates = FORMATS[o["format"]]
    af = [_loud_filter(src, o["loudness"])] if o["loudness"] != "off" else []
    rate = o["rate"]
    if o["format"] == "opus":
        rate = "48000"
    elif rate == "source" and o["loudness"] != "off":
        rate = "44100"  # loudnorm works at 192 kHz inside
    args = ["ffmpeg", "-v", "error", "-y", "-i", str(src), "-map", "0:a:0", "-vn", "-sn", "-dn",
            "-map_metadata", "-1", "-map_chapters", "-1"]
    if af:
        args += ["-af", ",".join(af)]
    if rate != "source":
        args += ["-ar", rate]
    if o["channels"] != "source":
        args += ["-ac", "1" if o["channels"] == "mono" else "2"]
    args += ["-c:a", codec]
    if o["format"] == "mp3" and o["mode"] == "vbr":
        args += ["-q:a", o["quality"]]
    elif rates:
        args += ["-b:a", o["bitrate"] + "k"]
    if o["format"] == "flac":
        args += ["-sample_fmt", "s16"]
    for k, v in tags.items():
        if v:
            args += ["-metadata", f"{k}={v}"]
    if ext == "mp3":
        args += ["-id3v2_version", "3"]
    if ext == "m4a":
        args += ["-movflags", "+faststart"]
    run([*args, str(dst)])


def _cached(key: str, ext: str, make) -> Path:
    out = config.CACHE / f"{hashlib.sha256(key.encode()).hexdigest()[:32]}.{ext}"
    with _locks_guard:
        lock = _locks.setdefault(out.name, threading.Lock())
    with lock:
        if not out.exists():
            prune()
            tmp = out.with_name("part-" + out.name)
            try:
                make(tmp)
                os.replace(tmp, out)
            finally:
                tmp.unlink(missing_ok=True)
        os.utime(out)
    return out


def _stamp(p: Path) -> str:
    st = p.stat()
    return f"{st.st_size}:{st.st_mtime_ns}"


def preview(t: dict) -> Path:
    def make(dst):
        with Source(t) as src:
            run(["ffmpeg", "-v", "error", "-y", "-i", str(src), "-map", "0:a:0", "-vn", "-map_metadata", "-1",
                 "-c:a", "libmp3lame", "-b:a", "128k", "-ar", "44100", "-ac", "2", str(dst)])
    p = library.local_file(t)
    return _cached(f"pv|{t['path']}|{_stamp(p) if p else t['size']}", "mp3", make)


def render(t: dict, o: dict, title: str, number: int) -> tuple[Path, bool]:
    """(finished file, was it kept as is). Finished files are cached for the next export."""
    p = library.local_file(t)
    ext = FORMATS[o["format"]][1]
    tags = {"title": title, "artist": t["artist"], "album": t["album"], "track": str(number)}
    kept = []

    def make(dst):
        with Source(t) as src:
            i = probe(src)
            if keeps(o, i["codec"], i["bitrate"] / 1000, i["duration"], i["size"]):
                kept.append(1)
                run(["ffmpeg", "-v", "error", "-y", "-i", str(src), "-map", "0:a:0", "-c:a", "copy",
                     "-map_metadata", "-1", "-map_chapters", "-1",
                     *sum((["-metadata", f"{k}={v}"] for k, v in tags.items() if v), []), str(dst)])
            else:
                _encode(src, dst, o, tags)
    key = json.dumps(["out", t["path"], _stamp(p) if p else t["size"], o, tags], sort_keys=True)
    return _cached(key, ext, make), bool(kept)


def prune(keep_new=3600):
    """Oldest files go first once the cache passes its cap. Anything used in the last hour stays."""
    cap = float(os.environ.get("CACHE_MAX_GB") or 3) * 1e9
    files = []
    for f in config.CACHE.iterdir():
        try:
            files.append((f.stat().st_mtime, f.stat().st_size, f))
        except OSError:
            continue
    total = sum(x[1] for x in files)
    now = time.time()
    for m, size, f in sorted(files, key=lambda x: x[0]):
        old_temp = f.name.startswith(("part-", "tmp")) and now - m > 7200
        if old_temp or (total > cap and now - m > keep_new):
            f.unlink(missing_ok=True)
            total -= size
