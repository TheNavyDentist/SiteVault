#!/usr/bin/env bash
set -euo pipefail

quiet=0
[[ "${1:-}" == "--quiet" ]] && quiet=1

pkill -f "$HOME/.local/bin/siteone-offline-video-gui" 2>/dev/null || true
rm -f "$HOME/.local/bin/siteone-offline-video-gui"
rm -f "$HOME/.local/share/applications/siteone-offline-video-gui.desktop"
rm -f "$HOME/.local/share/applications/siteone-offline-video-gui-v2.desktop"
rm -f "$HOME/.local/share/applications"/siteone-offline-video-gui-v*.desktop 2>/dev/null || true
rm -rf "$HOME/.local/share/siteone-offline-video-gui"
rm -rf "$HOME/.config/siteone-offline-video-gui"
rm -rf "$HOME/.cache/siteone-offline-video-gui"

command -v update-desktop-database >/dev/null 2>&1 \
  && update-desktop-database "$HOME/.local/share/applications" >/dev/null 2>&1 \
  || true

if (( quiet == 0 )); then
  echo "Removed the old SiteOne Offline Mirror + Local YouTube program."
  echo "Your SiteOne AppImage and mirrored website folders were not deleted."
fi
