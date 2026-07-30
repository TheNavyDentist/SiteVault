#!/usr/bin/env bash
set -euo pipefail
VERSION="2.4.6"
TARGET_DIR="${HOME}/.local/share/sitevault/vendor/replaywebpage"
mkdir -p "$TARGET_DIR"
base="https://cdn.jsdelivr.net/npm/replaywebpage@${VERSION}"
for file in ui.js sw.js; do
  target="$TARGET_DIR/$file"
  if [[ -s "$target" ]]; then continue; fi
  echo "Downloading ReplayWeb.page ${VERSION} ${file} …"
  curl --fail --location --retry 3 --connect-timeout 20 --output "$target.tmp" "$base/$file"
  [[ -s "$target.tmp" ]] || { echo "ReplayWeb.page download was empty." >&2; exit 1; }
  mv "$target.tmp" "$target"
done
cat > "$TARGET_DIR/NOTICE.txt" <<EOF
ReplayWeb.page ${VERSION}
Source: https://github.com/webrecorder/replayweb.page
License: AGPL-3.0-or-later
Files downloaded from the official npm package through jsDelivr.
EOF
echo "Installed ReplayWeb.page ${VERSION} assets."
