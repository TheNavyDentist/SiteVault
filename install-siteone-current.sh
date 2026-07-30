#!/usr/bin/env bash
set -euo pipefail

APP_DIR="${HOME}/.local/share/sitevault"
VENDOR_DIR="${APP_DIR}/vendor/siteone-current"
TARGET="${VENDOR_DIR}/siteone-crawler"
NOTICE="${VENDOR_DIR}/NOTICE.txt"
API="https://api.github.com/repos/janreges/siteone-crawler/releases/latest"

if [[ -x "$TARGET" ]] && "$TARGET" --help 2>/dev/null | grep -q -- '--url-list' && "$TARGET" --help 2>/dev/null | grep -q -- '--browser-workers'; then
  echo "Current SiteOne Crawler is already installed: $($TARGET --version 2>/dev/null | head -n1 || true)"
  exit 0
fi

command -v python >/dev/null 2>&1 || { echo "Python is required." >&2; exit 1; }
tmpdir="$(mktemp -d "${TMPDIR:-/tmp}/sitevault-siteone.XXXXXX")"
trap 'rm -rf "$tmpdir"' EXIT

python - "$API" "$tmpdir" <<'PY'
import json, os, platform, re, shutil, stat, sys, tarfile, urllib.request, zipfile
from pathlib import Path
api, tmpdir = sys.argv[1], Path(sys.argv[2])
arch = platform.machine().lower()
arch_tokens = ["x86_64", "amd64", "x64"] if arch in {"x86_64", "amd64"} else ["aarch64", "arm64"] if arch in {"aarch64", "arm64"} else [arch]
req = urllib.request.Request(api, headers={"User-Agent": "SiteVault-installer/5.0"})
with urllib.request.urlopen(req, timeout=45) as r:
    release = json.load(r)
assets = release.get("assets", [])

def score(asset):
    name = asset.get("name", "").lower()
    if not any(tok in name for tok in arch_tokens): return -10000
    if "linux" not in name: return -10000
    if any(bad in name for bad in ("sha256", "checksum", ".sig", "appimage", "desktop", "gui", "source")): return -10000
    value = 0
    if "glibc" in name: value += 50
    if "musl" in name or "static" in name: value += 5
    if name.endswith((".tar.gz", ".tgz")): value += 20
    elif name.endswith(".zip"): value += 15
    elif "siteone-crawler" in name: value += 10
    return value
ranked = sorted(((score(a), a) for a in assets), key=lambda x: x[0], reverse=True)
if not ranked or ranked[0][0] < 0:
    raise SystemExit("Could not find a Linux SiteOne Crawler asset for architecture " + arch)
asset = ranked[0][1]
url = asset["browser_download_url"]
name = asset["name"]
print(f"Downloading SiteOne Crawler {release.get('tag_name','latest')} asset {name} …", flush=True)
download = tmpdir / name
req = urllib.request.Request(url, headers={"User-Agent": "SiteVault-installer/5.0"})
with urllib.request.urlopen(req, timeout=120) as r, download.open("wb") as out:
    shutil.copyfileobj(r, out)
extract = tmpdir / "extract"
extract.mkdir()
if tarfile.is_tarfile(download):
    with tarfile.open(download) as tf: tf.extractall(extract, filter="data")
elif zipfile.is_zipfile(download):
    with zipfile.ZipFile(download) as zf: zf.extractall(extract)
else:
    shutil.copy2(download, extract / "siteone-crawler")
candidates = [p for p in extract.rglob("*") if p.is_file() and p.name in {"siteone-crawler", "siteone-crawler-static"}]
if not candidates:
    candidates = [p for p in extract.rglob("*") if p.is_file() and "siteone-crawler" in p.name.lower() and not p.suffix.lower() in {".txt", ".md", ".json"}]
if not candidates:
    raise SystemExit("Downloaded archive did not contain the siteone-crawler executable")
binary = max(candidates, key=lambda p: p.stat().st_size)
binary.chmod(binary.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
(tmpdir / "selected-path.txt").write_text(str(binary), encoding="utf-8")
(tmpdir / "release-tag.txt").write_text(str(release.get("tag_name", "latest")), encoding="utf-8")
(tmpdir / "asset-name.txt").write_text(name, encoding="utf-8")
PY

selected="$(cat "$tmpdir/selected-path.txt")"
chmod 0755 "$selected"
help_text="$(timeout 30 "$selected" --help 2>&1 || true)"
grep -q -- '--url-list' <<<"$help_text" || { echo "Downloaded SiteOne build lacks --url-list." >&2; exit 1; }
grep -q -- '--browser-workers' <<<"$help_text" || { echo "Downloaded SiteOne build lacks the modern browser worker support." >&2; exit 1; }
mkdir -p "$VENDOR_DIR"
install -m755 "$selected" "$TARGET"
tag="$(cat "$tmpdir/release-tag.txt")"
asset="$(cat "$tmpdir/asset-name.txt")"
cat > "$NOTICE" <<EOF
SiteOne Crawler ${tag}
Source: https://github.com/janreges/siteone-crawler
Asset: ${asset}
License: see the upstream project license.

Downloaded unchanged from the official GitHub release by SiteVault's installer.
SiteVault invokes this native executable as a separate process.
EOF
printf 'Installed current SiteOne Crawler %s at %s\n' "$($TARGET --version 2>/dev/null | head -n1 || echo "$tag")" "$TARGET"
