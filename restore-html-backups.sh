#!/usr/bin/env bash
set -euo pipefail

root="${1:-}"
if [[ -z "$root" ]]; then
  printf 'Mirror directory: '
  IFS= read -r root
fi
root="${root/#\~/$HOME}"
if [[ ! -d "$root" ]]; then
  echo "Not a directory: $root" >&2
  exit 1
fi

count=0
while IFS= read -r -d '' backup; do
  original="${backup%.pre-sitevault.bak}"
  cp -p -- "$backup" "$original"
  printf 'Restored %s\n' "${original#$root/}"
  count=$((count + 1))
done < <(find "$root" -type f -name '*.pre-sitevault.bak' -print0)

if (( count == 0 )); then
  echo "No .pre-sitevault.bak files were found. Nothing was changed." >&2
  exit 2
fi

echo "Restored $count HTML file(s) from pre-SiteVault backups."
echo "Downloaded videos and external archives were not changed."
