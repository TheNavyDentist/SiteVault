#!/usr/bin/env bash
set -euo pipefail

VERSION="2.0.83"
APP_DIR="${HOME}/.local/share/sitevault"
VENDOR_DIR="${APP_DIR}/vendor/single-file-cli"
TARGET="${VENDOR_DIR}/single-file"
NOTICE="${VENDOR_DIR}/NOTICE.txt"

current_version=""
if [[ -x "$TARGET" ]]; then
  current_version="$(timeout 15 "$TARGET" --version 2>/dev/null | head -n1 || true)"
fi
if [[ "$current_version" == *"$VERSION"* ]]; then
  echo "SingleFile CLI $VERSION is already installed."
  exit 0
fi

case "$(uname -m)" in
  x86_64|amd64) asset="single-file-x86_64-linux" ;;
  aarch64|arm64) asset="single-file-aarch64-linux" ;;
  *)
    echo "Unsupported CPU architecture for the pinned SingleFile executable: $(uname -m)" >&2
    echo "Install SingleFile CLI manually and set SITEVAULT_SINGLEFILE to its executable." >&2
    exit 1
    ;;
esac

url="https://github.com/gildas-lormeau/single-file-cli/releases/download/v${VERSION}/${asset}"
tmp="$(mktemp "${TMPDIR:-/tmp}/sitevault-single-file.XXXXXX")"
trap 'rm -f "$tmp"' EXIT

echo "Downloading official SingleFile CLI v${VERSION} for isolated historical snapshots …"
curl --fail --location --retry 3 --retry-delay 2 --connect-timeout 20 \
  --output "$tmp" "$url"
[[ -s "$tmp" ]] || { echo "The SingleFile download was empty." >&2; exit 1; }
chmod 0755 "$tmp"
downloaded_version="$(timeout 15 "$tmp" --version 2>/dev/null | head -n1 || true)"
if [[ "$downloaded_version" != *"$VERSION"* ]]; then
  echo "Downloaded executable did not identify itself as SingleFile $VERSION." >&2
  exit 1
fi

mkdir -p "$VENDOR_DIR"
install -m755 "$tmp" "$TARGET"
cat > "$NOTICE" <<EOF
SingleFile CLI v${VERSION}
Source: https://github.com/gildas-lormeau/single-file-cli
Release: https://github.com/gildas-lormeau/single-file-cli/releases/tag/v${VERSION}
License: GNU Affero General Public License v3.0 or later (AGPL-3.0-or-later)

SiteVault invokes this separate executable only for isolated historical-page snapshots.
EOF
echo "Installed SingleFile CLI $downloaded_version at $TARGET"
