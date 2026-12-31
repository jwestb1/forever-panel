#!/bin/bash
# Removes Forever Panel. Your game server, characters and databases stay.
#   sudo ./uninstall.sh [--purge] [--yes]
#   --purge  also delete /var/lib/forever-panel (settings, graphs AND the database backups made by updates)
set -euo pipefail
PURGE=0 YES=0
for a in "$@"; do case "$a" in --purge) PURGE=1 ;; --yes|-y) YES=1 ;; *) sed -n '2,4p' "$0"; exit 2 ;; esac; done
[[ $EUID -eq 0 ]] || { echo "Run it with sudo:  sudo ./uninstall.sh"; exit 1; }
DATA=/var/lib/forever-panel
if (( ! YES )); then
    msg="Remove Forever Panel?"; (( PURGE )) && msg="Remove Forever Panel AND delete $DATA, including database backups?"
    read -r -p "$msg (y/n): " a; [[ "$a" =~ ^[Yy] ]] || exit 1
fi
# the update job runs inside the panel service: don't cut it off
if pgrep -f "/opt/forever-panel/update.sh" >/dev/null; then echo "An update is running. Wait until it is finished."; exit 1; fi
get() { python3 -I -c 'import json,sys
try: print(json.load(open(sys.argv[1])).get(sys.argv[2],""))
except Exception: print("")' "$DATA/panel.json" "$1"; }
SERVER_DIR=$(get server_dir); USER_NAME=$(get soap_user)
systemctl disable --now forever-panel.service 2>/dev/null || true
rm -f /etc/systemd/system/forever-panel.service /etc/polkit-1/rules.d/50-forever-panel.rules /usr/local/bin/forever-panel
rm -rf /opt/forever-panel
if [[ -n "$SERVER_DIR" ]]; then
    CONF="$SERVER_DIR/etc/worldserver.conf.d/zz-8-panel.conf"
    rm -f "$CONF" "$CONF.bak"
    [[ -f "$SERVER_DIR/etc/worldserver.conf.d/zz-9-local.conf" ]] && echo "Kept your rates and settings: $SERVER_DIR/etc/worldserver.conf.d/zz-9-local.conf"
fi
systemctl daemon-reload
if (( PURGE )); then rm -rf "$DATA"; else [[ -d "$DATA" ]] && echo "Kept $DATA (settings, graphs, database backups). Delete it with --purge or by hand."; fi
echo "Forever Panel is removed."
echo "Still there:"
echo "  - the game services (forever-world, forever-bnet), so your server keeps starting by itself"
[[ -n "$USER_NAME" ]] && echo "  - the panel's game account; remove it in the server console with:  account delete $USER_NAME"
echo "The world server stops accepting panel commands after its next restart."
