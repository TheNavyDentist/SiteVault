#!/usr/bin/env bash
set -euo pipefail

APP_NAME="SiteVault"
SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
BIN_DIR="${HOME}/.local/bin"
APP_DIR="${HOME}/.local/share/sitevault"
DESKTOP_DIR="${HOME}/.local/share/applications"

missing=()
command -v python >/dev/null 2>&1 || missing+=(python)
python -c 'import tkinter' >/dev/null 2>&1 || missing+=(tk)
command -v yt-dlp >/dev/null 2>&1 || missing+=(yt-dlp)
command -v ffmpeg >/dev/null 2>&1 || missing+=(ffmpeg)
command -v ffprobe >/dev/null 2>&1 || missing+=(ffmpeg)
command -v curl >/dev/null 2>&1 || missing+=(curl)

if ((${#missing[@]})); then
  printf 'Missing Arch packages: %s\n' "$(printf '%s\n' "${missing[@]}" | awk '!seen[$0]++' | paste -sd' ' -)"
  echo "Install them first with:"
  echo "  sudo pacman -Syu --needed python tk yt-dlp ffmpeg curl"
  exit 1
fi

browser=""
for candidate in google-chrome-stable google-chrome chromium chromium-browser brave brave-browser vivaldi microsoft-edge-stable; do
  if command -v "$candidate" >/dev/null 2>&1; then browser="$(command -v "$candidate")"; break; fi
done
if [[ -z "$browser" ]]; then
  echo "Chrome or a Chromium-based browser is recommended for difficult external pages." >&2
  echo "On Arch: sudo pacman -S --needed chromium" >&2
fi

mkdir -p "$BIN_DIR" "$APP_DIR" "$DESKTOP_DIR"
"$SCRIPT_DIR/remove-old-program.sh" --quiet

install -m755 "$SCRIPT_DIR/sitevault.py" "$APP_DIR/sitevault.py"
install -m755 "$SCRIPT_DIR/restore-html-backups.sh" "$APP_DIR/restore-html-backups.sh"
install -m755 "$SCRIPT_DIR/install-siteone-current.sh" "$APP_DIR/install-siteone-current.sh"
install -m755 "$SCRIPT_DIR/install-replayweb.sh" "$APP_DIR/install-replayweb.sh"
install -m755 "$SCRIPT_DIR/install-browsertrix.sh" "$APP_DIR/install-browsertrix.sh"
install -m755 "$SCRIPT_DIR/install-singlefile.sh" "$APP_DIR/install-singlefile.sh"

# Required fast external engine.
"$APP_DIR/install-siteone-current.sh"
# Small replay assets enable Browsertrix/WACZ output whenever Podman/Docker is available.
"$APP_DIR/install-replayweb.sh"
# Historical pages are captured one at a time as script-free static HTML. This
# avoids nesting Wayback's replay runtime inside ReplayWeb.page.
"$APP_DIR/install-singlefile.sh"

ln -sfn "$APP_DIR/sitevault.py" "$BIN_DIR/sitevault"
ln -sfn "$APP_DIR/restore-html-backups.sh" "$BIN_DIR/sitevault-restore-html"
ln -sfn "$APP_DIR/install-siteone-current.sh" "$BIN_DIR/sitevault-install-siteone-current"
ln -sfn "$APP_DIR/install-browsertrix.sh" "$BIN_DIR/sitevault-install-browsertrix"
ln -sfn "$APP_DIR/install-singlefile.sh" "$BIN_DIR/sitevault-install-singlefile"
ln -sfn "$APP_DIR/vendor/siteone-current/siteone-crawler" "$BIN_DIR/siteone-crawler-current"

cat > "$DESKTOP_DIR/sitevault.desktop" <<EOF
[Desktop Entry]
Type=Application
Name=SiteVault
Comment=Create offline website mirrors with bounded external archives and local video
Exec=${BIN_DIR}/sitevault
Icon=folder-download
Terminal=false
Categories=Network;Utility;
StartupNotify=true
EOF

if command -v update-desktop-database >/dev/null 2>&1; then
  update-desktop-database "$DESKTOP_DIR" >/dev/null 2>&1 || true
fi

printf '\nInstalled %s %s\n' "$APP_NAME" "$("$BIN_DIR/sitevault" --version)"
echo "Current SiteOne: $("$BIN_DIR/siteone-crawler-current" --version 2>/dev/null | head -n1 || true)"
if [[ -n "$browser" ]]; then echo "Browser: $browser"; fi
if command -v podman >/dev/null 2>&1 || command -v docker >/dev/null 2>&1; then
  echo "Browsertrix runtime detected. Pull its image with: sitevault-install-browsertrix"
else
  echo "Browsertrix is optional. Install Podman later for the final high-fidelity fallback."
fi
echo "Launch SiteVault from the application menu or run: sitevault"
