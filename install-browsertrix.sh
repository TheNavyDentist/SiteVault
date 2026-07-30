#!/usr/bin/env bash
set -euo pipefail
IMAGE="${SITEVAULT_BROWSERTRIX_IMAGE:-docker.io/webrecorder/browsertrix-crawler:1.12.4}"
runtime="${SITEVAULT_CONTAINER_RUNTIME:-}"
if [[ -z "$runtime" ]]; then
  if command -v podman >/dev/null 2>&1; then runtime=podman
  elif command -v docker >/dev/null 2>&1; then runtime=docker
  else
    echo "Podman or Docker is required for the optional Browsertrix fallback." >&2
    echo "On Arch, a rootless option is: sudo pacman -S --needed podman" >&2
    exit 1
  fi
fi
echo "Pulling optional Browsertrix image ${IMAGE} with ${runtime} …"
"$runtime" pull "$IMAGE"
echo "Browsertrix fallback is ready."
