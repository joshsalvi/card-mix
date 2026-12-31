"""AI icons. Ollama turns a song title into something to draw; ComfyUI draws it.
Without ComfyUI, Ollama can place the 256 pixels itself (rougher)."""
import json
import random
import re
import time

import httpx
from PIL import Image

from . import config, icons
from .jobs import UserError

STYLE = ("pixel art icon of {s}, single centered object, 16-bit game item sprite, large chunky pixels, bold simple "
         "shape, bright flat colors, thick silhouette, isolated on a solid pure black background")
NEGATIVE = ("text, letters, words, watermark, signature, frame, border, scenery, landscape, multiple objects, grid, "
            "gradient, blurry, photo, realistic, shadow, white background, tiny details")


def _req(method, url, name, **kw):
    try:
        r = httpx.request(method, url, timeout=kw.pop("timeout", 20), **kw)
    except httpx.HTTPError as e:
        raise UserError(f"{name} did not answer at {httpx.URL(url).host} ({type(e).__name__}).") from e
    if r.status_code >= 400:
        try:
            d = r.json()
            err = d.get("error")
            msg = err.get("message") if isinstance(err, dict) else err
            nodes = d.get("node_errors") or {}
            det = [e.get("details") for n in nodes.values() for e in n.get("errors", [])]
            msg = " ".join(filter(None, [str(msg or ""), *map(str, det)]))
        except (ValueError, AttributeError):
            msg = ""
        raise UserError(f"{name} answered with an error ({r.status_code}). {msg[:300]}".strip())
    return r


# ---------------------------------------------------------------- Ollama
def ollama_models():
    u = config.load()["ollama_url"]
    if not u:
        return []
    ms = _req("GET", u + "/api/tags", "Ollama", timeout=8).json().get("models", [])
    return sorted((m["name"] for m in ms if "embed" not in m["name"]), key=str.lower)


def default_model():
    """Biggest general model that fits a small card, skipping specialists and slow reasoners."""
    ms = _req("GET", config.load()["ollama_url"] + "/api/tags", "Ollama", timeout=8).json().get("models", [])
    skip = ("embed", "r1", "code", "med", "math", "guard", "vision", "-vl", "minicpm")
    ok = [m for m in ms if not any(w in m["name"].lower() for w in skip)] or ms
    small = [m for m in ok if m.get("size", 0) <= 10e9]
    pick = max(small, key=lambda m: m.get("size", 0)) if small else min(ok, key=lambda m: m.get("size", 0), default=None)
    return pick["name"] if pick else ""


def _chat(prompt, schema, unload, temperature=0.7):
    s = config.load()
    model = s["ollama_model"] or (default_model() if s["ollama_url"] else "")
    if not model:
        raise UserError("Add an Ollama address and pick a model in Settings.")
    body = {"model": model, "stream": False, "think": False, "format": schema,
            "messages": [{"role": "user", "content": prompt}],
            "options": {"temperature": temperature, "num_ctx": 4096}, "keep_alive": 0 if unload else "2m"}
    txt = _req("POST", s["ollama_url"] + "/api/chat", "Ollama", json=body, timeout=240).json()["message"]["content"]
    try:
        return json.loads(re.search(r"\{.*\}", txt, re.S).group(0))
    except (AttributeError, ValueError) as e:
        raise UserError("Ollama's answer could not be read. Try another model.") from e


def subject_for(track: dict, title: str, unload=False) -> str:
    """One drawable thing for a song. Falls back to the title itself."""
    schema = {"type": "object", "properties": {"object": {"type": "string"}}, "required": ["object"]}
    p = ("Pick ONE concrete object or animal to draw as a tiny 16x16 pixel icon for a children's audio player, so a "
         "child who cannot read recognises the song.\n"
         "Rules: 1 to 5 words, with a color if it helps. A thing with a clear outline. No text, no people's names, "
         "no abstract ideas, no scenes.\n"
         f"Song: {title}\nArtist: {track.get('artist', '')}\nAlbum: {track.get('album', '')}\n"
         'Examples: "Yellow Submarine" -> yellow submarine. "Here Comes the Sun" -> smiling sun. '
         'Answer as JSON: {"object": "..."}')
    try:
        s = str(_chat(p, schema, unload).get("object", ""))
    except UserError:
        s = ""
    s = re.sub(r"[^\w\s,'-]", "", s).strip()[:80]
    return s or title


def draw_with_ollama(subject: str) -> Image.Image:
    schema = {"type": "object", "properties": {
        "palette": {"type": "object", "additionalProperties": {"type": "string"}},
        "rows": {"type": "array", "items": {"type": "string"}, "minItems": 16, "maxItems": 16}},
        "required": ["palette", "rows"]}
    p = (f"Draw a 16x16 pixel art icon of: {subject}.\n"
         "Return JSON with 'palette' (single letters mapped to #RRGGBB, at most 8, bright colors, no black) and 'rows': "
         "exactly 16 strings of exactly 16 characters. Use '.' for transparent. Fill most of the canvas, center the "
         "object, make a bold recognisable silhouette, and use symmetry where it suits.")
    d = _chat(p, schema, False, 0.4)
    im = Image.new("RGBA", (16, 16))
    pal = {k[:1]: v for k, v in (d.get("palette") or {}).items() if re.fullmatch(r"#[0-9a-fA-F]{6}", str(v)) and k != "."}
    for y, row in enumerate((d.get("rows") or [])[:16]):
        for x, ch in enumerate(str(row)[:16]):
            if ch in pal:
                h = pal[ch]
                im.putpixel((x, y), (int(h[1:3], 16), int(h[3:5], 16), int(h[5:7], 16), 255))
    if sum(1 for a in im.getchannel("A").tobytes() if a) < 12:
        raise UserError("The model drew almost nothing. Try again, or set up ComfyUI for better icons.")
    return im


# ---------------------------------------------------------------- ComfyUI
def _choices(node, field):
    """Options of a node's drop-down. Older ComfyUI: [[a, b], {}]. Newer: ["COMBO", {"options": [a, b]}]."""
    u = config.load()["comfyui_url"]
    r = _req("GET", f"{u}/object_info/{node}", "ComfyUI", timeout=15).json().get(node)
    if not r:
        return []
    v = {**r["input"].get("required", {}), **r["input"].get("optional", {})}.get(field)
    if not v:
        return []
    if isinstance(v[0], list):
        return v[0]
    return (v[1] or {}).get("options", []) if len(v) > 1 else []


def _zimage_files():
    """Z-Image Turbo ships as three files; return them when all are present."""
    def pick(opts, *words):
        return next((o for o in opts if all(w in o.lower() for w in words)), None)
    unet = next((o for o in _choices("UNETLoader", "unet_name")
                 if "z_image" in o.lower() or "z-image" in o.lower()), None)
    if not unet:
        return None
    clip = pick(_choices("CLIPLoader", "clip_name"), "qwen_3_4b") or pick(_choices("CLIPLoader", "clip_name"), "qwen3", "4b")
    vaes = _choices("VAELoader", "vae_name")
    vae = next((v for v in vaes if v.lower().split("/")[-1] in ("ae.safetensors", "ae.sft", "flux_vae.safetensors")), None)
    return (unet, clip, vae) if clip and vae else None


def comfy_status():
    s = config.load()
    if not s["comfyui_url"]:
        return {"ok": False, "error": "Not set up"}
    st = _req("GET", s["comfyui_url"] + "/system_stats", "ComfyUI", timeout=8).json()
    ck = _choices("CheckpointLoaderSimple", "ckpt_name")
    z = _zimage_files()
    return {"ok": True, "version": st.get("system", {}).get("comfyui_version", ""),
            "device": (st.get("devices") or [{}])[0].get("name", ""),
            "models": ([z[0]] if z else []) + ck, "loras": _choices("LoraLoader", "lora_name")}


def plan(name: str) -> dict:
    """Sampler settings that suit a checkpoint, judged by its file name."""
    n = name.lower()
    xl = any(w in n for w in ("xl", "pony", "illustrious", "noob"))
    if "flux" in n:
        fast = "schnell" in n
        return dict(size=1024, steps=4 if fast else 20, cfg=1.0, sampler="euler", scheduler="simple",
                    guidance=0 if fast else 3.5)
    if "lightning" in n or "hyper" in n:
        m = re.search(r"(\d+)[\s_-]?step", n)
        return dict(size=1024 if xl else 512, steps=int(m.group(1)) if m else 8, cfg=1.0, sampler="euler",
                    scheduler="sgm_uniform", guidance=0)
    if "turbo" in n:
        return dict(size=512, steps=6, cfg=1.5, sampler="euler_ancestral", scheduler="normal", guidance=0)
    if "sd3" in n:
        return dict(size=1024, steps=28, cfg=4.5, sampler="dpmpp_2m", scheduler="sgm_uniform", guidance=0)
    return dict(size=1024 if xl else 512, steps=24, cfg=7.0, sampler="dpmpp_2m", scheduler="karras", guidance=0)


def workflow(prompt: str, seed: int) -> dict:
    s = config.load()
    if s["comfyui_workflow"]:
        raw = s["comfyui_workflow"]
        if "%prompt%" not in raw:
            raise UserError("The custom ComfyUI workflow needs %prompt% where the prompt goes.")
        raw = (raw.replace('"%seed%"', str(seed)).replace("%seed%", str(seed))
                  .replace("%negative%", json.dumps(NEGATIVE)[1:-1]).replace("%prompt%", json.dumps(prompt)[1:-1]))
        try:
            return json.loads(raw)
        except ValueError as e:
            raise UserError("The custom ComfyUI workflow is not valid JSON.") from e
    ck = _choices("CheckpointLoaderSimple", "ckpt_name")
    z = _zimage_files()
    want = s["comfyui_model"]
    steps = int(s["comfyui_steps"] or 0)
    save = {"class_type": "PreviewImage", "inputs": {"images": ["8", 0]}}

    def text(t):
        return {"class_type": "CLIPTextEncode", "inputs": {"text": t, "clip": ["4", 1]}}
    if z and want in ("auto", "", z[0]):
        return {
            "1": {"class_type": "UNETLoader", "inputs": {"unet_name": z[0], "weight_dtype": "default"}},
            "2": {"class_type": "CLIPLoader", "inputs": {"clip_name": z[1], "type": "lumina2", "device": "default"}},
            "3": {"class_type": "VAELoader", "inputs": {"vae_name": z[2]}},
            "4": {"class_type": "ModelSamplingAuraFlow", "inputs": {"model": ["1", 0], "shift": 3.0}},
            "5": {"class_type": "EmptySD3LatentImage", "inputs": {"width": 768, "height": 768, "batch_size": 1}},
            "6": {"class_type": "CLIPTextEncode", "inputs": {"text": prompt, "clip": ["2", 0]}},
            "7": {"class_type": "ConditioningZeroOut", "inputs": {"conditioning": ["6", 0]}},
            "10": {"class_type": "KSampler", "inputs": {
                "model": ["4", 0], "positive": ["6", 0], "negative": ["7", 0], "latent_image": ["5", 0], "seed": seed,
                "steps": steps or 8, "cfg": 1.0, "sampler_name": "res_multistep", "scheduler": "simple", "denoise": 1.0}},
            "8": {"class_type": "VAEDecode", "inputs": {"samples": ["10", 0], "vae": ["3", 0]}},
            "9": save}
    if not ck:
        raise UserError("ComfyUI has no image model this app can use on its own. Put a checkpoint such as SDXL in "
                        "models/checkpoints, or paste a workflow in Settings.")
    if want not in ("auto", "") and want not in ck:
        raise UserError(f"ComfyUI no longer has the model {want}. Pick another in Settings.")
    skip = ("inpaint", "refiner", "audio", "svd", "video", "ltx", "3d", "zero123", "ace_step", "wan")
    usable = [c for c in ck if not any(w in c.lower() for w in skip)]
    name = want if want not in ("auto", "") else next(
        (c for w in ("pixel", "xl", "flux", "") for c in usable if w in c.lower()), ck[0])
    p = plan(name)
    model, clip = ["4", 0], ["4", 1]
    g = {"4": {"class_type": "CheckpointLoaderSimple", "inputs": {"ckpt_name": name}},
         "5": {"class_type": "EmptyLatentImage", "inputs": {"width": p["size"], "height": p["size"], "batch_size": 1}},
         "6": text(prompt), "7": text(NEGATIVE)}
    lora = s["comfyui_lora"]
    if lora == "auto":
        # Only pair a pixel-art LoRA with the family it was trained for.
        fam = "xl" if "xl" in name.lower() else "flux" if "flux" in name.lower() else None
        lora = next((x for x in _choices("LoraLoader", "lora_name") if "pixel" in x.lower() and fam and fam in x.lower()), "")
    if lora and lora != "none":
        g["11"] = {"class_type": "LoraLoader", "inputs": {"model": model, "clip": clip, "lora_name": lora,
                                                         "strength_model": 0.9, "strength_clip": 0.9}}
        model, clip = ["11", 0], ["11", 1]
        g["6"]["inputs"]["clip"] = g["7"]["inputs"]["clip"] = clip
    pos = ["6", 0]
    if p["guidance"]:
        g["12"] = {"class_type": "FluxGuidance", "inputs": {"conditioning": pos, "guidance": p["guidance"]}}
        pos = ["12", 0]
    g["3"] = {"class_type": "KSampler", "inputs": {
        "model": model, "positive": pos, "negative": ["7", 0], "latent_image": ["5", 0], "seed": seed,
        "steps": steps or p["steps"], "cfg": p["cfg"], "sampler_name": p["sampler"], "scheduler": p["scheduler"],
        "denoise": 1.0}}
    g["8"] = {"class_type": "VAEDecode", "inputs": {"samples": ["3", 0], "vae": ["4", 2]}}
    g["9"] = save
    return g


def draw_with_comfy(subject: str, step=lambda: None, timeout=600) -> Image.Image:
    u = config.load()["comfyui_url"]
    if not u:
        raise UserError("Add the ComfyUI address in Settings.")
    g = workflow(STYLE.format(s=subject), random.randrange(2**32))
    pid = _req("POST", u + "/prompt", "ComfyUI", json={"prompt": g, "client_id": "cardmix"}).json()["prompt_id"]
    end = time.time() + timeout
    while time.time() < end:
        step()
        h = _req("GET", f"{u}/history/{pid}", "ComfyUI").json().get(pid)
        if h:
            for out in (h.get("outputs") or {}).values():
                for im in out.get("images") or []:
                    r = _req("GET", u + "/view", "ComfyUI", timeout=60,
                             params={k: im.get(k, "") for k in ("filename", "subfolder", "type")})
                    return icons.to_icon(r.content)
            st = h.get("status") or {}
            if st.get("completed") or st.get("status_str") == "error":
                why = next((m[1].get("exception_message", "") for m in st.get("messages", [])
                            if m[0] == "execution_error"), "")
                raise UserError(f"ComfyUI could not draw this. {why.strip()[:300]}".strip())
        time.sleep(0.7)
    raise UserError("ComfyUI took longer than 10 minutes, so this icon was skipped.")


def free_vram():
    s = config.load()
    if s["free_vram"] == "true" and s["comfyui_url"]:
        try:
            _req("POST", s["comfyui_url"] + "/free", "ComfyUI", json={"unload_models": True, "free_memory": True})
        except UserError:
            pass


def engine(wanted="auto") -> str:
    s = config.load()
    if wanted in ("comfyui", "ollama"):
        return wanted
    if s["comfyui_url"]:
        return "comfyui"
    if s["ollama_url"]:
        return "ollama"
    raise UserError("Icon drawing needs ComfyUI or Ollama. Add an address in Settings.")


def generate(job, tasks: list[dict], wanted="auto", on_icon=lambda task, icon: None):
    """tasks: {track, title, subject?}. All subjects first, then all drawings, so the two models never share VRAM."""
    eng = engine(wanted)
    have_llm = bool(config.load()["ollama_url"])
    n, made = len(tasks), []
    todo = [t for t in tasks if not t.get("subject")]
    for i, t in enumerate(todo):
        job.step(f"Choosing what to draw for {t['title']}", 0, n)
        t["subject"] = subject_for(t["track"], t["title"], unload=eng == "comfyui" and i == len(todo) - 1) \
            if have_llm else t["title"]
    failed = 0
    try:
        for i, t in enumerate(tasks):
            job.step(f"Drawing {t['subject']}", i, n)
            try:
                im = draw_with_comfy(t["subject"], job.step) if eng == "comfyui" else draw_with_ollama(t["subject"])
                ic = icons.store(im, "ai", t["subject"])
            except UserError as e:
                failed += 1
                job.warnings.append(f"{t['title']}: {e}")
                if failed >= 2 and not made:
                    raise
                continue
            made.append(ic)
            on_icon(t, ic)
    finally:
        if eng == "comfyui":
            free_vram()
    if not made:
        raise UserError(job.warnings[-1] if job.warnings else "No icon was drawn.")
    job.step("Done", n, n)
    return {"icons": made}
