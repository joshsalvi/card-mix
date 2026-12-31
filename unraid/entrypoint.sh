#!/bin/sh
set -e
umask 022
mkdir -p "$CONFIG_DIR"
if [ "$(id -u)" = 0 ]; then
  # Only this app's own folder is ever chowned, never the music.
  find "$CONFIG_DIR" \( ! -user "$PUID" -o ! -group "$PGID" \) -exec chown "$PUID:$PGID" {} +
  exec su-exec "$PUID:$PGID" uvicorn app.main:app --host 0.0.0.0 --port "$PORT" --no-access-log --proxy-headers --forwarded-allow-ips '*'
fi
exec uvicorn app.main:app --host 0.0.0.0 --port "$PORT" --no-access-log --proxy-headers --forwarded-allow-ips '*'
