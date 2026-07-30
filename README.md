# SiteVault

SiteVault is a Linux desktop application for creating durable offline website
mirrors. It combines SiteOne Crawler for website capture, yt-dlp and FFmpeg for
authorized local YouTube playback, and guarded browser-based fallbacks for
external pages that cannot be saved faithfully with ordinary HTTP crawling.

The goal is practical: open the mirror later, follow its internal navigation,
play localized media, and inspect a one-page-deep archive of directly linked
external references without depending on the live web.

## Highlights

- Mirrors a primary website while keeping its internal links local.
- Finds individual YouTube embeds and links, downloads authorized media once,
  validates it, and replaces embeds with local HTML5 players.
- Archives direct external links as terminal one-page snapshots: their visible
  images, CSS, fonts, and content are local, but links inside those snapshots do
  not trigger a deeper crawl.
- Preserves both the archived destination and exact original online URL.
- Generates self-contained local product cards from the actual archived product
  image—never an AI-generated substitute.
- Resolves HTTP, meta-refresh, JavaScript, and cross-domain redirects before
  deciding whether a capture is valid.
- Uses isolated page jobs with limits for time, output size, files, and queued
  URLs so one malformed site cannot overwhelm an entire project.
- Rejects incomplete captures, CAPTCHA shells, redirect stubs, and image-heavy
  pages whose visible images were not stored locally.
- Repairs SiteOne filename differences involving query hashes, letter case,
  relative paths, and image response types such as `.jpg` versus `.png`.
- Builds external archives atomically, preserving the previous working archive
  if a rebuild is cancelled or fails validation.

## How it works

```text
Primary website
  └─ SiteOne mirror
      ├─ internal-link audit
      ├─ yt-dlp → verified local video → HTML5 player
      └─ direct external URL inventory
          ├─ guarded SiteOne fast capture
          ├─ isolated Chromium retry
          ├─ optional Browsertrix/WACZ replay
          └─ optional historical public-archive recovery
```

External snapshots are terminal by design. A normal click from the primary
mirror opens the local copy when one passed validation. The SiteVault link menu
still exposes the original online address.

## Requirements

SiteVault targets modern Linux desktops. The bundled installer is designed for
Arch Linux and compatible distributions.

```bash
sudo pacman -Syu --needed python tk yt-dlp ffmpeg curl
```

A Chromium-based browser is recommended for difficult pages. Podman or Docker
is optional and enables the Browsertrix fallback.

## Install from a release archive

```bash
unzip sitevault-5.3.3.zip
cd sitevault-5.3.3
chmod +x *.sh sitevault.py
./install.sh
```

Verify the installation:

```bash
sitevault --version
siteone-crawler-current --version
```

The installer writes the application under `~/.local/share/sitevault`, creates
the `~/.local/bin/sitevault` launcher, and does not delete existing mirrors.

## Run from source

```bash
python sitevault.py
```

## Build and test

```bash
make check
make package
```

`make check` compiles the Python source, checks every shell helper, and runs the
automated regression suite. `make package` produces a versioned release ZIP in
`dist/` using only the Python standard library.

To build a wheel and source distribution:

```bash
python -m pip install build
python -m build
```

## Disposable live smoke test

The live smoke test captures one public page into a temporary directory, checks
that it contains useful text and local visible assets, and deletes the capture
afterward. It never touches an existing mirror.

```bash
python scripts/live_smoke_test.py https://www.python.org/about/
```

Live sites can change or deploy anti-bot protection at any time. A rejected live
smoke test is diagnostic evidence, not permission to bypass a site's controls.

## Safe usage

Use SiteVault only for websites and media you own, are authorized to archive,
that have an appropriate license, or whose preservation is otherwise permitted
by applicable law. SiteVault does not bypass DRM, logins, paywalls, CAPTCHAs, or
access controls.

Static mirrors cannot reproduce server-side search, accounts, checkout flows,
forms, comments, changing prices, or private APIs. When a page cannot be
captured reliably, SiteVault retains its original online link instead of
claiming that a broken local file is complete.

## Documentation

- [Architecture](docs/ARCHITECTURE.md)
- [Engineering journey](docs/ENGINEERING_JOURNEY.md)
- [Contributing](CONTRIBUTING.md)
- [Security policy](SECURITY.md)
- [Changelog](CHANGELOG.md)

## Credits

SiteVault was conceived, directed, and extensively field-tested by
**TheNavyDentist**. The current implementation, safety architecture, automated
tests, release tooling, and documentation were substantially authored and
refactored by **OpenAI Codex**, working interactively with the project owner.
Earlier exploratory prototypes were developed with ChatGPT.

This is an openly disclosed AI-assisted software project. See
[AUTHORS.md](AUTHORS.md) and the engineering essay for details.

## Upstream projects

- [SiteOne Crawler](https://github.com/janreges/siteone-crawler)
- [yt-dlp](https://github.com/yt-dlp/yt-dlp)
- [FFmpeg](https://ffmpeg.org/)
- [Browsertrix Crawler](https://github.com/webrecorder/browsertrix-crawler)
- [ReplayWeb.page](https://github.com/webrecorder/replayweb.page)

SiteVault does not bundle or relicense those projects; installer helpers obtain
their separately distributed releases under their respective licenses.

## License

SiteVault's own source is available under the [MIT License](LICENSE).
