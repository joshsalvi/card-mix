#!/bin/bash
# Builds Cardmix on an Unraid server and adds it to Docker Compose Manager.
# Options: MUSIC=/mnt/user/music PORT=8386 COMFYUI_URL=http://ip:8188 OLLAMA_URL=http://ip:11434 bash install.sh
set -euo pipefail
SRC="$(cd "$(dirname "$0")/.." && pwd)"
BASE=/mnt/user/appdata/cardmix
PORT="${PORT:-8385}"
VER="$(cat "$SRC/VERSION")"
die() { echo "STOP: $*" >&2; exit 1; }
[ -d /boot/config ] && [ -d /mnt/user/appdata ] || die "this is meant to run on an Unraid server with the array started."
docker info >/dev/null 2>&1 || die "Docker is not running."
docker compose version >/dev/null 2>&1 || die "install Docker Compose Manager from Apps first."

USED="$(docker info -f '{{.DockerRootDir}}' | xargs df --output=pcent | tail -1 | tr -dc 0-9)"
[ "${USED:-0}" -lt 90 ] || die "docker.img is ${USED}% full. Free some space first (the image needs about 350 MB)."

if [ -z "${MUSIC:-}" ]; then
  for d in /mnt/user/data/media/music /mnt/user/media/music /mnt/user/data/music /mnt/user/music /mnt/user/Music; do
    [ -d "$d" ] && { MUSIC="$d"; break; }
  done
fi
[ -d "${MUSIC:-/none}" ] || die "no music folder found. Run again with MUSIC=/mnt/user/your/music in front."

if ss -ltnH "sport = :$PORT" | grep -q . && [ -z "$(docker ps -q -f name='^cardmix$')" ]; then
  die "port $PORT is taken. Run again with PORT=8386 in front."
fi

IP="$(ip -4 route get 1.1.1.1 2>/dev/null | sed -n 's/.* src \([0-9.]*\).*/\1/p')"
find_url() { # name pattern, container port, test path
  local id hp
  for id in $(docker ps --format '{{.ID}} {{.Names}} {{.Image}}' | grep -iE "$1" | cut -d' ' -f1); do
    hp="$(docker port "$id" "$2/tcp" 2>/dev/null | head -1 | sed 's/.*://')" || true
    for p in $hp $2; do
      curl -fsS -m 5 -o /dev/null "http://$IP:$p$3" 2>/dev/null && { echo "http://$IP:$p"; return; }
    done
  done
}
COMFYUI_URL="${COMFYUI_URL-$(find_url comfy 8188 /system_stats)}"
OLLAMA_URL="${OLLAMA_URL-$(find_url ollama 11434 /api/tags)}"
echo "Music:   $MUSIC (read-only)"
echo "ComfyUI: ${COMFYUI_URL:-not found, add it later in Settings}"
echo "Ollama:  ${OLLAMA_URL:-not found, add it later in Settings}"

mkdir -p "$BASE/config" "$BASE/app"
chown 99:100 "$BASE/config"
rsync -a --delete --exclude .git "$SRC/" "$BASE/app/"
docker build -t "cardmix:$VER" "$BASE/app"

PROJ=/boot/config/plugins/compose.manager/projects/cardmix
[ -d /boot/config/plugins/compose.manager ] || PROJ="$BASE/stack"
mkdir -p "$PROJ"
[ -f "$PROJ/docker-compose.yml" ] && cp "$PROJ/docker-compose.yml" "$BASE/docker-compose.previous.yml"
sed -e "s#image: .*#image: cardmix:$VER#" -e "s#\"8385:8385\"#\"$PORT:8385\"#" \
    -e "s#COMFYUI_URL: \"\".*#COMFYUI_URL: \"$COMFYUI_URL\"#" -e "s#OLLAMA_URL: \"\".*#OLLAMA_URL: \"$OLLAMA_URL\"#" \
    -e "s#/mnt/user/appdata/cardmix:/config#$BASE/config:/config#" -e "s#/mnt/user/data/media/music:/music#$MUSIC:/music#" \
    "$SRC/docker-compose.yml" > "$PROJ/docker-compose.yml"
echo cardmix > "$PROJ/name"
docker compose -p cardmix -f "$PROJ/docker-compose.yml" up -d

for _ in $(seq 30); do
  if curl -fsS -m 3 "http://127.0.0.1:$PORT/api/health" 2>/dev/null; then
    echo; echo "Ready: http://$IP:$PORT"
    exit 0
  fi
  sleep 2
done
docker logs --tail 30 cardmix
die "Cardmix did not answer. The log is above."
