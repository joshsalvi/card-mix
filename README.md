<img src="unraid/icon.png" alt="Cardmix logo" width="120">

# Cardmix

Make Yoto cards from the music on your server. Search, listen, build a tracklist, give every track a 16×16 pixel icon, then download a ZIP or send the playlist straight to your Yoto account.

Unofficial. Not made by or connected with Yoto.

## Install on Unraid

**Community Applications:** search for Cardmix once it's listed, set your music folder and install.

**From a copy of this repository on the server** (needs Docker Compose Manager):

```bash
bash unraid/install.sh
```

It finds your music folder, ComfyUI and Ollama, builds the image, adds a `cardmix` stack to Docker Compose Manager and waits until the page answers. To set something yourself:

```bash
MUSIC=/mnt/user/music PORT=8386 bash unraid/install.sh
```

Then open `http://SERVER-IP:8385`. The first scan reads every file's tags, so a large library on hard drives takes a while. Results appear as folders finish.

| Item | Value |
|---|---|
| Port | 8385 |
| Music | `/music` (read-only), optional `/music2` and `/music3` |
| Data | `/config`: cards, icons, settings, audio cache |
| Runs as | 99:100, read-only filesystem, four capabilities |

## Where the music comes from

By default, the mounted folder. Add a Plex address and token in Settings and Cardmix reads the list and album art from Plex instead, which is much faster. Files still come from the mounted folder. If a file isn't there, Cardmix fetches it from Plex.

## Icons

| Source | Notes |
|---|---|
| ComfyUI | Best AI option. Works with SDXL, SD 1.5 and Flux checkpoints and with Z-Image Turbo's three files. Uses a pixel-art LoRA when one matches. You can paste your own workflow |
| Ollama | Picks what to draw for a song. It can also place the pixels itself, which looks rough |
| yotoicons.com | Search in the app, paste a link, or fill every empty track with the best match. The link and author are kept |
| Upload | Any picture. Plain backgrounds are removed and the rest is reduced to 16×16 |
| Pixel editor | Draw from scratch or touch up any icon |

Ollama removed its image generation in version 0.32.6, so ComfyUI does the drawing. Cardmix unloads the Ollama model before drawing and frees ComfyUI's memory afterwards, so both fit on one 12 GB card.

## Audio

MP3, M4A (AAC), Opus, FLAC or WAV, with constant or variable bitrate, sample rate, mono or stereo, evened volume and silence trimming. Files that already fit are not re-encoded. MP3 is the only type Yoto's upload guide names, so it's the safe choice for the ZIP.

Yoto's limits: 100 tracks, 500 MB and 5 hours a card; 100 MB and 60 minutes a track. The Card page tracks them, and one button lowers the bitrate to fit.

## Send to Yoto

1. Create an app of the public client type at [dashboard.yoto.dev](https://dashboard.yoto.dev/).
2. Under Allowed Callback URLs, enter `http://127.0.0.1:8787/callback`. If you open Cardmix at an https address, add that address followed by `/callback` too. Yoto refuses plain-http LAN addresses.
3. Tick the scopes `user:content:manage` and `offline_access`. The optional fields can stay blank.
4. Paste the client ID and press Connect Yoto.

On a plain-http address, sign-in ends on a page that can't load. Copy that page's address into Cardmix to finish.

Linking the playlist to a physical card still happens in the Yoto app. The sign-in is kept in `/config/yoto.json`, readable only by the app's user.

## Outside your network

There is no login page unless `APP_PASSWORD` is set. Set it, or put something like Cloudflare Access in front, before giving Cardmix a public address.

## Development

```bash
pip install -r requirements.txt pytest && python -m pytest -q tests   # needs ffmpeg
```

MIT license.
