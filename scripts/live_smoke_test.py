#!/usr/bin/env python3
from __future__ import annotations

import json
import shutil
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import sitevault


def main() -> int:
    url = sys.argv[1] if len(sys.argv) > 1 else "https://www.python.org/about/"
    binary = sitevault.find_modern_siteone_binary(quiet=True)
    if not binary:
        print("Current SiteOne is not installed; run ./install.sh first.", file=sys.stderr)
        return 2
    logs: list[str] = []
    help_text = sitevault.probe_siteone_help([binary], logs.append)
    browser = next(
        (shutil.which(name) for name in ("google-chrome-stable", "chromium", "google-chrome") if shutil.which(name)),
        None,
    )
    with tempfile.TemporaryDirectory(prefix="sitevault-live-smoke-") as temporary:
        root = Path(temporary)
        cache = root / "cache"
        entry, quality, _job, _guard = sitevault._capture_isolated_page(
            binary, help_text, url, root / "capture", cache, False, browser,
            logs.append, None, 1, 1,
        )
        mode = "fast"
        if not quality.get("ok") and browser:
            entry, quality, _job, _guard = sitevault._capture_isolated_page(
                binary, help_text, url, root / "capture", cache, True, browser,
                logs.append, None, 1, 1,
            )
            mode = "browser"
        print(json.dumps({
            "url": url,
            "mode": mode,
            "entry_found": bool(entry and entry.is_file()),
            "quality": quality,
            "last_log_lines": logs[-8:],
        }, indent=2))
        return 0 if quality.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
