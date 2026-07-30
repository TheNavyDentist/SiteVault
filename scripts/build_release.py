#!/usr/bin/env python3
from __future__ import annotations

import re
import zipfile
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
SOURCE = (ROOT / "sitevault.py").read_text(encoding="utf-8")
match = re.search(r'^APP_VERSION\s*=\s*"([^"]+)"', SOURCE, re.MULTILINE)
if not match:
    raise SystemExit("Could not determine APP_VERSION")
version = match.group(1)
destination = ROOT / "dist" / f"sitevault-{version}.zip"
destination.parent.mkdir(exist_ok=True)

files = [
    "sitevault.py", "test_sitevault.py", "README.md", "AUTHORS.md",
    "CHANGELOG.md", "CONTRIBUTING.md", "SECURITY.md", "LICENSE",
    "pyproject.toml", "Makefile", "install.sh", "uninstall.sh",
    "remove-old-program.sh", "restore-html-backups.sh",
    "install-siteone-current.sh", "install-replayweb.sh",
    "install-browsertrix.sh", "install-singlefile.sh",
    "docs/ARCHITECTURE.md", "docs/ENGINEERING_JOURNEY.md",
    "docs/RELEASE_NOTES_5.3.2.md", "docs/RELEASE_NOTES_5.3.3.md",
    "scripts/build_release.py", "scripts/live_smoke_test.py",
]
prefix = f"sitevault-{version}"
with zipfile.ZipFile(destination, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=9) as archive:
    for relative in files:
        path = ROOT / relative
        if not path.is_file():
            raise SystemExit(f"Missing release file: {relative}")
        archive.write(path, f"{prefix}/{relative}")
print(destination)
