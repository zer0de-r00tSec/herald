#!/bin/sh
# Läuft als PUID/PGID (Unraid-Standard 99:100 = nobody:users), damit appdata nicht root gehört.
set -e
mkdir -p "$CONFIG_DIR"
if [ "$(id -u)" = "0" ] && command -v setpriv >/dev/null 2>&1; then
  chown -R "$PUID:$PGID" "$CONFIG_DIR"
  exec setpriv --reuid="$PUID" --regid="$PGID" --clear-groups python -m app
fi
exec python -m app
