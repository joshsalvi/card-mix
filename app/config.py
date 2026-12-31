"""Settings: environment gives defaults, the Settings page overrides them (config/settings.json)."""
import json
import os
import threading
from pathlib import Path

CONFIG = Path(os.environ.get("CONFIG_DIR", "/config"))
ICONS = CONFIG / "icons"
COVERS = CONFIG / "covers"
CACHE = CONFIG / "cache"
VERSION = (Path(__file__).parent.parent / "VERSION").read_text().strip()

DEFAULTS = {
    "library_source": "auto",      # auto | folder | plex
    "plex_url": "",
    "plex_token": "",
    "plex_sections": "",           # comma-separated names; empty = every music library
    "scan_hours": "24",            # 0 = only when asked
    "comfyui_url": "",
    "comfyui_model": "auto",
    "comfyui_lora": "auto",        # auto = a LoRA with "pixel" in its name, or none
    "comfyui_steps": "0",          # 0 = pick from the model
    "comfyui_workflow": "",        # API-format JSON with %prompt% and %seed%
    "free_vram": "true",
    "ollama_url": "",
    "ollama_model": "",
    "yoto_client_id": "",
    "audio_format": "mp3",
    "audio_mode": "cbr",
    "audio_bitrate": "192",
    "audio_quality": "2",
    "audio_rate": "44100",
    "audio_channels": "stereo",
    "audio_loudness": "off",       # off | -14 | -16 | -18
    "audio_trim": "false",
    "audio_keep": "true",          # leave files alone that already fit
}
SECRETS = {"plex_token"}
AUDIO_KEYS = [k for k in DEFAULTS if k.startswith("audio_")]
_lock = threading.Lock()


def music_roots() -> list[Path]:
    raw = os.environ.get("MUSIC_DIRS", "/music,/music2,/music3")
    return [Path(p.strip()) for p in raw.split(",") if p.strip() and Path(p.strip()).is_dir()]


def _file() -> Path:
    return CONFIG / "settings.json"


def _saved() -> dict:
    try:
        return json.loads(_file().read_text())
    except (OSError, ValueError):
        return {}


def load() -> dict:
    out = {k: os.environ.get(k.upper()) or v for k, v in DEFAULTS.items()}
    out.update({k: v for k, v in _saved().items() if k in DEFAULTS})
    for k in ("plex_url", "comfyui_url", "ollama_url"):
        out[k] = out[k].strip().rstrip("/")
    return out


def write_private(path: Path, text: str) -> None:
    tmp = path.with_suffix(".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write(text)
    os.replace(tmp, path)


def save(changes: dict) -> dict:
    with _lock:
        cur = _saved()
        for k, v in changes.items():
            if k in DEFAULTS:
                cur[k] = str(v).strip()
        write_private(_file(), json.dumps(cur, indent=1))
    return load()


def public() -> dict:
    s = load()
    for k in SECRETS:
        s[k + "_set"] = bool(s[k])
        s[k] = ""
    return s


def init_dirs() -> None:
    for d in (CONFIG, ICONS, COVERS, CACHE):
        d.mkdir(parents=True, exist_ok=True)
