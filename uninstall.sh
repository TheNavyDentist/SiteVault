#!/usr/bin/env bash
set -euo pipefail
rm -f "$HOME/.local/bin/sitevault"
rm -f "$HOME/.local/bin/sitevault-restore-html"
rm -f "$HOME/.local/bin/sitevault-install-siteone-current"
rm -f "$HOME/.local/bin/sitevault-install-browsertrix"
rm -f "$HOME/.local/bin/siteone-crawler-current"
rm -f "$HOME/.local/bin/sitevault-install-singlefile"
rm -f "$HOME/.local/share/applications/sitevault.desktop"
rm -rf "$HOME/.local/share/sitevault"
command -v update-desktop-database >/dev/null 2>&1 && update-desktop-database "$HOME/.local/share/applications" >/dev/null 2>&1 || true
echo "SiteVault removed. Your mirrored websites and external-archive backups were not deleted."
