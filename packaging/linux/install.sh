#!/usr/bin/env bash
# Installs the AMPI Linux bundle for the current user (no root needed):
#   tar xzf AMPI-linux-x86_64.tar.gz && ./AMPI/install.sh
# Copies the bundle to ~/.local/opt/ampi, links ~/.local/bin/ampi and registers autostart (systemd user service)
# plus menu and desktop shortcuts via "ampi install". Remove with: ampi uninstall && rm -rf ~/.local/opt/ampi
set -euo pipefail
SRC="$(cd "$(dirname "$0")" && pwd)"
DEST="${HOME}/.local/opt/ampi"
BIN="${HOME}/.local/bin"

if [ "$SRC" != "$DEST" ]; then
  systemctl --user stop ampi.service 2>/dev/null || true
  rm -rf "$DEST"
  mkdir -p "$(dirname "$DEST")"
  cp -a "$SRC" "$DEST"
fi
mkdir -p "$BIN"
ln -sf "$DEST/ampi" "$BIN/ampi"
"$DEST/ampi" install "$@"
echo
echo "AMPI is installed. Open it from the menu or the desktop icon, or run: ampi open"
