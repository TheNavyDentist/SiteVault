#!/usr/bin/env python3
"""
SiteVault offline mirror, fast SiteOne external archives, and local YouTube GUI

Uses SiteOne Crawler for the primary website and isolated, bounded one-page
external archives, with optional Browsertrix/WACZ replay for difficult pages,
and yt-dlp for verified local YouTube playback.

Run with no arguments to open the GUI.
Use only for websites and videos you are authorized to archive.
"""

from __future__ import annotations

import argparse
import base64
import struct
import zipfile
import concurrent.futures
import datetime as dt
import gzip
import html
import hashlib
import ipaddress
import json
import mimetypes
import os
import queue
import re
import signal
import shlex
import shutil
import tempfile
import traceback
import socket
import subprocess
import sys
import threading
import time
import webbrowser
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Callable, Iterable, Sequence
from urllib.parse import parse_qs, parse_qsl, quote, unquote, urlencode, urljoin, urlsplit, urlunsplit

APP_NAME = "SiteVault — Offline Mirror"
APP_VERSION = "5.3.3"
HTML_EXTENSIONS = {".html", ".htm", ".xhtml", ".shtml"}
SCAN_EXTENSIONS = HTML_EXTENSIONS | {".js", ".json", ".txt", ".xml"}
VIDEO_EXTENSIONS = (".mp4", ".webm", ".m4v", ".mov", ".mkv")
DEFAULT_MEDIA_DIR = "offline_media/youtube"
DEFAULT_PORT = 8321


def read_html_document(path: Path) -> tuple[str, str, bytes]:
    """Read HTML without corrupting SiteOne exports.

    Most exports are UTF-8, but some archived third-party pages contain legacy
    bytes.  Prefer UTF-8 when it is valid; otherwise use latin-1 as a lossless
    one-byte mapping.  The matching writer preserves the chosen representation.
    """
    data = path.read_bytes()
    if data.startswith(b"\xef\xbb\xbf"):
        return data.decode("utf-8-sig"), "utf-8-sig", data
    try:
        return data.decode("utf-8"), "utf-8", data
    except UnicodeDecodeError:
        return data.decode("latin-1"), "latin-1", data


def encode_html_document(text: str, encoding: str) -> bytes:
    """Encode patched HTML while preserving legacy pages safely.

    For a legacy latin-1 page, newly injected Unicode metadata (for example an
    en dash in a YouTube title or external URL) is converted to an HTML numeric
    character reference instead of aborting the entire repair run.
    """
    if encoding == "utf-8-sig":
        return text.encode("utf-8-sig")
    if encoding == "utf-8":
        return text.encode("utf-8")
    return text.encode("latin-1", errors="xmlcharrefreplace")


def write_html_document(path: Path, text: str, encoding: str) -> None:
    path.write_bytes(encode_html_document(text, encoding))

SITEONE_ARGUMENT_HELP = r"""
SITEONE ARGUMENTS

How the extra-arguments field works
-----------------------------------
Enter additional SiteOne command-line options exactly as you would in a terminal. SiteVault parses the field using shell-style quoting, so values containing spaces can be quoted.

Example:
  --workers=4 --max-reqs-per-sec=6 --timeout=20

SiteVault-managed arguments
---------------------------
SiteVault generates these automatically when the selected SiteOne build supports them. Normally, do not repeat or override them in the extra-arguments field.

  --url=<website>
      The starting website URL from Mirror setup.

  --offline-export-dir=<folder>
      The destination mirror folder.

  --offline-export-remove-unwanted-code=0
      Preserves page code so SiteVault can localize players and links itself.

  --allowed-domain-for-external-files=*
      Allows CSS, images, fonts, scripts, and other page assets hosted on CDNs or foreign domains.

  --force-relative-urls
      Normalizes same-site URL variants so the export does not create unnecessary duplicate files.

  --ignore-store-file-error
      Continues when an individual file cannot be written.

  --no-cache  or  --http-cache-dir=off
      Prevents stale cached responses during a fresh mirror operation.

  --browser
      Enabled by “Render JavaScript pages in Chromium,” when supported.

  --offline-export-preserve-url-structure
      Enabled by “Preserve directory-style URLs,” when supported.

  --ignore-robots-txt
      Enabled only when the corresponding option is selected. Use this only when you are authorized to crawl the site.

One-linked-page external archiving
----------------------------------
SiteVault 5.2 uses a current native SiteOne Crawler for foreign pages. Each destination is captured in an isolated, bounded job so a malformed or hostile page cannot expand another host's queue. A fresh per-run cache and post-capture hard-link deduplication reduce repeated downloads and disk use.

“Maximum external links (0 = all)” controls how many direct external destinations are selected; it is not a crawl-depth setting. The fast pass uses ordinary HTTP crawling. Only pages that fail quality checks receive a Chromium-rendered SiteOne retry. Browsertrix/WACZ is an optional final fallback when Docker or Podman and the replay assets are available.

SiteVault validates visible text, primary images, styles, challenge pages, and local entry files before changing the original link. Verified pages are terminalized so ordinary left-click navigation cannot proceed to a second external page. Product cards are generated from local Open Graph/JSON-LD metadata and locally downloaded product images.

The current external SiteOne binary is installed separately from an older SiteOne AppImage and managed by SiteVault. Generated commands, host-group progress, browser retries, and any remaining failures appear in the Activity log.

Useful optional arguments
-------------------------
  --workers=4
      Maximum concurrent crawler workers. Higher values can be faster but place more load on the website.

  --max-reqs-per-sec=6
      Caps total requests per second. Use a conservative value for public websites.

  --timeout=20
      Per-request timeout in seconds. Increase for slow or distant servers.

  --max-depth=4
      Limits internal page depth. Zero or omission means no depth limit. This can intentionally make the mirror incomplete.

  --max-visited-urls=20000
      Raises or lowers the maximum number of visited URLs.

  --include-regex='/products|guides/'
      Includes only page URLs matching the PCRE-compatible expression. Easy to misuse; test carefully.

  --ignore-regex='/account|checkout|cart/'
      Excludes matching URLs. Helpful for login, cart, calendar, or infinite-filter pages.

  --browser-wait=networkidle
      Browser-rendering readiness mode on SiteOne builds that support it.

  --browser-wait-extra=1500
      Waits additional milliseconds after the browser readiness condition.

  --user-agent='Mozilla/5.0 ...'
      Uses a custom User-Agent. Keep the entire value quoted.

Arguments normally best left to SiteVault
------------------------------------------
Do not manually add --url, --offline-export-dir, external-domain controls, or offline-export rewriting options unless you fully understand how they interact with SiteVault. Conflicting duplicates may produce incomplete exports or break the online/local link map.

To inspect every option supported by the selected build, run its --help command in a terminal. SiteVault automatically probes that help output and skips unsupported managed options where possible.
""".strip()

YTDLP_ARGUMENT_HELP = r"""
YT-DLP ARGUMENTS AND SUBTITLE EXPRESSIONS

How the extra-arguments field works
-----------------------------------
Enter additional yt-dlp options in shell-style form. Quoted values are supported.

Example:
  --sleep-requests 1 --concurrent-fragments 4 --socket-timeout 30

SiteVault-managed yt-dlp behavior
---------------------------------
SiteVault already supplies the video URL, safe temporary output path, format selector, MP4 merge preference, retry settings, progress template, thumbnail and metadata options, and browser-cookie selection. Existing videos are verified first; only missing or invalid media is downloaded.

Video and subtitle downloads are separate. SiteVault downloads and validates the video first. Subtitles then run in an optional best-effort pass, so a subtitle HTTP 429 or unavailable language can produce a warning but can no longer make a valid video fail.

Avoid overriding these unless you are deliberately changing SiteVault's pipeline:

  --output / -o
  --format / -f
  --merge-output-format
  --progress-template
  --print
  --write-subs / --write-auto-subs
  --sub-langs
  --sub-format / --convert-subs
  --skip-download
  --ignore-errors
  --cookies-from-browser
  --no-part

Overriding output, progress, or partial-download options can prevent integrity checks, accurate progress reporting, or atomic replacement of damaged media.

Custom yt-dlp language expression
---------------------------------
Choose “Custom” in the Subtitles dropdown, then put only the value that would follow yt-dlp's --sub-langs option. Do not type “--sub-langs” in that field.

The expression is a comma-separated list. Entries may be exact language tags or regular expressions. Prefix an entry with a minus sign to exclude it.

Recommended examples:

  all,-live_chat
      Every manual/original subtitle track except live chat when “All manual/original subtitles” is selected. It does not request automatic translations.

  en-orig,en,-live_chat
      Original English plus the normal English tag. This is safer than a broad expression on videos with many translated caption variants.

  en.*,en,-live_chat
      English variants. With an automatic-subtitle preset or Custom mode this may include generated English variants.

  ja.*,ja,-live_chat
      Japanese variants.

  en.*,ja.*,-live_chat
      English and Japanese variants.

  es.*,fr.*,-live_chat
      Spanish and French variants.

  de,en.*,ja.*,-live_chat
      Exact German plus English and Japanese variants.

  all,-live_chat,-en.*
      All subtitle languages except live chat and English variants.

Language tags differ between videos. To inspect one video's available tags in a terminal, run:

  yt-dlp --list-subs 'https://www.youtube.com/watch?v=VIDEO_ID'

Matching subtitle files are converted to VTT for the local HTML5 player. Some videos have no subtitles, and some language labels may be machine-generated or unusual. “All automatic translations” can issue hundreds of subtitle requests for a single video and is intentionally labeled high risk because YouTube may respond with HTTP 429.

Useful optional yt-dlp arguments
--------------------------------
  --sleep-requests 1
      Sleeps between extraction requests. This is a polite default and may reduce rate-limit problems.

  --sleep-subtitles 3
      Sleeps before each subtitle download. SiteVault already applies a short subtitle delay in its separate subtitle pass; a larger value can help with rate limits.

  --sleep-interval 1 --max-sleep-interval 5
      Adds a randomized delay before each video download.

  --concurrent-fragments 4
      Downloads up to four DASH/HLS fragments concurrently. May improve speed, but can increase load and make short-term ETA readings noisier.

  --limit-rate 5M
      Caps transfer speed at approximately 5 MiB/s.

  --socket-timeout 30
      Network socket timeout in seconds.

  --retries 20 --fragment-retries 20
      Increases retry counts. SiteVault already supplies retry values, so later extra arguments may override or supplement them depending on yt-dlp parsing.

  --retry-sleep 'fragment:exp=1:30'
      Uses exponential delay for fragment retries.

  --proxy 'http://127.0.0.1:8080'
      Routes yt-dlp traffic through a proxy.

  --verbose
      Adds diagnostic output to Activity log. Use only while troubleshooting because it is very noisy.

Notes about ETA accuracy
------------------------
Rate limits, sleep options, fragment concurrency, throttling, post-processing, and large differences in video size can all affect ETA stability. SiteVault smooths the queue estimate using completed downloads and byte progress, but arguments that intentionally pause or reshape downloads will still change the remaining time.
""".strip()

LogFn = Callable[[str], None]
ProgressFn = Callable[[int, int, str], None]

# Opening iframe through matching closing tag, or a self-closing iframe.
IFRAME_RE = re.compile(r"(?is)<iframe\b[^>]*?(?:/>|>.*?</iframe\s*>)")
A_OPEN_RE = re.compile(r"(?is)<a\b[^>]*>")
LITE_YOUTUBE_RE = re.compile(r"(?is)<lite-youtube\b[^>]*?(?:/>|>.*?</lite-youtube\s*>)")
NOSCRIPT_RE = re.compile(r"(?is)<noscript\b[^>]*>.*?</noscript\s*>")

# Lazy-load and custom-player wrappers whose opening tag contains a YouTube URL
# or a common YouTube/video identifier attribute. This intentionally replaces
# the complete placeholder block so offline playback does not depend on the
# original site's JavaScript.
YOUTUBE_PLACEHOLDER_BLOCK_RE = re.compile(
    r"(?is)<(?P<tag>div|span|section|figure|p)\b"
    r"(?=[^>]*(?:youtube(?:-nocookie)?\.com|youtu\.be"
    r"|\bdata-youtube-id\s*=|\bdata-videoid\s*="
    r"|\bdata-plyr-embed-id\s*=))"
    r"[^>]*>.*?</(?P=tag)\s*>"
)

CSP_META_RE = re.compile(
    r"(?is)<meta\b(?=[^>]*\bhttp-equiv\s*=\s*(?:[\"']content-security-policy[\"']|content-security-policy))[^>]*>"
)
RUNTIME_SCRIPT_RE = re.compile(
    r"(?is)<script\b[^>]*\bid\s*=\s*[\"']siteone-offline-youtube-runtime[\"'][^>]*>.*?</script\s*>"
)

# Players inserted by earlier versions. Replacing the whole wrapper lets a
# later run upgrade player paths/markup without requiring a fresh SiteOne crawl.
OFFLINE_PLAYER_BLOCK_RE = re.compile(
    r"(?is)<div\b(?=[^>]*\boffline-youtube-player\b)[^>]*>.*?</div\s*>"
)

# Common JS/custom-player markup found in rendered SiteOne exports.
CUSTOM_YOUTUBE_BLOCK_RE = re.compile(
    r"(?is)<(?P<tag>div|span|section)\b"
    r"(?=[^>]*(?:\bdata-plyr-provider\s*=\s*(?:[\"']youtube[\"']|youtube)"
    r"|\bdata-youtube-id\s*=|\bdata-videoid\s*=))"
    r"[^>]*>.*?</(?P=tag)\s*>"
)

YOUTUBE_URL_RE = re.compile(
    r"(?i)(?:(?:https?:)?//)?"
    r"(?:(?:www|m|music)\.)?"
    r"(?:youtube(?:-nocookie)?\.com|youtu\.be)/"
    r"[^\s\"'<>]+"
)

# Finds IDs in common player configuration that may not contain a complete URL.
VIDEO_ID_HINT_RE = re.compile(
    r"(?ix)"
    r"(?:"
    r"\bvideoId\s*[:=]\s*"
    r"|\bdata-plyr-embed-id\s*=\s*"
    r"|\bdata-youtube-id\s*=\s*"
    r"|\bdata-videoid\s*=\s*"
    r"|\bvideoid\s*=\s*"
    r")"
    r"[\"']?([A-Za-z0-9_-]{11})"
)

ATTR_TEMPLATE = (
    # Attribute names must be matched exactly.  A plain word boundary also
    # matches ``src`` inside ``data-src`` or ``data-sf-original-src`` because
    # a hyphen is not a regex word character.  Besides corrupting lazy-load
    # handling, that made the offline audit classify SingleFile's provenance
    # metadata as an active remote image.  Exclude every character that is
    # legal inside an HTML attribute name before the requested attribute.
    r"(?is)(?P<prefix>(?<![A-Za-z0-9_:-]){attribute}\s*=\s*)"
    r"(?:(?P<quote>[\"'])(?P<quoted>.*?)(?P=quote)|(?P<bare>[^\s>]+))"
)


@dataclass
class PatchConfig:
    root: Path
    media_dir: str = DEFAULT_MEDIA_DIR
    max_height: int = 1080
    sub_langs: str | None = "all,-live_chat"
    auto_subtitles: bool = False
    cookies_from_browser: str | None = None
    recode_mp4: bool = False
    backup: bool = True
    yt_dlp_args: list[str] = field(default_factory=list)
    existing_only: bool = False


@dataclass
class CreateConfig:
    url: str
    output: Path
    siteone_binary: str
    use_browser: bool = True
    preserve_url_structure: bool = False
    ignore_robots: bool = False
    siteone_args: list[str] = field(default_factory=list)
    patch: PatchConfig | None = None
    external_depth: int = 0
    external_limit: int = 0  # 0 means every unique direct external link
    external_workers: int = 3
    link_preference: str = "local"
    terminal_external_pages: bool = True
    clean_external_rebuild: bool = False
    external_recovery: str = "live-history"
    retry_external_failures_only: bool = False


@dataclass
class ProcessController:
    cancel_event: threading.Event = field(default_factory=threading.Event)
    process: subprocess.Popen[str] | None = None
    processes: set[subprocess.Popen[str]] = field(default_factory=set)
    lock: threading.Lock = field(default_factory=threading.Lock)

    def register(self, process: subprocess.Popen[str]) -> None:
        with self.lock:
            self.process = process
            self.processes.add(process)

    def unregister(self, process: subprocess.Popen[str]) -> None:
        with self.lock:
            self.processes.discard(process)
            if self.process is process:
                self.process = next(iter(self.processes), None)

    def cancel(self) -> None:
        self.cancel_event.set()
        with self.lock:
            processes = list(self.processes)
            if self.process and self.process not in processes:
                processes.append(self.process)
        for process in processes:
            if process.poll() is None:
                try:
                    process.terminate()
                except OSError:
                    pass


def console_log(message: str) -> None:
    print(message, flush=True)


def console_progress(current: int, total: int, message: str) -> None:
    console_log(f"[{current}/{total}] {message}")


def normalize_candidate(value: str) -> str:
    value = html.unescape(value).replace("\\/", "/").replace("\\u0026", "&")
    return value.strip().rstrip('.,;:!?)]}\"\'')


def valid_video_id(value: str | None) -> str | None:
    if value and re.fullmatch(r"[A-Za-z0-9_-]{11}", value):
        return value
    return None


def youtube_id_from_siteone_path(value: str) -> str | None:
    """Extract an ID from normal or SiteOne-rewritten YouTube addresses.

    Older SiteOne offline exports can rewrite an iframe source such as
    ``https://www.youtube.com/embed/VIDEO_ID`` into a local-looking path like
    ``/_www.youtube.com/embed/VIDEO_ID.<cachehash>.jpg``.  It is still an
    iframe URL, not a useful poster image.  Accept the 11-character ID before
    SiteOne's hash/extension suffix so the iframe can be replaced locally.
    """
    normalized = normalize_candidate(value)
    lowered = normalized.lower()

    if "youtube.com" in lowered or "youtube-nocookie.com" in lowered:
        match = re.search(
            r"(?i)youtube(?:-nocookie)?\.com/(?:embed|shorts|live|v)/"
            r"([A-Za-z0-9_-]{11})(?=$|[./?&#])",
            normalized,
        )
        if match:
            return valid_video_id(match.group(1))

        match = re.search(r"(?i)[?&]v=([A-Za-z0-9_-]{11})(?=$|[&#])", normalized)
        if match:
            return valid_video_id(match.group(1))

    if "youtu.be" in lowered:
        match = re.search(
            r"(?i)youtu\.be/([A-Za-z0-9_-]{11})(?=$|[./?&#])",
            normalized,
        )
        if match:
            return valid_video_id(match.group(1))

    return None


def youtube_id_from_url(raw_url: str) -> str | None:
    value = normalize_candidate(raw_url)

    # Check before URL parsing because SiteOne's exported pseudo-host paths
    # (for example /_www.youtube.com/embed/ID.hash.jpg) are not valid normal
    # web URLs and would otherwise be interpreted as host ``_www.youtube.com``.
    mirrored_id = youtube_id_from_siteone_path(value)
    if mirrored_id:
        return mirrored_id

    if value.startswith("//"):
        value = "https:" + value
    elif not re.match(r"(?i)^https?://", value):
        value = "https://" + value.lstrip("/")

    try:
        parsed = urlsplit(value)
    except ValueError:
        return None

    host = (parsed.hostname or "").lower()
    for prefix in ("www.", "m.", "music."):
        if host.startswith(prefix):
            host = host[len(prefix) :]
            break

    segments = [segment for segment in parsed.path.split("/") if segment]

    if host == "youtu.be":
        return valid_video_id(segments[0] if segments else None)

    if host not in {"youtube.com", "youtube-nocookie.com"}:
        return None

    if parsed.path.rstrip("/") == "/watch":
        return valid_video_id(parse_qs(parsed.query).get("v", [None])[0])

    if len(segments) >= 2 and segments[0].lower() in {"embed", "shorts", "live", "v"}:
        return valid_video_id(segments[1])

    return None


def get_attribute(tag: str, attribute: str) -> tuple[str, re.Match[str]] | None:
    pattern = re.compile(ATTR_TEMPLATE.format(attribute=re.escape(attribute)))
    match = pattern.search(tag)
    if not match:
        return None
    value = match.group("quoted") if match.group("quote") else match.group("bare")
    return value, match


def replace_attribute(tag: str, attribute: str, new_value: str) -> str:
    found = get_attribute(tag, attribute)
    if not found:
        return tag
    _, match = found
    quote = match.group("quote") or '"'
    replacement = f"{match.group('prefix')}{quote}{new_value}{quote}"
    return tag[: match.start()] + replacement + tag[match.end() :]


def set_attribute(tag: str, attribute: str, new_value: str) -> str:
    """Set or add an HTML attribute on an opening tag."""
    escaped = html.escape(new_value, quote=True)
    if get_attribute(tag, attribute):
        return replace_attribute(tag, attribute, escaped)
    close = tag.rfind(">")
    if close < 0:
        return tag
    insert_at = close - 1 if close > 0 and tag[close - 1] == "/" else close
    return tag[:insert_at] + f' {attribute}="{escaped}"' + tag[insert_at:]


def remove_attribute(tag: str, attribute: str) -> str:
    """Remove an HTML attribute without disturbing the rest of the tag."""
    found = get_attribute(tag, attribute)
    if not found:
        return tag
    _value, match = found
    start = match.start()
    # ATTR_TEMPLATE includes any whitespace before the attribute.  Removing the
    # full match avoids leaving duplicate spaces behind.
    return tag[:start] + tag[match.end():]


def video_id_from_element(tag: str) -> str | None:
    for attribute in (
        "src",
        "data-src",
        "data-lazy-src",
        "data-url",
        "href",
    ):
        found = get_attribute(tag, attribute)
        if found:
            video_id = youtube_id_from_url(found[0])
            if video_id:
                return video_id

    for attribute in (
        "videoid",
        "video-id",
        "data-videoid",
        "data-youtube-id",
        "data-plyr-embed-id",
    ):
        found = get_attribute(tag, attribute)
        if found:
            video_id = valid_video_id(found[0])
            if video_id:
                return video_id

    # Fallback for noscript blocks and lazy-load wrappers where the YouTube URL
    # is nested in the block rather than directly on the outer element.
    normalized = html.unescape(tag).replace("\\/", "/").replace("\\u0026", "&")
    for match in YOUTUBE_URL_RE.finditer(normalized):
        video_id = youtube_id_from_url(match.group(0))
        if video_id:
            return video_id
    hint = VIDEO_ID_HINT_RE.search(normalized)
    if hint:
        return valid_video_id(hint.group(1))
    return None


def iter_files(root: Path, extensions: set[str]) -> Iterable[Path]:
    for path in root.rglob("*"):
        if path.is_file() and path.suffix.lower() in extensions:
            yield path


def file_looks_like_html(path: Path | None) -> bool:
    """Recognize HTML content even when SiteOne saved it with .jpg/.png/etc.

    SiteOne 1.0.8 sometimes preserves a misleading source suffix for WordPress
    oEmbed endpoints (for example ``embed/index.jpg``) even though the stored
    bytes are a complete HTML document.  Browser MIME handling then treats the
    snapshot as an image and links/scripts inside it never work.
    """
    if path is None:
        return False
    try:
        if not path.is_file() or path.stat().st_size < 16:
            return False
        prefix = path.read_bytes()[:16384]
    except OSError:
        return False
    if b"\x00" in prefix:
        return False
    sample = prefix.lstrip(b"\xef\xbb\xbf\x00\t\r\n ").lower()
    return (
        path.suffix.lower() in HTML_EXTENSIONS
        or sample.startswith(b"<!doctype html")
        or sample.startswith(b"<html")
        or sample.startswith((b"<head", b"<body", b"<meta", b"<style", b"<script"))
        or b"<html" in sample[:4096]
        or (b"<head" in sample[:4096] and b"<body" in sample)
    )


def iter_html_documents(root: Path) -> Iterable[Path]:
    """Yield normal HTML files plus HTML that SiteOne mislabeled as media."""
    for path in root.rglob("*"):
        if not path.is_file() or path.name.endswith((".bak", ".pre-sitevault.bak")):
            continue
        # SiteOne can also do the inverse: an extensionless image request may
        # be stored as ``.../index.html`` even though the body is JPEG/WebP.
        # Checking the bytes is therefore mandatory even for an .html suffix.
        # Treating those files as documents corrupts them when SiteVault adds
        # terminal-page styles and scripts.
        if file_looks_like_html(path):
            yield path


def count_html_files(root: Path, limit: int | None = None) -> int:
    count = 0
    for _path in iter_files(root, HTML_EXTENSIONS):
        count += 1
        if limit is not None and count >= limit:
            break
    return count


def resolve_siteone_export_root(selected: Path) -> Path:
    """Resolve a selected SiteOne output or its immediate parent directory."""
    selected = selected.expanduser().resolve()
    if not selected.is_dir():
        return selected

    if count_html_files(selected, limit=1):
        return selected

    candidates = [
        child
        for child in selected.iterdir()
        if child.is_dir() and count_html_files(child, limit=1)
    ]
    if len(candidates) == 1:
        return candidates[0]
    return selected


def discover_video_ids(root: Path, log: LogFn = console_log) -> set[str]:
    found: set[str] = set()
    scanned = 0
    for path in iter_files(root, SCAN_EXTENSIONS):
        # Skip our generated media and backups.
        if "offline_media" in path.parts or path.name.endswith(".pre-local-video.bak"):
            continue
        scanned += 1
        try:
            # Latin-1 is a one-byte mapping and therefore preserves arbitrary source bytes.
            text = path.read_bytes().decode("latin-1")
        except OSError as exc:
            log(f"Warning: could not read {path}: {exc}")
            continue

        normalized = html.unescape(text).replace("\\/", "/").replace("\\u0026", "&")
        for match in YOUTUBE_URL_RE.finditer(normalized):
            video_id = youtube_id_from_url(match.group(0))
            if video_id:
                found.add(video_id)

        for match in VIDEO_ID_HINT_RE.finditer(normalized):
            video_id = valid_video_id(match.group(1))
            if video_id:
                found.add(video_id)

        if path.suffix.lower() in HTML_EXTENSIONS:
            for pattern in (IFRAME_RE, A_OPEN_RE, LITE_YOUTUBE_RE, NOSCRIPT_RE, YOUTUBE_PLACEHOLDER_BLOCK_RE, CUSTOM_YOUTUBE_BLOCK_RE):
                for match in pattern.finditer(text):
                    video_id = video_id_from_element(match.group(0))
                    if video_id:
                        found.add(video_id)

    log(f"Scanned {scanned} SiteOne export file(s).")
    return found


def locate_video(video_dir: Path) -> Path | None:
    for extension in VIDEO_EXTENSIONS:
        candidate = video_dir / f"video{extension}"
        if candidate.exists() and candidate.stat().st_size > 0:
            return candidate
    return None


def locate_poster(video_dir: Path) -> Path | None:
    for extension in (".jpg", ".jpeg", ".png", ".webp"):
        candidate = video_dir / f"video{extension}"
        if candidate.exists() and candidate.stat().st_size > 0:
            return candidate
    return None


def locate_tracks(video_dir: Path) -> list[Path]:
    return sorted(video_dir.glob("video.*.vtt"))


def relative_url(target: Path, page_dir: Path) -> str:
    relative = os.path.relpath(target, page_dir).replace(os.sep, "/")
    # Keep injected HTML ASCII-only and make spaces/non-ASCII SiteOne paths browser-safe.
    return quote(relative, safe="/:@-._~!$&'()*+,;=%")


def track_markup(track: Path, page_dir: Path) -> str:
    language = track.name[len("video.") : -len(".vtt")]
    safe_language = html.escape(language, quote=True)
    src = html.escape(relative_url(track, page_dir), quote=True)
    return (
        f'<track kind="subtitles" src="{src}" srclang="{safe_language}" '
        f'label="{safe_language}">'
    )


def inline_player_markup(video_id: str, media: dict[str, object], page_dir: Path) -> str:
    video = media["video"]
    assert isinstance(video, Path)
    player = video.parent / "embed.html"
    # Keep a page-relative path, but also store it separately. A preserved <base>
    # element can make ordinary relative iframe URLs resolve from the wrong
    # directory. The runtime repair script resolves this value explicitly
    # against window.location.href, which ignores document <base> elements.
    player_relative = relative_url(player, page_dir)
    player_src = html.escape(player_relative, quote=True)
    title = html.escape(f"Offline YouTube video {video_id}", quote=True)
    return (
        f'<div class="offline-youtube-player" data-offline-youtube="1" '
        f'data-youtube-id="{video_id}" '
        'style="display:block!important;visibility:visible!important;opacity:1!important;'
        'position:relative!important;width:100%!important;max-width:100%!important;'
        'min-height:240px!important;aspect-ratio:16/9!important;background:#000!important;'
        'overflow:hidden!important;clear:both!important">'
        f'<iframe src="{player_src}" data-offline-player-relative="{player_src}" '
        f'title="{title}" allowfullscreen '
        'style="display:block!important;visibility:visible!important;opacity:1!important;'
        'position:absolute!important;inset:0!important;width:100%!important;height:100%!important;'
        'border:0!important;background:#000!important"></iframe>'
        f'<noscript><p><a href="{player_src}">Open local video {video_id}</a></p></noscript>'
        '</div>'
    )


def runtime_repair_script(
    media_by_id: dict[str, dict[str, object]], page_dir: Path
) -> str:
    player_map: dict[str, str] = {}
    for video_id, media in media_by_id.items():
        video = media.get("video")
        if isinstance(video, Path):
            player_map[video_id] = relative_url(video.parent / "embed.html", page_dir)

    mapping_json = json.dumps(player_map, ensure_ascii=True, separators=(",", ":"))
    return rf'''<script id="siteone-offline-youtube-runtime">
(function() {{
  "use strict";
  const players = {mapping_json};

  function videoId(value) {{
    if (!value) return null;
    const s = String(value).replace(/\\\//g, "/");
    let m = s.match(/(?:youtu\.be\/|youtube(?:-nocookie)?\.com\/(?:embed|shorts|live|v)\/)([A-Za-z0-9_-]{{11}})(?=$|[./?&#])/i);
    if (m) return m[1];
    m = s.match(/[?&]v=([A-Za-z0-9_-]{{11}})/i);
    if (m) return m[1];
    return players[s] ? s : null;
  }}

  function findId(el) {{
    const attrs = ["src", "href", "data-src", "data-lazy-src", "data-url",
      "data-video-url", "data-embed-url", "videoid", "video-id",
      "data-videoid", "data-youtube-id", "data-plyr-embed-id"];
    for (const name of attrs) {{
      const id = videoId(el.getAttribute && el.getAttribute(name));
      if (id && players[id]) return id;
    }}
    if (el.dataset) {{
      for (const value of Object.values(el.dataset)) {{
        const id = videoId(value);
        if (id && players[id]) return id;
      }}
    }}
    return null;
  }}

  function explicitPageRelativeUrl(value) {{
    try {{
      return new URL(value, window.location.href).href;
    }} catch (_) {{
      return value;
    }}
  }}

  function makePlayer(id) {{
    const wrap = document.createElement("div");
    wrap.className = "offline-youtube-player";
    wrap.dataset.offlineYoutube = "1";
    wrap.dataset.youtubeId = id;
    wrap.setAttribute("style", "display:block!important;visibility:visible!important;opacity:1!important;position:relative!important;width:100%!important;max-width:100%!important;min-height:240px!important;aspect-ratio:16/9!important;background:#000!important;overflow:hidden!important;clear:both!important");
    const frame = document.createElement("iframe");
    frame.dataset.offlinePlayerRelative = players[id];
    frame.src = explicitPageRelativeUrl(players[id]);
    frame.title = "Offline YouTube video " + id;
    frame.allowFullscreen = true;
    frame.setAttribute("style", "display:block!important;visibility:visible!important;opacity:1!important;position:absolute!important;inset:0!important;width:100%!important;height:100%!important;border:0!important;background:#000!important");
    wrap.appendChild(frame);
    return wrap;
  }}

  function repairLocalFrames(root) {{
    const frames = [];
    if (root && root.nodeType === 1 && root.matches && root.matches(".offline-youtube-player iframe[data-offline-player-relative]")) frames.push(root);
    if (root && root.querySelectorAll) frames.push(...root.querySelectorAll(".offline-youtube-player iframe[data-offline-player-relative]"));
    for (const frame of frames) {{
      const relative = frame.getAttribute("data-offline-player-relative");
      if (!relative) continue;
      const desired = explicitPageRelativeUrl(relative);
      if (frame.src !== desired) frame.src = desired;
    }}
  }}

  function repair(root) {{
    repairLocalFrames(root);
    const selector = "iframe, lite-youtube, [data-src], [data-lazy-src], [data-url], [data-video-url], [data-embed-url], [data-youtube-id], [data-videoid], [data-plyr-embed-id]";
    const nodes = [];
    if (root && root.nodeType === 1 && root.matches && root.matches(selector)) nodes.push(root);
    if (root && root.querySelectorAll) nodes.push(...root.querySelectorAll(selector));
    for (const el of nodes) {{
      if (!el.isConnected || el.closest(".offline-youtube-player")) continue;
      const id = findId(el);
      if (!id || !players[id]) continue;
      if (el.tagName === "A") el.href = explicitPageRelativeUrl(players[id]);
      else el.replaceWith(makePlayer(id));
    }}
  }}

  function start() {{
    repair(document);
    const observer = new MutationObserver(records => {{
      for (const record of records) {{
        for (const node of record.addedNodes) repair(node);
        if (record.type === "attributes") repair(record.target);
      }}
    }});
    observer.observe(document.documentElement, {{
      childList: true, subtree: true, attributes: true,
      attributeFilter: ["src", "href", "data-src", "data-lazy-src", "data-url",
        "data-video-url", "data-embed-url", "data-youtube-id", "data-videoid",
        "data-plyr-embed-id"]
    }});
  }}

  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", start, {{once:true}});
  else start();
}})();
</script>'''

def load_info(video_dir: Path, video_id: str) -> dict[str, object]:
    info_path = video_dir / "video.info.json"
    if not info_path.exists():
        return {"id": video_id, "title": f"YouTube video {video_id}"}
    try:
        with info_path.open("r", encoding="utf-8") as handle:
            data = json.load(handle)
            return data if isinstance(data, dict) else {"id": video_id}
    except (OSError, json.JSONDecodeError):
        return {"id": video_id, "title": f"YouTube video {video_id}"}


def create_player_page(video_id: str, video_dir: Path, media: dict[str, object]) -> Path:
    """Create both a full player page and a minimal iframe-safe embed page."""
    info = load_info(video_dir, video_id)
    title = str(info.get("title") or f"YouTube video {video_id}")
    channel = str(info.get("channel") or info.get("uploader") or "")
    webpage_url = str(info.get("webpage_url") or f"https://www.youtube.com/watch?v={video_id}")
    video = media["video"]
    assert isinstance(video, Path)
    poster = media.get("poster")
    mime = mimetypes.guess_type(video.name)[0] or "video/mp4"
    poster_attr = f' poster="{html.escape(poster.name, quote=True)}"' if isinstance(poster, Path) else ""
    tracks_obj = media.get("tracks", [])
    tracks = "\n".join(
        track_markup(track, video_dir)
        for track in tracks_obj
        if isinstance(track, Path)
    )
    channel_html = f"<p>{html.escape(channel)}</p>" if channel else ""
    source = (
        f'<source src="{html.escape(video.name, quote=True)}" '
        f'type="{html.escape(mime, quote=True)}">'
    )

    # This page is used inside the mirrored page's 16:9 iframe. It deliberately
    # contains only the video so it fills the frame without nested scrollbars,
    # metadata, or a history button.
    embed_page = f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{html.escape(title)}</title>
<style>
:root {{ color-scheme: dark; }}
html, body {{ width:100%; height:100%; margin:0; overflow:hidden; background:#000; }}
video {{ display:block; width:100%; height:100%; object-fit:contain; background:#000; }}
</style>
</head>
<body>
<video controls preload="metadata" playsinline{poster_attr}>
  {source}
  {tracks}
  Your browser cannot play this local video.
</video>
</body>
</html>
"""
    embed_path = video_dir / "embed.html"
    embed_path.write_text(embed_page, encoding="utf-8")

    # This fuller page is used when a normal YouTube link or caption is clicked.
    player_page = f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{html.escape(title)}</title>
<style>
:root {{ color-scheme: dark; }}
body {{ margin:0; background:#111; color:#eee; font-family:system-ui,sans-serif; }}
main {{ width:min(1100px, 96vw); margin:2rem auto; }}
video {{ display:block; width:100%; max-height:78vh; background:#000; }}
a {{ color:#8ecbff; }}
.meta {{ margin-top:1rem; line-height:1.45; }}
button {{ margin-bottom:1rem; padding:.55rem .9rem; cursor:pointer; }}
</style>
</head>
<body>
<main>
<button type="button" onclick="history.back()">Back</button>
<video controls preload="metadata" playsinline{poster_attr}>
  {source}
  {tracks}
  Your browser cannot play this local video.
</video>
<div class="meta">
<h1>{html.escape(title)}</h1>
{channel_html}
<p>Archived YouTube ID: <code>{video_id}</code></p>
<p>Original address: <a href="{html.escape(webpage_url, quote=True)}">{html.escape(webpage_url)}</a></p>
</div>
</main>
</body>
</html>
"""
    player_path = video_dir / "player.html"
    player_path.write_text(player_page, encoding="utf-8")
    return player_path


def command_exists(command: str) -> bool:
    if not command:
        return False
    candidate = Path(command).expanduser()
    if candidate.is_file():
        # AppImages can be made executable automatically during preparation.
        return is_appimage(candidate) or os.access(candidate, os.X_OK)
    return shutil.which(command) is not None


def resolve_command(command: str) -> str:
    candidate = Path(command).expanduser()
    if candidate.is_file():
        return str(candidate.resolve())
    found = shutil.which(command)
    if found:
        return found
    raise RuntimeError(f"Required executable not found: {command}")


def is_appimage(path: str | Path) -> bool:
    return Path(path).name.lower().endswith(".appimage")


def app_cache_root() -> Path:
    xdg_cache = os.environ.get("XDG_CACHE_HOME")
    base = Path(xdg_cache).expanduser() if xdg_cache else Path.home() / ".cache"
    return base / "sitevault" / "siteone-appimages"


def find_extracted_siteone_command(appdir: Path) -> list[Path] | None:
    """Return the real crawler command bundled in a SiteOne GUI AppImage.

    The AppDir-root ``siteone-crawler`` executable is Electron itself and must
    never be selected: launching it opens the SiteOne desktop interface. SiteOne
    1.0.8 runs its crawler with the bundled Swoole PHP runtime followed by
    ``resources/src/siteone-crawler/src/crawler.php``.
    """
    resources_roots = (
        appdir / "resources",
        appdir / "usr" / "lib" / "siteone-crawler" / "resources",
        appdir / "usr" / "share" / "siteone-crawler" / "resources",
    )

    # SiteOne GUI v1.0.8 and newer Electron builds.
    for resources in resources_roots:
        crawler_php = resources / "src" / "siteone-crawler" / "src" / "crawler.php"
        for runtime_name in ("swoole-cli", "crawler"):
            runtime = resources / "bin" / runtime_name
            if runtime.is_file() and crawler_php.is_file():
                return [runtime, crawler_php]

    # Older/alternate packages may ship a self-contained crawler executable.
    standalone_candidates = (
        appdir / "resources" / "crawler",
        appdir / "resources" / "bin" / "crawler",
        appdir / "usr" / "bin" / "siteone-crawler-cli",
        appdir / "usr" / "bin" / "crawler",
        appdir / "crawler",
    )
    for candidate in standalone_candidates:
        if candidate.is_file():
            return [candidate]

    # Last-resort search, explicitly excluding Electron/AppImage launchers.
    forbidden_names = {"siteone-crawler", "apprun"}
    executables = sorted(
        (
            path
            for path in appdir.rglob("*")
            if path.is_file()
            and path.name.lower() in {"swoole-cli", "crawler", "siteone-crawler-cli"}
            and path.name.lower() not in forbidden_names
        ),
        key=lambda path: (len(path.parts), str(path)),
    )
    for executable in executables:
        if executable.name == "swoole-cli":
            nearby_php = appdir / "resources" / "src" / "siteone-crawler" / "src" / "crawler.php"
            if nearby_php.is_file():
                return [executable, nearby_php]
        else:
            return [executable]
    return None


def extract_siteone_command_from_appimage(
    appimage: Path,
    log: LogFn = console_log,
) -> list[Path]:
    """Extract and return the crawler command bundled in the AppImage.

    The returned list may contain two entries: the Swoole runtime and the
    crawler.php script. It intentionally never returns the Electron GUI binary.
    """
    appimage = appimage.expanduser().resolve()
    if not appimage.is_file():
        raise RuntimeError(f"SiteOne AppImage not found: {appimage}")
    if not os.access(appimage, os.X_OK):
        try:
            appimage.chmod(appimage.stat().st_mode | 0o111)
        except OSError as exc:
            raise RuntimeError(
                f"The SiteOne AppImage is not executable. Run: chmod +x {shlex.quote(str(appimage))}"
            ) from exc

    stat = appimage.stat()
    identity = f"{appimage}:{stat.st_size}:{stat.st_mtime_ns}".encode("utf-8")
    cache_key = hashlib.sha256(identity).hexdigest()[:20]
    cache_dir = app_cache_root() / cache_key
    appdir = cache_dir / "squashfs-root"
    cached_command = find_extracted_siteone_command(appdir) if appdir.is_dir() else None
    if cached_command:
        runtime = cached_command[0]
        if not os.access(runtime, os.X_OK):
            runtime.chmod(runtime.stat().st_mode | 0o111)
        printable = " ".join(shlex.quote(str(part)) for part in cached_command)
        log(f"Using cached crawler command extracted from AppImage: {printable}")
        return cached_command

    cache_dir.parent.mkdir(parents=True, exist_ok=True)
    work_dir = Path(
        tempfile.mkdtemp(prefix=f"{cache_key}-", dir=str(cache_dir.parent))
    )
    log("SiteOne AppImage selected; extracting its bundled CLI (one-time setup) ...")
    try:
        completed = subprocess.run(
            [str(appimage), "--appimage-extract"],
            cwd=str(work_dir),
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            text=True,
            errors="replace",
            timeout=180,
            check=False,
        )
        if completed.returncode != 0:
            details = (completed.stderr or "").strip()
            if len(details) > 2000:
                details = details[-2000:]
            raise RuntimeError(
                "Could not extract the SiteOne AppImage. "
                f"Exit status: {completed.returncode}. {details}"
            )

        extracted_appdir = work_dir / "squashfs-root"
        extracted_command = find_extracted_siteone_command(extracted_appdir)
        if not extracted_command:
            raise RuntimeError(
                "The selected AppImage was extracted, but the bundled crawler runtime "
                "and crawler.php could not be found."
            )
        extracted_command[0].chmod(extracted_command[0].stat().st_mode | 0o111)

        if cache_dir.exists():
            shutil.rmtree(cache_dir)
        work_dir.rename(cache_dir)
        cached_command = find_extracted_siteone_command(cache_dir / "squashfs-root")
        if not cached_command:
            raise RuntimeError("SiteOne AppImage cache was created, but its crawler command could not be reopened.")
        printable = " ".join(shlex.quote(str(part)) for part in cached_command)
        log(f"Using bundled SiteOne crawler command: {printable}")
        return cached_command
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError(
            "Timed out while extracting the SiteOne AppImage. Verify that the file is complete "
            "and executable."
        ) from exc
    finally:
        if work_dir.exists() and work_dir != cache_dir:
            shutil.rmtree(work_dir, ignore_errors=True)


def resolve_siteone_command(command: str, log: LogFn = console_log) -> list[str]:
    resolved = Path(resolve_command(command))
    if is_appimage(resolved):
        return [str(part) for part in extract_siteone_command_from_appimage(resolved, log)]
    return [str(resolved)]


_SITEONE_HELP_CACHE: dict[tuple[str, ...], str] = {}


def probe_siteone_help(command_prefix: Sequence[str], log: LogFn = console_log) -> str:
    """Return the selected crawler's help text without launching the Electron UI.

    SiteOne's AppImage can bundle an older crawler than the current standalone
    release. Probing the actual internal command lets us construct a compatible
    invocation rather than assuming every documented option exists.
    """
    key = tuple(str(part) for part in command_prefix)
    if key in _SITEONE_HELP_CACHE:
        return _SITEONE_HELP_CACHE[key]

    try:
        completed = subprocess.run(
            [*key, "--help"],
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            errors="replace",
            timeout=30,
            check=False,
        )
        help_text = completed.stdout or ""
    except (OSError, subprocess.TimeoutExpired) as exc:
        log(f"Warning: could not inspect SiteOne options ({exc}). Using conservative defaults.")
        help_text = ""

    _SITEONE_HELP_CACHE[key] = help_text
    version_match = re.search(r"(?im)^\s*Version:\s*(.+?)\s*$", help_text)
    if version_match:
        log(f"Detected SiteOne crawler version: {version_match.group(1)}")
    return help_text


def siteone_option_supported(help_text: str, option: str) -> bool:
    """Check whether an option name is advertised by this exact crawler build."""
    if not help_text:
        return False
    name = option.split("=", 1)[0]
    return re.search(rf"(?m)^\s*{re.escape(name)}(?:[=<\s]|$)", help_text) is not None


def append_siteone_option(
    command: list[str],
    help_text: str,
    option: str,
    log: LogFn,
    unsupported_message: str | None = None,
) -> bool:
    if siteone_option_supported(help_text, option):
        command.append(option)
        return True
    if unsupported_message:
        log(unsupported_message)
    return False


def find_siteone_binary() -> str:
    for name in ("siteone-crawler", "siteone-crawler-static"):
        found = shutil.which(name)
        if found:
            return found

    home = Path.home()
    candidates: list[Path] = []
    for base in (home / ".local/bin", home / "Downloads", home / "Applications"):
        if not base.exists():
            continue
        candidates.extend(base.glob("siteone-crawler"))
        candidates.extend(base.glob("siteone-crawler*/siteone-crawler"))
        candidates.extend(base.glob("SiteOne*Crawler*.AppImage"))
    for candidate in candidates:
        if candidate.is_file() and os.access(candidate, os.X_OK):
            return str(candidate.resolve())
    return "siteone-crawler"


def run_process(
    command: Sequence[str],
    log: LogFn,
    controller: ProcessController | None = None,
    cwd: Path | None = None,
) -> int:
    printable = " ".join(shlex.quote(str(part)) for part in command)
    log(f"$ {printable}")
    if controller and controller.cancel_event.is_set():
        return 130

    process = subprocess.Popen(
        [str(part) for part in command],
        cwd=str(cwd) if cwd else None,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        errors="replace",
        bufsize=1,
    )
    if controller:
        controller.register(process)

    assert process.stdout is not None
    try:
        while True:
            if controller and controller.cancel_event.is_set() and process.poll() is None:
                process.terminate()
            line = process.stdout.readline()
            if line:
                log(line.rstrip())
            elif process.poll() is not None:
                break
            else:
                time.sleep(0.05)
        return int(process.wait())
    finally:
        if controller:
            controller.unregister(process)


def download_video(
    video_id: str,
    media_root: Path,
    max_height: int,
    sub_langs: str | None,
    cookies_from_browser: str | None,
    recode_mp4: bool,
    extra_args: list[str],
    log: LogFn,
    controller: ProcessController | None,
    existing_hint: Path | None = None,
    allow_download: bool = True,
) -> tuple[dict[str, object] | None, str | None]:
    video_dir = media_root / video_id
    video_dir.mkdir(parents=True, exist_ok=True)

    existing: Path | None = None
    if existing_hint is not None:
        try:
            hinted = existing_hint.expanduser().resolve()
            if hinted.is_file() and hinted.stat().st_size > 0:
                existing = hinted
                video_dir = hinted.parent
        except OSError:
            existing = None
    if existing is None:
        existing = locate_video(video_dir)

    if existing:
        log(f"Reusing existing local video {video_id}: {existing}")
    elif not allow_download:
        return None, "local video not found; strict reuse-only mode prevented downloading"
    else:
        try:
            yt_dlp = resolve_command("yt-dlp")
        except RuntimeError as exc:
            return None, str(exc)

        format_selector = (
            f"bestvideo[height<={max_height}][ext=mp4][vcodec^=avc1]+bestaudio[ext=m4a]/"
            f"best[height<={max_height}][ext=mp4][vcodec^=avc1]/"
            f"bestvideo[height<={max_height}]+bestaudio/best[height<={max_height}]/best"
        )
        command = [
            yt_dlp,
            "--no-playlist",
            "--continue",
            "--no-overwrites",
            "--write-info-json",
            "--write-thumbnail",
            "--convert-thumbnails",
            "jpg",
            "--format",
            format_selector,
            "--merge-output-format",
            "mp4",
            "--output",
            str(video_dir / "video.%(ext)s"),
        ]
        if sub_langs:
            command += [
                "--write-subs",
                "--write-auto-subs",
                "--sub-langs",
                sub_langs,
                "--sub-format",
                "vtt",
                "--convert-subs",
                "vtt",
            ]
        if cookies_from_browser:
            command += ["--cookies-from-browser", cookies_from_browser]
        if recode_mp4:
            command += ["--recode-video", "mp4"]
        command += extra_args
        command.append(f"https://www.youtube.com/watch?v={video_id}")

        log(f"Downloading YouTube video {video_id} ...")
        result = run_process(command, log, controller)
        if result == 130:
            return None, "cancelled"
        if result != 0:
            return None, f"yt-dlp exited with status {result}"

    video = locate_video(video_dir)
    if not video:
        return None, "download completed but no playable video file was found"

    media: dict[str, object] = {"video": video}
    poster = locate_poster(video_dir)
    if poster:
        media["poster"] = poster
    tracks = locate_tracks(video_dir)
    if tracks:
        media["tracks"] = tracks
    create_player_page(video_id, video_dir, media)
    return media, None


def patch_html_file(
    path: Path,
    media_by_id: dict[str, dict[str, object]],
    backup: bool,
    log: LogFn,
) -> bool:
    try:
        original_bytes = path.read_bytes()
    except OSError as exc:
        log(f"Warning: could not read {path}: {exc}")
        return False

    text = original_bytes.decode("latin-1")

    normalized_text = html.unescape(text).replace("\\/", "/").replace("\\u0026", "&")
    page_video_ids: set[str] = set()
    for match in YOUTUBE_URL_RE.finditer(normalized_text):
        video_id = youtube_id_from_url(match.group(0))
        if video_id:
            page_video_ids.add(video_id)
    for match in VIDEO_ID_HINT_RE.finditer(normalized_text):
        video_id = valid_video_id(match.group(1))
        if video_id:
            page_video_ids.add(video_id)
    page_media = {
        video_id: media_by_id[video_id]
        for video_id in page_video_ids
        if video_id in media_by_id
    }
    if not page_media:
        return False

    def replace_embedded(match: re.Match[str]) -> str:
        tag = match.group(0)
        video_id = video_id_from_element(tag)
        media = media_by_id.get(video_id or "")
        if not video_id or not media:
            return tag
        return inline_player_markup(video_id, media, path.parent)

    def replace_anchor(match: re.Match[str]) -> str:
        tag = match.group(0)
        found = get_attribute(tag, "href")
        video_id = youtube_id_from_url(found[0]) if found else None
        media = media_by_id.get(video_id or "")
        if not video_id or not media:
            return tag
        video = media["video"]
        assert isinstance(video, Path)
        player = video.parent / "player.html"
        href = html.escape(relative_url(player, path.parent), quote=True)
        patched_tag = replace_attribute(tag, "href", href)
        # Avoid opening an offline player in a blank external tab unless explicitly needed.
        patched_tag = re.sub(r"(?is)\s+target\s*=\s*([\"'])_blank\1", "", patched_tag)
        return patched_tag

    patched = CSP_META_RE.sub("", text)
    patched = RUNTIME_SCRIPT_RE.sub("", patched)
    for pattern in (
        OFFLINE_PLAYER_BLOCK_RE,
        NOSCRIPT_RE,
        LITE_YOUTUBE_RE,
        YOUTUBE_PLACEHOLDER_BLOCK_RE,
        CUSTOM_YOUTUBE_BLOCK_RE,
        IFRAME_RE,
    ):
        patched = pattern.sub(replace_embedded, patched)
    patched = A_OPEN_RE.sub(replace_anchor, patched)

    # The original site's JavaScript may recreate online/lazy players after
    # load. Keep redirecting any such dynamic elements to local player pages.
    repair_script = runtime_repair_script(page_media, path.parent)
    body_close = re.search(r"(?is)</body\s*>", patched)
    if body_close:
        patched = patched[: body_close.start()] + repair_script + patched[body_close.start() :]
    else:
        patched += repair_script

    if patched == text:
        return False

    try:
        if backup:
            backup_path = path.with_name(path.name + ".pre-local-video.bak")
            if not backup_path.exists():
                backup_path.write_bytes(original_bytes)
        # Injected markup is ASCII, preserving untouched source bytes exactly.
        path.write_bytes(patched.encode("latin-1"))
        return True
    except OSError as exc:
        log(f"Warning: could not write {path}: {exc}")
        return False


def resolve_local_reference(value: str, page: Path, root: Path) -> Path | None:
    """Resolve an HTML local reference as the localhost preview server will."""
    cleaned = html.unescape(value).strip()
    parsed = urlsplit(cleaned)
    if parsed.scheme or parsed.netloc or cleaned.startswith(("#", "data:", "javascript:", "mailto:")):
        return None
    path_text = unquote(parsed.path)
    if not path_text:
        return None
    if path_text.startswith("/"):
        return (root / path_text.lstrip("/")).resolve()
    return (page.parent / path_text).resolve()


def audit_local_video_rewrite(
    root: Path,
    media_root: Path,
    media_by_id: dict[str, dict[str, object]],
) -> dict[str, object]:
    """Check that no YouTube iframe was left online and local players exist."""
    unresolved: list[str] = []
    missing_targets: list[str] = []

    for path in iter_files(root, HTML_EXTENSIONS):
        if media_root in path.parents or path.name.endswith(".pre-local-video.bak"):
            continue
        try:
            text = path.read_text(encoding="latin-1")
        except OSError:
            continue

        for match in IFRAME_RE.finditer(text):
            tag = match.group(0)
            found = get_attribute(tag, "src")
            src_value = found[0] if found else ""
            if youtube_id_from_url(src_value):
                unresolved.append(f"{path.relative_to(root)} -> {src_value}")
                continue

            marker = get_attribute(tag, "data-offline-player-relative")
            if marker:
                target = resolve_local_reference(marker[0], path, root)
                if target is not None and not target.is_file():
                    missing_targets.append(
                        f"{path.relative_to(root)} -> {marker[0]}"
                    )

    missing_generated: list[str] = []
    for video_id, media in sorted(media_by_id.items()):
        video = media.get("video")
        if not isinstance(video, Path):
            continue
        for name in ("embed.html", "player.html", video.name):
            candidate = video.parent / name
            if not candidate.is_file():
                missing_generated.append(str(candidate.relative_to(root)))

    return {
        "unresolved_youtube_iframes": unresolved,
        "missing_local_player_targets": missing_targets,
        "missing_generated_media_files": missing_generated,
        "ok": not (unresolved or missing_targets or missing_generated),
    }


def patch_siteone_export(
    config: PatchConfig,
    log: LogFn = console_log,
    progress: ProgressFn = console_progress,
    controller: ProcessController | None = None,
) -> int:
    root = resolve_siteone_export_root(config.root)
    if not root.is_dir():
        log(f"Error: SiteOne export directory does not exist: {root}")
        return 1

    html_count = count_html_files(root)
    if html_count == 0:
        log(f"Error: no HTML files were found under: {root}")
        return 1

    log(f"Using SiteOne export root: {root}")
    log(f"Found {html_count} HTML file(s).")
    media_root = root / config.media_dir
    media_root.mkdir(parents=True, exist_ok=True)

    video_ids = discover_video_ids(root, log)
    manifest_path = root / "offline-video-manifest.json"
    manifest_videos: dict[str, object] = {}
    if manifest_path.exists():
        try:
            old = json.loads(manifest_path.read_text(encoding="utf-8"))
            videos = old.get("videos", {}) if isinstance(old, dict) else {}
            if isinstance(videos, dict):
                manifest_videos = videos
                video_ids.update(str(key) for key in videos.keys() if valid_video_id(str(key)))
        except (OSError, json.JSONDecodeError):
            pass

    if config.existing_only:
        log("STRICT REUSE-ONLY MODE: yt-dlp is disabled; only existing local video files will be used.")

    if not video_ids:
        log("No individual YouTube video URLs or player IDs were found.")
        log(
            "For a new SiteOne crawl, keep 'Preserve embedded code' enabled. "
            "An older export may already have removed YouTube iframe markup."
        )
        return 0

    log(f"Found {len(video_ids)} unique YouTube video(s).")
    media_by_id: dict[str, dict[str, object]] = {}
    failures: dict[str, str] = {}
    subtitle_warnings: dict[str, str] = {}
    sorted_ids = sorted(video_ids)

    for index, video_id in enumerate(sorted_ids, start=1):
        if controller and controller.cancel_event.is_set():
            log("Cancelled.")
            return 130
        progress(index - 1, len(sorted_ids), f"Preparing {video_id}")
        existing_hint: Path | None = None
        manifest_entry = manifest_videos.get(video_id)
        if isinstance(manifest_entry, dict):
            manifest_video = manifest_entry.get("video")
            if isinstance(manifest_video, str) and manifest_video.strip():
                candidate = Path(manifest_video)
                existing_hint = candidate if candidate.is_absolute() else root / candidate

        media, error = download_video(
            video_id=video_id,
            media_root=media_root,
            max_height=config.max_height,
            sub_langs=config.sub_langs,
            auto_subtitles=config.auto_subtitles,
            cookies_from_browser=config.cookies_from_browser,
            recode_mp4=config.recode_mp4,
            extra_args=config.yt_dlp_args,
            log=log,
            controller=controller,
            existing_hint=existing_hint,
            allow_download=not config.existing_only,
        )
        if media:
            media_by_id[video_id] = media
            subtitle_warning = media.get("subtitle_warning")
            if isinstance(subtitle_warning, str) and subtitle_warning:
                subtitle_warnings[video_id] = subtitle_warning
        else:
            failures[video_id] = error or "unknown failure"
            log(f"Failed {video_id}: {failures[video_id]}")
        progress(index, len(sorted_ids), f"Processed {video_id}")

    changed: list[str] = []
    html_files = list(iter_files(root, HTML_EXTENSIONS))
    total_html = len(html_files)
    for index, path in enumerate(html_files, start=1):
        if controller and controller.cancel_event.is_set():
            log("Cancelled.")
            return 130
        if media_root in path.parents or path.name.endswith(".pre-local-video.bak"):
            continue
        if patch_html_file(path, media_by_id, config.backup, log):
            changed.append(str(path.relative_to(root)))
        if index == total_html or index % 25 == 0:
            progress(index, total_html, "Rewriting SiteOne HTML")

    audit = audit_local_video_rewrite(root, media_root, media_by_id)

    manifest = {
        "application": APP_NAME,
        "version": APP_VERSION,
        "source_exporter": "SiteOne Crawler",
        "generated_at": dt.datetime.now(dt.timezone.utc).isoformat(),
        "root": str(root),
        "videos": {
            video_id: {
                "status": "ok",
                "video": str(media["video"].relative_to(root)),
                "player": str((media["video"].parent / "player.html").relative_to(root)),
                "embed": str((media["video"].parent / "embed.html").relative_to(root)),
            }
            for video_id, media in sorted(media_by_id.items())
            if isinstance(media.get("video"), Path)
        },
        "failures": failures,
        "subtitle_warnings": subtitle_warnings,
        "changed_html": changed,
        "audit": audit,
    }
    manifest_path.write_text(json.dumps(manifest, indent=2), encoding="utf-8")

    log("")
    log(f"Patched {len(changed)} SiteOne HTML file(s).")
    log(f"Downloaded/already available videos: {len(media_by_id)}")
    if failures:
        log(f"Failed videos: {len(failures)}; see {manifest_path.name}")
    if audit["ok"]:
        log("Local-video audit: OK (no unresolved YouTube iframes or missing player files).")
    else:
        unresolved_count = len(audit["unresolved_youtube_iframes"])
        missing_count = (
            len(audit["missing_local_player_targets"])
            + len(audit["missing_generated_media_files"])
        )
        log(
            f"Local-video audit warning: {unresolved_count} unresolved YouTube iframe(s), "
            f"{missing_count} missing local player/media file(s). See the manifest audit section."
        )
    log(f"Manifest: {manifest_path}")
    return 2 if failures else 0


def build_siteone_command(
    config: CreateConfig,
    log: LogFn = console_log,
) -> list[str]:
    prefix = resolve_siteone_command(config.siteone_binary, log)
    help_text = probe_siteone_help(prefix, log)

    # --url and --offline-export-dir are the oldest, stable SiteOne export API.
    # Keep them even if a damaged/minimal help probe could not be read.
    command = prefix + [
        f"--url={config.url}",
        f"--offline-export-dir={config.output}",
    ]

    append_siteone_option(
        command,
        help_text,
        "--offline-export-remove-unwanted-code=0",
        log,
        "Compatibility: this SiteOne build does not expose embedded-code cleanup control; "
        "continuing without that newer option.",
    )
    append_siteone_option(
        command,
        help_text,
        "--allowed-domain-for-external-files=*",
        log,
        "Compatibility: this SiteOne build cannot explicitly allow third-party asset downloads.",
    )
    append_siteone_option(
        command,
        help_text,
        "--force-relative-urls",
        log,
        "Compatibility: URL normalization is unavailable in this SiteOne build; "
        "the offline exporter will use its native URL rewriting.",
    )
    append_siteone_option(
        command,
        help_text,
        "--ignore-store-file-error",
        log,
        "Compatibility: file-store error tolerance is unavailable in this SiteOne build.",
    )

    if config.use_browser:
        append_siteone_option(
            command,
            help_text,
            "--browser",
            log,
            "Compatibility: Chromium rendering was requested, but the crawler bundled in this "
            "AppImage does not support --browser. Continuing with SiteOne's normal HTTP crawl.",
        )
    if config.preserve_url_structure:
        append_siteone_option(
            command,
            help_text,
            "--offline-export-preserve-url-structure",
            log,
            "Compatibility: preserving the original directory-style URL structure is unavailable "
            "in this SiteOne build.",
        )
    if config.ignore_robots:
        append_siteone_option(
            command,
            help_text,
            "--ignore-robots-txt",
            log,
            "Compatibility: this SiteOne build does not support ignoring robots.txt.",
        )

    # User-supplied advanced flags remain untouched: they are explicit overrides.
    command += config.siteone_args
    return command


def create_siteone_export(
    config: CreateConfig,
    log: LogFn = console_log,
    progress: ProgressFn = console_progress,
    controller: ProcessController | None = None,
) -> int:
    if not re.match(r"(?i)^https?://", config.url.strip()):
        log("Error: enter a complete URL beginning with http:// or https://")
        return 1

    config.output = config.output.expanduser().resolve()
    config.output.mkdir(parents=True, exist_ok=True)
    log("Creating SiteOne offline export ...")
    progress(0, 1, "Running SiteOne Crawler")
    command = build_siteone_command(config, log)
    result = run_process(command, log, controller)
    if result == 130:
        log("Cancelled.")
        return 130
    if result != 0:
        log(f"SiteOne Crawler exited with status {result}.")
        if count_html_files(config.output, limit=1) == 0:
            return result
        log("A partial export exists, so local-video processing will continue.")

    progress(1, 1, "SiteOne export complete")
    patch_config = config.patch or PatchConfig(root=config.output)
    patch_config.root = config.output
    patch_result = patch_siteone_export(patch_config, log, progress, controller)
    return patch_result if patch_result else result


class RangeHTTPRequestHandler(SimpleHTTPRequestHandler):
    """SimpleHTTPRequestHandler with byte-range support for local video seeking."""

    _requested_range: tuple[int, int] | None = None

    def end_headers(self) -> None:
        self.send_header("Accept-Ranges", "bytes")
        super().end_headers()

    def send_head(self):  # type: ignore[no-untyped-def]
        self._requested_range = None
        range_header = self.headers.get("Range")
        if not range_header:
            return super().send_head()

        path = self.translate_path(self.path)
        if os.path.isdir(path):
            return super().send_head()

        try:
            source = open(path, "rb")
        except OSError:
            self.send_error(404, "File not found")
            return None

        try:
            stat = os.fstat(source.fileno())
            size = stat.st_size
            match = re.fullmatch(r"bytes=(\d*)-(\d*)", range_header.strip())
            if not match or size <= 0:
                source.close()
                self.send_error(416, "Requested Range Not Satisfiable")
                return None

            start_text, end_text = match.groups()
            if start_text:
                start = int(start_text)
                end = int(end_text) if end_text else size - 1
            elif end_text:
                suffix = int(end_text)
                if suffix <= 0:
                    raise ValueError
                start = max(0, size - suffix)
                end = size - 1
            else:
                raise ValueError

            if start >= size or start < 0 or end < start:
                raise ValueError
            end = min(end, size - 1)
        except (ValueError, OverflowError):
            source.close()
            self.send_response(416)
            self.send_header("Content-Range", f"bytes */{size}")
            self.send_header("Content-Length", "0")
            self.end_headers()
            return None

        self._requested_range = (start, end)
        self.send_response(206)
        self.send_header("Content-type", self.guess_type(path))
        self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
        self.send_header("Content-Length", str(end - start + 1))
        self.send_header("Last-Modified", self.date_time_string(stat.st_mtime))
        self.end_headers()
        return source

    def copyfile(self, source, outputfile) -> None:  # type: ignore[no-untyped-def]
        try:
            if self._requested_range is None:
                super().copyfile(source, outputfile)
                return

            start, end = self._requested_range
            source.seek(start)
            remaining = end - start + 1
            while remaining > 0:
                chunk = source.read(min(1024 * 1024, remaining))
                if not chunk:
                    break
                outputfile.write(chunk)
                remaining -= len(chunk)
        except (BrokenPipeError, ConnectionResetError):
            # Browsers routinely abandon a media range after buffering enough
            # data.  That is a normal client disconnect, not a preview error.
            return


def serve_directory(
    root: Path,
    bind: str = "127.0.0.1",
    port: int = DEFAULT_PORT,
    log: LogFn = console_log,
) -> int:
    root = resolve_siteone_export_root(root)
    if not root.is_dir():
        log(f"Error: directory does not exist: {root}")
        return 1

    class Handler(RangeHTTPRequestHandler):
        def __init__(self, *handler_args: object, **handler_kwargs: object) -> None:
            super().__init__(*handler_args, directory=str(root), **handler_kwargs)

        def log_message(self, format_string: str, *args: object) -> None:
            log(format_string % args)

    server = ThreadingHTTPServer((bind, port), Handler)
    log(f"Serving {root}")
    log(f"Open http://{bind}:{port}/")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        log("Stopped.")
    finally:
        server.server_close()
    return 0


def find_free_port(start: int = DEFAULT_PORT, attempts: int = 30) -> int:
    for port in range(start, start + attempts):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            try:
                sock.bind(("127.0.0.1", port))
                return port
            except OSError:
                continue
    raise RuntimeError("Could not find a free localhost port")


def launch_gui() -> int:
    try:
        import tkinter as tk
        from tkinter import filedialog, messagebox, scrolledtext, ttk
    except ImportError:
        print(
            "Tkinter is required for the GUI. On Arch/CachyOS install it with:\n"
            "  sudo pacman -S --needed tk\n",
            file=sys.stderr,
        )
        return 1

    class MirrorApp:
        def __init__(self, root: tk.Tk) -> None:
            self.root = root
            self.root.title(f"{APP_NAME} {APP_VERSION}")
            self.root.geometry("940x760")
            self.root.minsize(780, 650)

            self.events: queue.Queue[tuple[str, object]] = queue.Queue()
            self.controller: ProcessController | None = None
            self.worker: threading.Thread | None = None
            self.preview_server: ThreadingHTTPServer | None = None
            self.preview_thread: threading.Thread | None = None
            self.last_export_root: Path | None = None

            self.mode = tk.StringVar(value="patch")
            self.url = tk.StringVar()
            self.output_dir = tk.StringVar(value=str(Path.home() / "Websites" / "offline-site"))
            self.siteone_binary = tk.StringVar(value=find_siteone_binary())
            self.max_height = tk.StringVar(value="1080")
            self.subtitle_langs = tk.StringVar(value="en.*,ja.*")
            self.cookies_browser = tk.StringVar(value="None")
            self.use_browser = tk.BooleanVar(value=True)
            self.preserve_structure = tk.BooleanVar(value=False)
            self.ignore_robots = tk.BooleanVar(value=False)
            self.download_subtitles = tk.BooleanVar(value=True)
            self.recode_mp4 = tk.BooleanVar(value=False)
            self.backup = tk.BooleanVar(value=True)
            self.existing_only = tk.BooleanVar(value=True)
            self.siteone_extra = tk.StringVar()
            self.ytdlp_extra = tk.StringVar()
            self.status = tk.StringVar(value="Ready")

            self._build_ui(tk, ttk, filedialog, messagebox, scrolledtext)
            self._update_mode()
            self._refresh_dependency_status()
            self.root.after(100, self._poll_events)
            self.root.protocol("WM_DELETE_WINDOW", self._on_close)

        def _build_ui(self, tkmod, ttkmod, filedialog_mod, messagebox_mod, scrolledtext_mod) -> None:
            self.filedialog = filedialog_mod
            self.messagebox = messagebox_mod

            outer = ttkmod.Frame(self.root, padding=14)
            outer.pack(fill="both", expand=True)

            title = ttkmod.Label(outer, text=APP_NAME, font=("Sans", 17, "bold"))
            title.pack(anchor="w")
            ttkmod.Label(
                outer,
                text=(
                    "Create or patch a SiteOne offline export, download its YouTube videos, "
                    "and replace online players with local HTML5 video."
                ),
                wraplength=880,
            ).pack(anchor="w", pady=(2, 12))

            mode_frame = ttkmod.LabelFrame(outer, text="Workflow", padding=10)
            mode_frame.pack(fill="x")
            ttkmod.Radiobutton(
                mode_frame,
                text="Create a new SiteOne mirror from a URL",
                variable=self.mode,
                value="create",
                command=self._update_mode,
            ).grid(row=0, column=0, sticky="w", padx=(0, 25))
            ttkmod.Radiobutton(
                mode_frame,
                text="Patch an existing SiteOne mirror",
                variable=self.mode,
                value="patch",
                command=self._update_mode,
            ).grid(row=0, column=1, sticky="w")

            source = ttkmod.LabelFrame(outer, text="SiteOne source", padding=10)
            source.pack(fill="x", pady=(10, 0))
            source.columnconfigure(1, weight=1)

            ttkmod.Label(source, text="Website URL:").grid(row=0, column=0, sticky="w", pady=4)
            self.url_entry = ttkmod.Entry(source, textvariable=self.url)
            self.url_entry.grid(row=0, column=1, columnspan=2, sticky="ew", padx=(8, 0), pady=4)

            ttkmod.Label(source, text="Export folder:").grid(row=1, column=0, sticky="w", pady=4)
            ttkmod.Entry(source, textvariable=self.output_dir).grid(
                row=1, column=1, sticky="ew", padx=(8, 5), pady=4
            )
            ttkmod.Button(source, text="Browse…", command=self._browse_output).grid(
                row=1, column=2, pady=4
            )

            ttkmod.Label(source, text="SiteOne CLI or AppImage:").grid(row=2, column=0, sticky="w", pady=4)
            self.binary_entry = ttkmod.Entry(source, textvariable=self.siteone_binary)
            self.binary_entry.grid(row=2, column=1, sticky="ew", padx=(8, 5), pady=4)
            self.binary_button = ttkmod.Button(source, text="Browse…", command=self._browse_binary)
            self.binary_button.grid(row=2, column=2, pady=4)

            self.siteone_hint = ttkmod.Label(
                source,
                text=(
                    "Select either the native siteone-crawler CLI or the SiteOne .AppImage. "
                    "AppImages are automatically extracted; the bundled Swoole runtime and crawler.php are used directly, never the Electron GUI. "
                    "Existing mirrors do not require SiteOne."
                ),
                wraplength=820,
            )
            self.siteone_hint.grid(row=3, column=0, columnspan=3, sticky="w", pady=(5, 0))

            options = ttkmod.LabelFrame(outer, text="Mirror and video options", padding=10)
            options.pack(fill="x", pady=(10, 0))
            for column in range(4):
                options.columnconfigure(column, weight=1 if column in (1, 3) else 0)

            ttkmod.Label(options, text="Maximum video quality:").grid(row=0, column=0, sticky="w", pady=4)
            ttkmod.Combobox(
                options,
                textvariable=self.max_height,
                values=("360", "480", "720", "1080", "1440", "2160"),
                state="readonly",
                width=12,
            ).grid(row=0, column=1, sticky="w", padx=(8, 18), pady=4)

            ttkmod.Label(options, text="Browser cookies:").grid(row=0, column=2, sticky="w", pady=4)
            ttkmod.Combobox(
                options,
                textvariable=self.cookies_browser,
                values=("None", "firefox", "chrome", "chromium", "brave", "edge"),
                state="readonly",
                width=14,
            ).grid(row=0, column=3, sticky="w", padx=(8, 0), pady=4)

            ttkmod.Label(options, text="Subtitle languages:").grid(row=1, column=0, sticky="w", pady=4)
            self.subtitle_entry = ttkmod.Entry(options, textvariable=self.subtitle_langs)
            self.subtitle_entry.grid(row=1, column=1, sticky="ew", padx=(8, 18), pady=4)
            ttkmod.Checkbutton(
                options,
                text="Download subtitles",
                variable=self.download_subtitles,
                command=self._update_subtitle_state,
            ).grid(row=1, column=2, columnspan=2, sticky="w", pady=4)

            self.browser_check = ttkmod.Checkbutton(
                options,
                text="Render JavaScript pages in Chromium (when supported)",
                variable=self.use_browser,
            )
            self.browser_check.grid(row=2, column=0, columnspan=2, sticky="w", pady=4)
            self.structure_check = ttkmod.Checkbutton(
                options,
                text="Preserve original URL folder structure",
                variable=self.preserve_structure,
            )
            self.structure_check.grid(row=2, column=2, columnspan=2, sticky="w", pady=4)
            self.robots_check = ttkmod.Checkbutton(
                options,
                text="Ignore robots.txt",
                variable=self.ignore_robots,
            )
            self.robots_check.grid(row=3, column=0, columnspan=2, sticky="w", pady=4)
            ttkmod.Checkbutton(
                options,
                text="Force/recode video to MP4 (slower)",
                variable=self.recode_mp4,
            ).grid(row=3, column=2, columnspan=2, sticky="w", pady=4)
            ttkmod.Checkbutton(
                options,
                text="Back up changed HTML files",
                variable=self.backup,
            ).grid(row=4, column=0, columnspan=2, sticky="w", pady=4)
            self.existing_only_check = ttkmod.Checkbutton(
                options,
                text="HTML repair only — NEVER run yt-dlp (reuse existing videos)",
                variable=self.existing_only,
            )
            self.existing_only_check.grid(row=4, column=2, columnspan=2, sticky="w", pady=4)

            advanced = ttkmod.LabelFrame(outer, text="Advanced arguments (optional)", padding=10)
            advanced.pack(fill="x", pady=(10, 0))
            advanced.columnconfigure(1, weight=1)
            ttkmod.Label(advanced, text="Extra SiteOne args:").grid(row=0, column=0, sticky="w", pady=3)
            self.siteone_extra_entry = ttkmod.Entry(advanced, textvariable=self.siteone_extra)
            self.siteone_extra_entry.grid(row=0, column=1, sticky="ew", padx=(8, 0), pady=3)
            ttkmod.Label(advanced, text="Extra yt-dlp args:").grid(row=1, column=0, sticky="w", pady=3)
            ttkmod.Entry(advanced, textvariable=self.ytdlp_extra).grid(
                row=1, column=1, sticky="ew", padx=(8, 0), pady=3
            )

            dep_frame = ttkmod.Frame(outer)
            dep_frame.pack(fill="x", pady=(10, 4))
            self.dependency_label = ttkmod.Label(dep_frame, text="")
            self.dependency_label.pack(side="left")
            ttkmod.Button(dep_frame, text="Recheck", command=self._refresh_dependency_status).pack(side="right")

            buttons = ttkmod.Frame(outer)
            buttons.pack(fill="x", pady=(4, 8))
            self.start_button = ttkmod.Button(buttons, text="Start", command=self._start)
            self.start_button.pack(side="left")
            self.cancel_button = ttkmod.Button(buttons, text="Cancel", command=self._cancel, state="disabled")
            self.cancel_button.pack(side="left", padx=(8, 0))
            self.preview_button = ttkmod.Button(
                buttons, text="Open offline site (localhost)", command=self._open_preview, state="disabled"
            )
            self.preview_button.pack(side="left", padx=(18, 0))
            self.folder_button = ttkmod.Button(
                buttons, text="Open folder", command=self._open_folder, state="disabled"
            )
            self.folder_button.pack(side="left", padx=(8, 0))

            self.progressbar = ttkmod.Progressbar(outer, mode="determinate", maximum=100)
            self.progressbar.pack(fill="x", pady=(0, 4))
            ttkmod.Label(outer, textvariable=self.status).pack(anchor="w")

            self.log_box = scrolledtext_mod.ScrolledText(
                outer,
                height=15,
                wrap="word",
                font=("Monospace", 9),
                state="disabled",
            )
            self.log_box.pack(fill="both", expand=True, pady=(6, 0))

        def _update_subtitle_state(self) -> None:
            self.subtitle_entry.configure(state="normal" if self.download_subtitles.get() else "disabled")

        def _update_subtitle_controls(self) -> None:
            custom = self.subtitle_mode.get() == "Custom"
            self.subtitle_custom_entry.configure(state="normal" if custom else "disabled")

        def _subtitle_selection(self) -> tuple[str | None, bool]:
            mode = self.subtitle_mode.get()
            presets: dict[str, tuple[str | None, bool]] = {
                "All manual/original subtitles": ("all,-live_chat", False),
                "English": ("en-orig,en,-live_chat", True),
                "Japanese": ("ja,-live_chat", True),
                "English + Japanese": ("en-orig,en,ja,-live_chat", True),
                "All automatic translations (high risk)": ("all,-live_chat", True),
                "None": (None, False),
            }
            if mode == "Custom":
                value = self.subtitle_custom.get().strip()
                if not value:
                    raise ValueError("Enter a yt-dlp subtitle-language expression, or choose None.")
                return value, True
            return presets.get(mode, ("all,-live_chat", False))

        def _update_mode(self) -> None:
            creating = self.mode.get() == "create"
            if creating:
                self.existing_only.set(False)
                self.existing_only_check.configure(state="disabled")
            else:
                self.existing_only.set(True)
                self.existing_only_check.configure(state="normal")
            self.url_entry.configure(state="normal" if creating else "disabled")
            self.binary_entry.configure(state="normal" if creating else "disabled")
            self.binary_button.configure(state="normal" if creating else "disabled")
            self.browser_check.configure(state="normal" if creating else "disabled")
            self.structure_check.configure(state="normal" if creating else "disabled")
            self.robots_check.configure(state="normal" if creating else "disabled")
            self.siteone_extra_entry.configure(state="normal" if creating else "disabled")
            self.start_button.configure(
                text="Create mirror and localize videos" if creating else "Patch existing mirror"
            )

        def _browse_output(self) -> None:
            chosen = self.filedialog.askdirectory(initialdir=self.output_dir.get() or str(Path.home()))
            if chosen:
                self.output_dir.set(chosen)

        def _browse_binary(self) -> None:
            chosen = self.filedialog.askopenfilename(
                title="Select the SiteOne CLI executable or SiteOne AppImage",
                initialdir=str(Path(self.siteone_binary.get()).expanduser().parent)
                if "/" in self.siteone_binary.get()
                else str(Path.home()),
            )
            if chosen:
                self.siteone_binary.set(chosen)
                self._refresh_dependency_status()

        def _refresh_dependency_status(self) -> None:
            statuses = []
            statuses.append("yt-dlp ✓" if command_exists("yt-dlp") else "yt-dlp missing")
            statuses.append("ffmpeg ✓" if command_exists("ffmpeg") else "ffmpeg missing")
            if self.mode.get() == "create":
                if command_exists(self.siteone_binary.get()):
                    kind = "AppImage" if is_appimage(self.siteone_binary.get()) else "CLI"
                    statuses.append(f"SiteOne {kind} ✓")
                else:
                    statuses.append("SiteOne CLI/AppImage missing")
            try:
                import tkinter  # noqa: F401
                statuses.append("Tk ✓")
            except ImportError:
                statuses.append("Tk missing")
            self.dependency_label.configure(text="Dependencies: " + "  •  ".join(statuses))

        def _append_log(self, message: str) -> None:
            self.log_box.configure(state="normal")
            self.log_box.insert("end", message.rstrip() + "\n")
            self.log_box.see("end")
            self.log_box.configure(state="disabled")

        def _queue_log(self, message: str) -> None:
            self.events.put(("log", message))

        def _queue_progress(self, current: int, total: int, message: str) -> None:
            self.events.put(("progress", (current, total, message)))

        def _validate(self) -> tuple[CreateConfig | None, PatchConfig]:
            output = Path(self.output_dir.get()).expanduser()
            if not self.output_dir.get().strip():
                raise ValueError("Choose a SiteOne export folder.")
            try:
                max_height = int(self.max_height.get())
            except ValueError as exc:
                raise ValueError("Maximum video quality must be a number.") from exc

            cookies = self.cookies_browser.get()
            patch = PatchConfig(
                root=output,
                max_height=max_height,
                sub_langs=self._subtitle_langs_value(),
                cookies_from_browser=None if cookies == "None" else cookies,
                recode_mp4=self.recode_mp4.get(),
                backup=self.backup.get(),
                yt_dlp_args=shlex.split(self.ytdlp_extra.get()) if self.ytdlp_extra.get().strip() else [],
                existing_only=self.existing_only.get(),
            )

            if not patch.existing_only and not command_exists("yt-dlp"):
                raise ValueError("yt-dlp is missing. Install it before starting.")
            if not patch.existing_only and not command_exists("ffmpeg"):
                raise ValueError("ffmpeg is missing. Install it before starting.")

            create: CreateConfig | None = None
            if self.mode.get() == "create":
                url = self.url.get().strip()
                if not re.match(r"(?i)^https?://", url):
                    raise ValueError("Enter a complete website URL beginning with http:// or https://.")
                if not command_exists(self.siteone_binary.get()):
                    raise ValueError("The SiteOne CLI executable or AppImage could not be found.")
                create = CreateConfig(
                    url=url,
                    output=output,
                    siteone_binary=self.siteone_binary.get(),
                    use_browser=self.use_browser.get(),
                    preserve_url_structure=self.preserve_structure.get(),
                    ignore_robots=self.ignore_robots.get(),
                    siteone_args=shlex.split(self.siteone_extra.get()) if self.siteone_extra.get().strip() else [],
                    patch=patch,
                )
            elif not resolve_siteone_export_root(output).is_dir():
                raise ValueError("The selected SiteOne export folder does not exist.")
            return create, patch

        def _start(self) -> None:
            if self.worker and self.worker.is_alive():
                return
            try:
                create, patch = self._validate()
            except (ValueError, RuntimeError) as exc:
                self.messagebox.showerror(APP_NAME, str(exc))
                return

            output = Path(self.output_dir.get()).expanduser()
            if self.mode.get() == "create" and output.exists() and any(output.iterdir()):
                proceed = self.messagebox.askyesno(
                    APP_NAME,
                    "The export folder is not empty. SiteOne may update or overwrite files there. Continue?",
                )
                if not proceed:
                    return

            self.log_box.configure(state="normal")
            self.log_box.delete("1.0", "end")
            self.log_box.configure(state="disabled")
            self.progressbar["value"] = 0
            self.status.set("Starting…")
            self.start_button.configure(state="disabled")
            self.cancel_button.configure(state="normal")
            self.preview_button.configure(state="disabled")
            self.folder_button.configure(state="disabled")
            self.controller = ProcessController()

            def work() -> None:
                try:
                    if create:
                        result = create_siteone_export(
                            create,
                            log=self._queue_log,
                            progress=self._queue_progress,
                            controller=self.controller,
                        )
                        export_root = resolve_siteone_export_root(create.output)
                    else:
                        result = patch_siteone_export(
                            patch,
                            log=self._queue_log,
                            progress=self._queue_progress,
                            controller=self.controller,
                        )
                        export_root = resolve_siteone_export_root(patch.root)
                    self.events.put(("done", (result, export_root)))
                except Exception as exc:  # GUI boundary: preserve a useful traceback in the Activity log.
                    trace = traceback.format_exc().rstrip()
                    self._queue_log("Unexpected SiteVault error:\n" + trace)
                    self.events.put(("error", f"{type(exc).__name__}: {exc}\n\nThe full traceback was added to the Activity log."))

            self.worker = threading.Thread(target=work, daemon=True)
            self.worker.start()

        def _cancel(self) -> None:
            if self.controller:
                self.status.set("Cancelling…")
                self.controller.cancel()

        def _poll_events(self) -> None:
            try:
                while True:
                    kind, payload = self.events.get_nowait()
                    if kind == "log":
                        self._append_log(str(payload))
                    elif kind == "progress":
                        current, total, message = payload  # type: ignore[misc]
                        percentage = 0 if not total else max(0, min(100, current * 100 / total))
                        self.progressbar["value"] = percentage
                        self.status.set(str(message))
                    elif kind == "done":
                        result, export_root = payload  # type: ignore[misc]
                        self.start_button.configure(state="normal")
                        self.cancel_button.configure(state="disabled")
                        self.last_export_root = export_root
                        if export_root.is_dir():
                            self.preview_button.configure(state="normal")
                            self.folder_button.configure(state="normal")
                        if result == 0:
                            self.progressbar["value"] = 100
                            self.status.set("Complete")
                            self.messagebox.showinfo(APP_NAME, "The offline SiteOne mirror is ready.")
                        elif result == 2:
                            self.status.set("Complete with some video failures")
                            self.messagebox.showwarning(
                                APP_NAME,
                                "The mirror was patched, but some YouTube videos failed. Check the log and manifest.",
                            )
                        elif result == 130:
                            self.status.set("Cancelled")
                        else:
                            self.status.set(f"Stopped with error code {result}")
                    elif kind == "error":
                        self.start_button.configure(state="normal")
                        self.cancel_button.configure(state="disabled")
                        self.status.set("Error")
                        self._append_log(str(payload))
                        self.messagebox.showerror(APP_NAME, str(payload))
            except queue.Empty:
                pass
            self.root.after(100, self._poll_events)

        def _open_preview(self) -> None:
            root = self.last_export_root or resolve_siteone_export_root(
                Path(self.output_dir.get()).expanduser()
            )
            if not root.is_dir():
                self.messagebox.showerror(APP_NAME, "The export folder does not exist.")
                return

            if self.preview_server is None:
                port = find_free_port()

                class Handler(RangeHTTPRequestHandler):
                    def __init__(handler_self, *args: object, **kwargs: object) -> None:
                        super().__init__(*args, directory=str(root), **kwargs)

                    def log_message(handler_self, format_string: str, *args: object) -> None:
                        self.events.put(("log", "Preview: " + (format_string % args)))

                self.preview_server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
                self.preview_thread = threading.Thread(
                    target=self.preview_server.serve_forever,
                    daemon=True,
                )
                self.preview_thread.start()
                self.preview_url = f"http://127.0.0.1:{port}/"
                self._append_log(f"Preview server: {self.preview_url}")
            webbrowser.open(self.preview_url)

        def _open_folder(self) -> None:
            root = self.last_export_root or resolve_siteone_export_root(
                Path(self.output_dir.get()).expanduser()
            )
            if not root.is_dir():
                self.messagebox.showerror(APP_NAME, "The export folder does not exist.")
                return
            opener = shutil.which("xdg-open")
            if opener:
                subprocess.Popen([opener, str(root)])
            else:
                self.messagebox.showinfo(APP_NAME, str(root))

        def _on_close(self) -> None:
            if self.controller:
                self.controller.cancel()
            if self.preview_server:
                self.preview_server.shutdown()
                self.preview_server.server_close()
            self.root.destroy()

    root = tk.Tk()
    MirrorApp(root)
    root.mainloop()
    return 0


def add_patch_options(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--media-dir", default=DEFAULT_MEDIA_DIR)
    parser.add_argument("--max-height", type=int, default=1080)
    parser.add_argument("--sub-langs", default="all,-live_chat")
    parser.add_argument("--auto-subtitles", action="store_true", help="Also request automatically generated/translated captions")
    parser.add_argument("--no-subtitles", action="store_true")
    parser.add_argument("--cookies-from-browser")
    parser.add_argument("--recode-mp4", action="store_true")
    parser.add_argument("--no-backup", action="store_true")
    parser.add_argument("--yt-dlp-arg", action="append", default=[])
    parser.add_argument("--existing-only", action="store_true", help="Never invoke yt-dlp; reuse only existing local media")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=APP_NAME)
    parser.add_argument("--version", action="version", version=APP_VERSION)
    subparsers = parser.add_subparsers(dest="command")

    subparsers.add_parser("gui", help="Open the desktop GUI")

    patch = subparsers.add_parser("patch", help="Patch an existing SiteOne offline export")
    patch.add_argument("root")
    add_patch_options(patch)

    create = subparsers.add_parser("create", help="Create a SiteOne export and localize YouTube")
    create.add_argument("url")
    create.add_argument("output")
    create.add_argument("--siteone-binary", default=find_siteone_binary())
    create.add_argument("--no-browser", action="store_true")
    create.add_argument("--preserve-url-structure", action="store_true")
    create.add_argument("--ignore-robots", action="store_true")
    create.add_argument("--siteone-arg", action="append", default=[])
    add_patch_options(create)

    serve = subparsers.add_parser("serve", help="Serve an offline SiteOne export")
    serve.add_argument("root")
    serve.add_argument("--bind", default="127.0.0.1")
    serve.add_argument("--port", type=int, default=DEFAULT_PORT)
    return parser


def patch_config_from_args(args: argparse.Namespace, root: Path) -> PatchConfig:
    return PatchConfig(
        root=root,
        media_dir=args.media_dir,
        max_height=args.max_height,
        sub_langs=None if args.no_subtitles else args.sub_langs,
        cookies_from_browser=args.cookies_from_browser,
        recode_mp4=args.recode_mp4,
        backup=not args.no_backup,
        yt_dlp_args=args.yt_dlp_arg or [],
        existing_only=args.existing_only,
    )


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    # No arguments launches the GUI by design.
    if args.command in (None, "gui"):
        return launch_gui()

    try:
        if args.command == "patch":
            config = patch_config_from_args(args, Path(args.root))
            return patch_siteone_export(config)
        if args.command == "create":
            patch = patch_config_from_args(args, Path(args.output))
            config = CreateConfig(
                url=args.url,
                output=Path(args.output),
                siteone_binary=args.siteone_binary,
                use_browser=not args.no_browser,
                preserve_url_structure=args.preserve_url_structure,
                ignore_robots=args.ignore_robots,
                siteone_args=args.siteone_arg or [],
                patch=patch,
            )
            return create_siteone_export(config)
        if args.command == "serve":
            return serve_directory(Path(args.root), args.bind, args.port)
    except RuntimeError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1

    parser.error("Unknown command")
    return 2



# ---------------------------------------------------------------------------
# SiteVault 3.0 core: verified media cache, atomic downloads, direct players,
# weighted progress, safe one-hop external crawling, and refreshed GUI.
# ---------------------------------------------------------------------------

import configparser
import math
import platform
import uuid
from collections import deque
from urllib.parse import urlparse

SITEVAULT_MANIFEST = "sitevault-manifest.json"
LEGACY_MANIFEST = "offline-video-manifest.json"
EXTERNAL_MANIFEST = "sitevault-external-manifest.json"
PROJECT_MANIFEST = "sitevault-project.json"
EXTERNAL_ARCHIVE_DIR = "offline_external"
MIN_VIDEO_BYTES = 64 * 1024
PROGRESS_TOTAL = 1000

# Replace a complete WordPress YouTube figure before replacing a bare iframe.
YOUTUBE_FIGURE_RE = re.compile(
    r"(?is)<figure\b[^>]*>"
    r"(?:(?!<figure\b|</figure\s*>).)*"
    r"(?:youtube(?:-nocookie)?\.com|youtu\.be|_www\.youtube\.com|offline-youtube-player)"
    r"(?:(?!<figure\b|</figure\s*>).)*"
    r"</figure\s*>"
)
DIRECT_PLAYER_STYLE_RE = re.compile(
    r"(?is)<style\b[^>]*\bid\s*=\s*[\"']sitevault-player-style[\"'][^>]*>.*?</style\s*>"
)


def strip_ansi(value: str) -> str:
    return re.sub(r"\x1b\[[0-?]*[ -/]*[@-~]", "", value)


def format_seconds(seconds: float | int | None) -> str:
    if seconds is None or not math.isfinite(float(seconds)) or seconds < 0:
        return ""
    total = int(round(float(seconds)))
    hours, rem = divmod(total, 3600)
    minutes, secs = divmod(rem, 60)
    if hours:
        return f"{hours}h {minutes:02d}m"
    if minutes:
        return f"{minutes}m {secs:02d}s"
    return f"{secs}s"


def progress_payload(
    phase: str,
    detail: str = "",
    *,
    eta: float | None = None,
    indeterminate: bool = False,
) -> dict[str, object]:
    return {
        "phase": phase,
        "detail": detail,
        "eta": eta,
        "indeterminate": indeterminate,
    }


def console_progress(current: int | float, total: int | float, message: object) -> None:
    if isinstance(message, dict):
        phase = str(message.get("phase", "Working"))
        detail = str(message.get("detail", ""))
        eta = message.get("eta")
        suffix = f" — {detail}" if detail else ""
        eta_text = format_seconds(float(eta)) if isinstance(eta, (int, float)) else ""
        if eta_text:
            suffix += f" — ETA {eta_text}"
        if total:
            pct = max(0.0, min(100.0, float(current) * 100.0 / float(total)))
            console_log(f"[{pct:5.1f}%] {phase}{suffix}")
        else:
            console_log(f"{phase}{suffix}")
    else:
        if total:
            pct = max(0.0, min(100.0, float(current) * 100.0 / float(total)))
            console_log(f"[{pct:5.1f}%] {message}")
        else:
            console_log(str(message))


def emit_progress(
    progress: ProgressFn,
    overall: float,
    phase: str,
    detail: str = "",
    *,
    eta: float | None = None,
    indeterminate: bool = False,
) -> None:
    progress(
        max(0, min(PROGRESS_TOTAL, int(round(overall * PROGRESS_TOTAL)))),
        PROGRESS_TOTAL,
        progress_payload(phase, detail, eta=eta, indeterminate=indeterminate),
    )


def sha256_file(path: Path, controller: ProcessController | None = None) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while True:
            if controller and controller.cancel_event.is_set():
                raise InterruptedError("cancelled")
            chunk = handle.read(4 * 1024 * 1024)
            if not chunk:
                break
            digest.update(chunk)
    return digest.hexdigest()


def ffprobe_metadata(path: Path) -> tuple[dict[str, object] | None, str | None]:
    ffprobe = shutil.which("ffprobe")
    if not ffprobe:
        return None, "ffprobe is missing"
    command = [
        ffprobe,
        "-v",
        "error",
        "-show_entries",
        "format=duration,size,format_name:stream=index,codec_type,codec_name,width,height",
        "-of",
        "json",
        str(path),
    ]
    result = subprocess.run(command, capture_output=True, text=True, errors="replace")
    if result.returncode != 0:
        return None, (result.stderr.strip() or "ffprobe could not read the file")
    try:
        data = json.loads(result.stdout)
    except json.JSONDecodeError as exc:
        return None, f"invalid ffprobe output: {exc}"
    streams = data.get("streams", []) if isinstance(data, dict) else []
    video_streams = [s for s in streams if isinstance(s, dict) and s.get("codec_type") == "video"]
    if not video_streams:
        return None, "no video stream was found"
    fmt = data.get("format", {}) if isinstance(data, dict) else {}
    try:
        duration = float(fmt.get("duration", 0) or 0)
    except (TypeError, ValueError):
        duration = 0.0
    try:
        size = int(fmt.get("size", path.stat().st_size) or path.stat().st_size)
    except (TypeError, ValueError, OSError):
        size = path.stat().st_size
    if duration <= 0.25:
        return None, "video duration is missing or implausibly short"
    if size < MIN_VIDEO_BYTES:
        return None, "video file is implausibly small"
    primary = video_streams[0]
    audio_streams = [s for s in streams if isinstance(s, dict) and s.get("codec_type") == "audio"]
    metadata: dict[str, object] = {
        "duration": duration,
        "size": size,
        "format": fmt.get("format_name", ""),
        "video_codec": primary.get("codec_name", ""),
        "audio_codec": audio_streams[0].get("codec_name", "") if audio_streams else "",
        "width": primary.get("width", 0),
        "height": primary.get("height", 0),
    }
    return metadata, None


def quick_decode_check(path: Path) -> tuple[bool, str | None]:
    """Decode short samples from the beginning and end of an untrusted file."""
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        return False, "ffmpeg is missing"
    probes = [
        [ffmpeg, "-v", "error", "-xerror", "-i", str(path), "-t", "1.5", "-map", "0:v:0", "-f", "null", "-"],
        [ffmpeg, "-v", "error", "-xerror", "-sseof", "-2", "-i", str(path), "-t", "1.5", "-map", "0:v:0", "-f", "null", "-"],
    ]
    for command in probes:
        result = subprocess.run(command, capture_output=True, text=True, errors="replace")
        if result.returncode != 0:
            return False, result.stderr.strip() or "ffmpeg decode check failed"
    return True, None


def load_any_manifest(root: Path) -> dict[str, object]:
    for name in (SITEVAULT_MANIFEST, LEGACY_MANIFEST):
        path = root / name
        if not path.is_file():
            continue
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                return data
        except (OSError, json.JSONDecodeError):
            continue
    return {}


def manifest_video_entry(manifest: dict[str, object], video_id: str) -> dict[str, object]:
    videos = manifest.get("videos", {})
    if isinstance(videos, dict):
        entry = videos.get(video_id)
        if isinstance(entry, dict):
            return entry
    return {}


def resolve_manifest_video(root: Path, entry: dict[str, object]) -> Path | None:
    raw = entry.get("video")
    if not isinstance(raw, str) or not raw.strip():
        return None
    candidate = Path(raw)
    return candidate if candidate.is_absolute() else root / candidate


def verify_video_file(
    path: Path,
    entry: dict[str, object] | None,
    *,
    controller: ProcessController | None = None,
    deep_for_untrusted: bool = True,
) -> tuple[dict[str, object] | None, str | None]:
    try:
        if not path.is_file():
            return None, "file is missing"
        actual_size = path.stat().st_size
    except OSError as exc:
        return None, str(exc)
    if actual_size < MIN_VIDEO_BYTES:
        return None, "file is too small"

    entry = entry or {}
    expected_size = entry.get("size")
    expected_sha = entry.get("sha256")
    trusted = False
    if isinstance(expected_size, int) and expected_size > 0 and expected_size != actual_size:
        return None, f"size mismatch ({actual_size} != {expected_size})"
    if isinstance(expected_sha, str) and re.fullmatch(r"[0-9a-fA-F]{64}", expected_sha):
        try:
            actual_sha = sha256_file(path, controller)
        except InterruptedError:
            return None, "cancelled"
        if actual_sha.lower() != expected_sha.lower():
            return None, "SHA-256 mismatch"
        trusted = True
    else:
        actual_sha = ""

    metadata, error = ffprobe_metadata(path)
    if not metadata:
        return None, error or "ffprobe validation failed"
    if deep_for_untrusted and not trusted:
        okay, decode_error = quick_decode_check(path)
        if not okay:
            return None, decode_error or "decode validation failed"
    if not actual_sha:
        try:
            actual_sha = sha256_file(path, controller)
        except InterruptedError:
            return None, "cancelled"
    metadata["sha256"] = actual_sha
    metadata["size"] = actual_size
    return metadata, None


def media_type(path: Path) -> str:
    guessed, _ = mimetypes.guess_type(path.name)
    if guessed and guessed.startswith("video/"):
        return guessed
    return "video/mp4" if path.suffix.lower() in {".mp4", ".m4v"} else "video/webm"


def create_player_page(video_id: str, video_dir: Path, media: dict[str, object]) -> Path:
    info = load_info(video_dir, video_id)
    title = html.escape(str(info.get("title") or f"YouTube video {video_id}"))
    uploader = html.escape(str(info.get("uploader") or ""))
    video = media["video"]
    assert isinstance(video, Path)
    source = html.escape(video.name, quote=True)
    poster = media.get("poster")
    poster_attr = ""
    if isinstance(poster, Path):
        poster_attr = f' poster="{html.escape(poster.name, quote=True)}"'
    tracks = media.get("tracks")
    track_lines = ""
    if isinstance(tracks, list):
        track_lines = "\n".join(track_markup(track, video_dir) for track in tracks if isinstance(track, Path))
    original = f"https://www.youtube.com/watch?v={video_id}"
    document = f'''<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>{title}</title><style>
:root{{color-scheme:light dark}}*{{box-sizing:border-box}}body{{margin:0;background:Canvas;color:CanvasText;font:16px/1.45 system-ui,sans-serif}}
main{{width:min(1120px,96vw);margin:1.25rem auto 2rem}}video{{display:block;width:100%;max-height:80vh;background:#000;border-radius:12px}}
.meta{{margin-top:1rem}}a{{color:LinkText}}code{{font-size:.9em}}
</style></head><body><main>
<video controls preload="metadata" playsinline{poster_attr}><source src="{source}" type="{media_type(video)}">{track_lines}Your browser cannot play this local video.</video>
<div class="meta"><h1>{title}</h1>{f'<p>{uploader}</p>' if uploader else ''}<p>Archived YouTube ID: <code>{video_id}</code></p>
<p><a href="{original}">Original YouTube page</a></p></div></main></body></html>'''
    player = video_dir / "player.html"
    player.write_text(document, encoding="utf-8")
    # Remove obsolete iframe-only player from earlier builds.
    obsolete = video_dir / "embed.html"
    try:
        obsolete.unlink(missing_ok=True)
    except OSError:
        pass
    return player


def direct_player_markup(video_id: str, media: dict[str, object], page_dir: Path) -> str:
    video = media["video"]
    assert isinstance(video, Path)
    video_src = html.escape(relative_url(video, page_dir), quote=True)
    poster = media.get("poster")
    poster_attr = ""
    poster_data = ""
    if isinstance(poster, Path):
        poster_url = html.escape(relative_url(poster, page_dir), quote=True)
        poster_attr = f' poster="{poster_url}"'
        poster_data = f' data-poster-relative="{poster_url}"'
    tracks = media.get("tracks")
    track_lines = ""
    if isinstance(tracks, list):
        track_lines = "".join(track_markup(track, page_dir) for track in tracks if isinstance(track, Path))
    player = video.parent / "player.html"
    player_url = html.escape(relative_url(player, page_dir), quote=True)
    title = html.escape(str(media.get("title") or f"Offline YouTube video {video_id}"), quote=True)
    return (
        f'<figure class="offline-youtube-player" data-offline-youtube="1" data-youtube-id="{video_id}" '
        'style="display:block!important;width:100%!important;max-width:1100px!important;margin:1rem auto!important">'
        f'<video controls preload="metadata" playsinline title="{title}" '
        f'data-video-relative="{video_src}"{poster_data}{poster_attr} '
        'style="display:block!important;width:100%!important;aspect-ratio:16/9!important;max-height:80vh!important;'
        'object-fit:contain!important;background:#000!important;border:0!important">'
        f'<source src="{video_src}" type="{media_type(video)}">{track_lines}'
        'Your browser cannot play this local video.</video>'
        f'<figcaption style="margin-top:.35rem"><a href="{player_url}">Open video page</a></figcaption>'
        '</figure>'
    )


def sitevault_player_style() -> str:
    return '''<style id="sitevault-player-style">
.wp-block-embed__wrapper:has(> .offline-youtube-player)::before{display:none!important}
.wp-block-embed__wrapper:has(> .offline-youtube-player){position:static!important;min-height:0!important}
.offline-youtube-player video{max-width:100%!important}
</style>'''


def runtime_repair_script(media_by_id: dict[str, dict[str, object]], page_dir: Path) -> str:
    mapping: dict[str, dict[str, object]] = {}
    for video_id, media in media_by_id.items():
        video = media.get("video")
        if not isinstance(video, Path):
            continue
        item: dict[str, object] = {
            "video": relative_url(video, page_dir),
            "type": media_type(video),
            "player": relative_url(video.parent / "player.html", page_dir),
        }
        poster = media.get("poster")
        if isinstance(poster, Path):
            item["poster"] = relative_url(poster, page_dir)
        tracks: list[dict[str, str]] = []
        for track in media.get("tracks", []) if isinstance(media.get("tracks"), list) else []:
            if isinstance(track, Path):
                language = track.name[len("video.") : -len(".vtt")]
                tracks.append({"src": relative_url(track, page_dir), "lang": language})
        item["tracks"] = tracks
        mapping[video_id] = item
    data = json.dumps(mapping, ensure_ascii=True, separators=(",", ":"))
    return rf'''<script id="siteone-offline-youtube-runtime">
(function(){{"use strict";const M={data};
function id(v){{if(!v)return null;const s=String(v).replace(/\\\//g,"/");let m=s.match(/(?:youtu\.be\/|youtube(?:-nocookie)?\.com\/(?:embed|shorts|live|v)\/)([A-Za-z0-9_-]{{11}})(?=$|[./?&#])/i);if(m)return m[1];m=s.match(/[?&]v=([A-Za-z0-9_-]{{11}})/i);return m?m[1]:(M[s]?s:null)}}
function url(v){{try{{return new URL(v,window.location.href).href}}catch(_e){{return v}}}}
function find(el){{for(const a of ["src","href","data-src","data-lazy-src","data-url","data-video-url","data-embed-url","videoid","video-id","data-videoid","data-youtube-id","data-plyr-embed-id"]){{const x=id(el.getAttribute&&el.getAttribute(a));if(x&&M[x])return x}}return null}}
function make(x){{const d=M[x],f=document.createElement("figure"),v=document.createElement("video"),s=document.createElement("source"),c=document.createElement("figcaption"),a=document.createElement("a");f.className="offline-youtube-player";f.dataset.offlineYoutube="1";f.dataset.youtubeId=x;f.style.cssText="display:block!important;width:100%!important;max-width:1100px!important;margin:1rem auto!important";v.controls=true;v.preload="metadata";v.playsInline=true;v.style.cssText="display:block!important;width:100%!important;aspect-ratio:16/9!important;max-height:80vh!important;object-fit:contain!important;background:#000!important";s.src=url(d.video);s.type=d.type||"video/mp4";v.appendChild(s);if(d.poster)v.poster=url(d.poster);for(const t of d.tracks||[]){{const q=document.createElement("track");q.kind="subtitles";q.src=url(t.src);q.srclang=t.lang;q.label=t.lang;v.appendChild(q)}}a.href=url(d.player);a.textContent="Open video page";c.appendChild(a);f.append(v,c);return f}}
function repair(root){{const q="iframe,lite-youtube,[data-src],[data-lazy-src],[data-url],[data-video-url],[data-embed-url],[data-youtube-id],[data-videoid],[data-plyr-embed-id]",nodes=[];if(root&&root.nodeType===1&&root.matches&&root.matches(q))nodes.push(root);if(root&&root.querySelectorAll)nodes.push(...root.querySelectorAll(q));for(const el of nodes){{if(!el.isConnected||el.closest(".offline-youtube-player"))continue;const x=find(el);if(!x)continue;if(el.tagName==="A")el.href=url(M[x].player);else el.replaceWith(make(x))}}}}
function start(){{repair(document);new MutationObserver(rs=>{{for(const r of rs)for(const n of r.addedNodes)repair(n)}}).observe(document.documentElement,{{childList:true,subtree:true}})}}
if(document.readyState==="loading")document.addEventListener("DOMContentLoaded",start,{{once:true}});else start();
}})();</script>'''


def _count_open_tags(markup: str, tag: str) -> int:
    return len(re.findall(rf"(?is)<{re.escape(tag)}\b", markup))


def _visible_text_length(markup: str) -> int:
    cleaned = re.sub(r"(?is)<(?:script|style|noscript)\b[^>]*>.*?</(?:script|style|noscript)\s*>", " ", markup)
    cleaned = re.sub(r"(?is)<!--.*?-->", " ", cleaned)
    cleaned = re.sub(r"(?is)<[^>]+>", " ", cleaned)
    cleaned = html.unescape(cleaned)
    return len(re.sub(r"\s+", " ", cleaned).strip())


def _patch_preserves_page_structure(original: str, patched: str) -> tuple[bool, str]:
    # Localizing media must never delete unrelated document structure.
    # Headings and tables are especially useful sentinels because video replacement
    # should not remove them, even when the video is inside a figure or table cell.
    for tag in ("h1", "h2", "h3", "h4", "h5", "h6", "table", "article", "main"):
        before = _count_open_tags(original, tag)
        after = _count_open_tags(patched, tag)
        if after < before:
            return False, f"{tag} elements decreased from {before} to {after}"
    before_text = _visible_text_length(original)
    after_text = _visible_text_length(patched)
    if before_text >= 500 and after_text < before_text * 0.85:
        return False, f"visible text decreased from {before_text} to {after_text} characters"
    return True, ""


def patch_html_file(path: Path, media_by_id: dict[str, dict[str, object]], backup: bool, log: LogFn) -> bool:
    try:
        text, source_encoding, original_bytes = read_html_document(path)
    except OSError as exc:
        log(f"Warning: could not read {path}: {exc}")
        return False
    page_video_ids: set[str] = set()
    normalized = html.unescape(text).replace("\\/", "/").replace("\\u0026", "&")
    for match in YOUTUBE_URL_RE.finditer(normalized):
        video_id = youtube_id_from_url(match.group(0))
        if video_id:
            page_video_ids.add(video_id)
    for match in VIDEO_ID_HINT_RE.finditer(normalized):
        video_id = valid_video_id(match.group(1))
        if video_id:
            page_video_ids.add(video_id)
    for pattern in (YOUTUBE_FIGURE_RE, IFRAME_RE, A_OPEN_RE, LITE_YOUTUBE_RE, NOSCRIPT_RE, OFFLINE_PLAYER_BLOCK_RE):
        for match in pattern.finditer(text):
            video_id = video_id_from_element(match.group(0))
            if video_id:
                page_video_ids.add(video_id)
    page_media = {video_id: media_by_id[video_id] for video_id in page_video_ids if video_id in media_by_id}
    if not page_media:
        return False

    def replace_embedded(match: re.Match[str]) -> str:
        block = match.group(0)
        video_id = video_id_from_element(block)
        media = media_by_id.get(video_id or "")
        return direct_player_markup(video_id, media, path.parent) if video_id and media else block

    def replace_anchor(match: re.Match[str]) -> str:
        tag = match.group(0)
        found = get_attribute(tag, "href")
        video_id = youtube_id_from_url(found[0]) if found else None
        media = media_by_id.get(video_id or "")
        if not video_id or not media:
            return tag
        video = media.get("video")
        if not isinstance(video, Path):
            return tag
        href = html.escape(relative_url(video.parent / "player.html", path.parent), quote=True)
        patched_tag = replace_attribute(tag, "href", href)
        return re.sub(r"(?is)\s+target\s*=\s*([\"'])_blank\1", "", patched_tag)

    patched = CSP_META_RE.sub("", text)
    patched = RUNTIME_SCRIPT_RE.sub("", patched)
    patched = DIRECT_PLAYER_STYLE_RE.sub("", patched)
    # Whole figures first prevents WordPress's aspect-ratio wrapper from creating extra space.
    for pattern in (YOUTUBE_FIGURE_RE, OFFLINE_PLAYER_BLOCK_RE, NOSCRIPT_RE, LITE_YOUTUBE_RE, YOUTUBE_PLACEHOLDER_BLOCK_RE, CUSTOM_YOUTUBE_BLOCK_RE, IFRAME_RE):
        patched = pattern.sub(replace_embedded, patched)
    patched = A_OPEN_RE.sub(replace_anchor, patched)

    style = sitevault_player_style()
    head_close = re.search(r"(?is)</head\s*>", patched)
    if head_close:
        patched = patched[: head_close.start()] + style + patched[head_close.start() :]
    else:
        patched = style + patched
    repair = runtime_repair_script(page_media, path.parent)
    body_close = re.search(r"(?is)</body\s*>", patched)
    if body_close:
        patched = patched[: body_close.start()] + repair + patched[body_close.start() :]
    else:
        patched += repair
    safe, reason = _patch_preserves_page_structure(text, patched)
    if not safe:
        log(f"Safety stop: refused to rewrite {path} because {reason}.")
        return False
    if patched == text:
        return False
    try:
        if backup:
            backup_path = path.with_name(path.name + ".pre-sitevault.bak")
            if not backup_path.exists():
                backup_path.write_bytes(original_bytes)
        write_html_document(path, patched, source_encoding)
        return True
    except (OSError, UnicodeError) as exc:
        log(f"Warning: could not write {path}: {exc}")
        return False


def quarantine_invalid(path: Path, log: LogFn) -> None:
    if not path.exists():
        return
    stamp = dt.datetime.now().strftime("%Y%m%d-%H%M%S")
    destination = path.with_name(f"{path.stem}.invalid-{stamp}{path.suffix}")
    try:
        path.rename(destination)
        log(f"Moved invalid media aside: {destination.name}")
    except OSError as exc:
        log(f"Warning: could not quarantine {path}: {exc}")


def format_bytes(value: float | int | None) -> str:
    if value is None or value < 0:
        return ""
    number = float(value)
    for unit in ("B", "KiB", "MiB", "GiB", "TiB"):
        if number < 1024 or unit == "TiB":
            return f"{number:.0f} {unit}" if unit == "B" else f"{number:.1f} {unit}"
        number /= 1024
    return ""


def parse_yt_progress(line: str) -> dict[str, float | None] | None:
    if not line.startswith("__SITEVAULT_PROGRESS__|"):
        return None
    parts = line.split("|", 4)
    if len(parts) < 5:
        return None

    def number(value: str) -> float | None:
        try:
            parsed = float(value)
            return parsed if math.isfinite(parsed) else None
        except (TypeError, ValueError):
            return None

    downloaded = number(parts[1])
    total = number(parts[2])
    eta = number(parts[3])
    speed = number(parts[4])
    fraction = None
    if downloaded is not None and total and total > 0:
        fraction = max(0.0, min(1.0, downloaded / total))
    return {
        "downloaded": downloaded,
        "total": total,
        "eta": eta,
        "speed": speed,
        "fraction": fraction,
    }


class VideoEtaEstimator:
    """Stable byte-weighted progress/ETA across a sequence of downloads.

    yt-dlp's instantaneous ETA can jump sharply as formats change or network
    throughput fluctuates.  This estimator uses a rolling median throughput,
    learned typical video sizes, and a deliberately slow display filter.  The
    result appears a little later, but is much less erratic.
    """

    def __init__(self, total_items: int) -> None:
        self.total_items = max(1, total_items)
        self.index = 0
        self.completed_sizes: list[float] = []
        self.completed_durations: list[float] = []
        self.speed_samples: deque[tuple[float, float]] = deque(maxlen=120)
        self.byte_samples: deque[tuple[float, float]] = deque(maxlen=120)
        self.current_total: float | None = None
        self.current_downloaded = 0.0
        self.display_eta: float | None = None
        self.last_eta_update = 0.0
        self.monotonic_fraction = 0.0
        self.item_started = time.monotonic()

    @staticmethod
    def _median(values: Sequence[float]) -> float | None:
        clean = sorted(v for v in values if v > 0 and math.isfinite(v))
        if not clean:
            return None
        middle = len(clean) // 2
        return clean[middle] if len(clean) % 2 else (clean[middle - 1] + clean[middle]) / 2

    def start_item(self, index: int) -> None:
        self.index = index
        self.current_total = None
        self.current_downloaded = 0.0
        self.byte_samples.clear()
        self.item_started = time.monotonic()

    def _typical_size(self) -> float:
        known = list(self.completed_sizes)
        if self.current_total and self.current_total > 0:
            known.append(self.current_total)
        return self._median(known) or (180 * 1024 * 1024)

    def _typical_item_duration(self, estimated_size: float | None = None) -> float | None:
        """Return a robust expected wall-clock time for one video.

        This fallback is intentionally independent of yt-dlp's live speed/ETA
        fields.  Some yt-dlp/YouTube format combinations do not expose those
        fields consistently, which previously left the GUI stuck on
        "Calibrating…" even after many completed videos.
        """
        durations = [d for d in self.completed_durations if d > 0 and math.isfinite(d)]
        if len(durations) < 2:
            return None

        recent = durations[-12:]
        median_duration = self._median(recent)
        if median_duration is None:
            return None

        # Blend the median with a lightly trimmed mean. The median suppresses
        # outliers; the trimmed mean still reacts when the queue genuinely
        # becomes faster or slower.
        ordered = sorted(recent)
        trim = 1 if len(ordered) >= 6 else 0
        middle = ordered[trim:len(ordered) - trim] if trim else ordered
        trimmed_mean = sum(middle) / len(middle)
        time_based = median_duration * 0.72 + trimmed_mean * 0.28

        # When size history is available, add a conservative size-aware
        # estimate.  This keeps a large current file from being treated like a
        # typical short clip without letting one odd file dominate the ETA.
        pairs = [
            (size, duration)
            for size, duration in zip(self.completed_sizes, self.completed_durations)
            if size > 0 and duration > 0 and math.isfinite(size) and math.isfinite(duration)
        ]
        if estimated_size and estimated_size > 0 and len(pairs) >= 3:
            seconds_per_byte = self._median([duration / size for size, duration in pairs])
            if seconds_per_byte and seconds_per_byte > 0:
                size_based = estimated_size * seconds_per_byte
                lower = time_based * 0.45
                upper = time_based * 2.4
                size_based = min(max(size_based, lower), upper)
                return time_based * 0.58 + size_based * 0.42
        return time_based

    def update(self, data: dict[str, float | None]) -> tuple[float, float | None, str]:
        now = time.monotonic()
        downloaded = float(data.get("downloaded") or 0.0)
        total = data.get("total")
        speed = data.get("speed")
        if total and total > 0:
            self.current_total = float(total)
        self.current_downloaded = max(self.current_downloaded, downloaded)
        self.byte_samples.append((now, self.current_downloaded))
        if speed and speed > 0:
            self.speed_samples.append((now, float(speed)))

        # Add a measured rolling speed over a 35-second window.  Median
        # filtering handles short CDN bursts and temporary stalls better than
        # yt-dlp's raw per-update ETA.
        recent_bytes = [sample for sample in self.byte_samples if now - sample[0] <= 35]
        if len(recent_bytes) >= 2:
            dt_s = recent_bytes[-1][0] - recent_bytes[0][0]
            delta = recent_bytes[-1][1] - recent_bytes[0][1]
            if dt_s >= 2.0 and delta > 0:
                self.speed_samples.append((now, delta / dt_s))
        recent_speeds = [value for stamp, value in self.speed_samples if now - stamp <= 45]
        stable_speed = self._median(recent_speeds)

        typical_size = self._typical_size()
        current_size = self.current_total or typical_size
        remaining_items = max(0, self.total_items - self.index - 1)
        completed_bytes = sum(self.completed_sizes)
        estimated_total = completed_bytes + current_size + typical_size * remaining_items
        completed_work = completed_bytes + min(self.current_downloaded, current_size)
        raw_fraction = completed_work / estimated_total if estimated_total > 0 else 0.0
        self.monotonic_fraction = max(self.monotonic_fraction, min(0.999, raw_fraction))

        raw_eta: float | None = None
        if stable_speed and stable_speed > 1024:
            remaining_bytes = max(0.0, current_size - self.current_downloaded) + typical_size * remaining_items
            raw_eta = remaining_bytes / stable_speed
            # Account for per-video extraction/merge overhead learned so far.
            if self.completed_durations and self.completed_sizes:
                overheads = []
                median_speed = stable_speed
                for size, duration in zip(self.completed_sizes, self.completed_durations):
                    overheads.append(max(0.0, duration - size / median_speed))
                overhead = self._median(overheads) or 0.0
                raw_eta += overhead * remaining_items
        elif data.get("eta") is not None:
            typical_duration = self._typical_item_duration(typical_size) or 0.0
            raw_eta = float(data["eta"] or 0.0) + typical_duration * remaining_items

        # Guaranteed queue fallback: after two completed videos, estimate the
        # current item's remaining time plus the rest of the queue even when
        # yt-dlp supplies no usable live speed or ETA fields.
        using_history_fallback = False
        if raw_eta is None:
            expected_current = self._typical_item_duration(current_size)
            expected_future = self._typical_item_duration(typical_size)
            if expected_current is not None and expected_future is not None:
                elapsed_current = max(0.0, now - self.item_started)
                raw_eta = max(0.0, expected_current - elapsed_current) + expected_future * remaining_items
                using_history_fallback = True

        # Use a conservative EMA plus a slew limiter so the visible ETA cannot
        # whip around. Live byte/s data needs several samples; the completed-
        # video fallback is allowed as soon as two full items are available.
        enough_evidence = len(recent_speeds) >= 3 or (using_history_fallback and len(self.completed_durations) >= 2)
        if raw_eta is not None and raw_eta >= 0 and enough_evidence and now - self.item_started >= 2:
            if self.display_eta is None:
                self.display_eta = raw_eta
            elif now - self.last_eta_update >= 0.75:
                bounded = min(max(raw_eta, self.display_eta * 0.80), self.display_eta * 1.20)
                self.display_eta = self.display_eta * 0.86 + bounded * 0.14
            self.last_eta_update = now

        detail = f"{self.index + 1} of {self.total_items}"
        if self.current_total:
            detail += f" — {format_bytes(self.current_downloaded)} of {format_bytes(self.current_total)}"
        if stable_speed:
            detail += f" — {format_bytes(stable_speed)}/s"
        return self.monotonic_fraction, self.display_eta, detail

    def finish_item(self, size: float | int | None, elapsed: float) -> tuple[float, float | None]:
        if size and size > 0:
            self.completed_sizes.append(float(size))
        elif self.current_total and self.current_total > 0:
            self.completed_sizes.append(self.current_total)
        else:
            self.completed_sizes.append(self._typical_size())
        if elapsed > 0:
            self.completed_durations.append(elapsed)
        fraction = min(1.0, len(self.completed_sizes) / self.total_items)
        self.monotonic_fraction = max(self.monotonic_fraction, fraction)
        remaining_items = max(0, self.total_items - len(self.completed_sizes))
        if remaining_items == 0:
            self.display_eta = 0.0
        else:
            typical_duration = self._typical_item_duration(self._typical_size())
            if typical_duration is not None:
                queue_eta = typical_duration * remaining_items
                if self.display_eta is None:
                    self.display_eta = queue_eta
                else:
                    bounded = min(max(queue_eta, self.display_eta * 0.75), self.display_eta * 1.25)
                    self.display_eta = self.display_eta * 0.72 + bounded * 0.28
        return self.monotonic_fraction, self.display_eta


def run_ytdlp(
    command: Sequence[str],
    log: LogFn,
    controller: ProcessController | None,
    on_progress: Callable[[dict[str, float | None]], None] | None,
    log_path: Path,
) -> tuple[int, list[str]]:
    printable = " ".join(shlex.quote(str(part)) for part in command)
    log(f"$ {printable}")
    process = subprocess.Popen(
        [str(part) for part in command],
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        errors="replace",
        bufsize=1,
    )
    if controller:
        controller.register(process)
    recent: deque[str] = deque(maxlen=40)
    log_path.parent.mkdir(parents=True, exist_ok=True)
    try:
        assert process.stdout is not None
        with log_path.open("w", encoding="utf-8", errors="replace") as log_file:
            for raw in process.stdout:
                if controller and controller.cancel_event.is_set() and process.poll() is None:
                    process.terminate()
                line = raw.rstrip("\r\n")
                log_file.write(line + "\n")
                progress_data = parse_yt_progress(line)
                if progress_data is not None:
                    if on_progress:
                        on_progress(progress_data)
                    continue
                if line.startswith("__SITEVAULT_FILE__|"):
                    continue
                recent.append(line)
                log(line)
        return int(process.wait()), list(recent)
    finally:
        if controller:
            controller.unregister(process)



def _subtitle_state_path(video_dir: Path) -> Path:
    return video_dir / "sitevault-subtitles.json"


def _load_subtitle_state(video_dir: Path) -> dict[str, object]:
    path = _subtitle_state_path(video_dir)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError, TypeError):
        return {}


def _write_subtitle_state(video_dir: Path, data: dict[str, object]) -> None:
    try:
        _subtitle_state_path(video_dir).write_text(json.dumps(data, indent=2), encoding="utf-8")
    except OSError:
        pass


def _subtitle_pass_needed(video_dir: Path, sub_langs: str, auto_subtitles: bool, newly_downloaded: bool) -> bool:
    state = _load_subtitle_state(video_dir)
    if (
        state.get("expression") == sub_langs
        and bool(state.get("automatic")) == bool(auto_subtitles)
        and state.get("status") == "ok"
    ):
        return False
    # Respect subtitle files created by older SiteVault versions.  Do not make
    # a repair of a large mirror re-request captions for every valid video.
    if not newly_downloaded and locate_tracks(video_dir) and not state:
        return False
    return True


def download_subtitles_best_effort(
    video_id: str,
    video_dir: Path,
    sub_langs: str | None,
    auto_subtitles: bool,
    cookies_from_browser: str | None,
    extra_args: list[str],
    log: LogFn,
    controller: ProcessController | None,
    newly_downloaded: bool,
) -> str | None:
    if not sub_langs:
        return None
    if not _subtitle_pass_needed(video_dir, sub_langs, auto_subtitles, newly_downloaded):
        return None
    yt_dlp = shutil.which("yt-dlp")
    if not yt_dlp:
        return "yt-dlp is missing; subtitles were skipped"

    log(f"Downloading subtitles for {video_id} in a separate best-effort pass …")
    command = [
        yt_dlp,
        "--no-playlist",
        "--newline",
        "--skip-download",
        "--ignore-errors",
        "--retries", "3",
        "--sleep-subtitles", "2",
    ]
    if cookies_from_browser:
        command += ["--cookies-from-browser", cookies_from_browser]
    command += extra_args
    # Managed subtitle arguments are intentionally last.  This guarantees that
    # an optional subtitle failure can never prevent or replace the media file.
    command += [
        "--skip-download",
        "--ignore-errors",
        "--write-subs",
        "--write-auto-subs" if auto_subtitles else "--no-write-auto-subs",
        "--sub-langs", sub_langs,
        "--sub-format", "vtt",
        "--convert-subs", "vtt",
        "--output", str(video_dir / "video.%(ext)s"),
        f"https://www.youtube.com/watch?v={video_id}",
    ]
    result, recent = run_ytdlp(command, log, controller, None, video_dir / "subtitle-download.log")
    tracks = locate_tracks(video_dir)
    warning_line = next(
        (
            line for line in reversed(recent)
            if "Unable to download video subtitles" in line
            or "HTTP Error 429" in line
            or line.startswith("ERROR:")
        ),
        "",
    )
    warning: str | None = None
    if controller and controller.cancel_event.is_set():
        warning = "subtitle pass cancelled"
    elif result != 0:
        warning = warning_line or f"subtitle pass exited with status {result}"
    elif warning_line:
        warning = warning_line

    state: dict[str, object] = {
        "expression": sub_langs,
        "automatic": bool(auto_subtitles),
        "attempted_at": dt.datetime.now(dt.timezone.utc).isoformat(),
        "status": "warning" if warning else "ok",
        "tracks": [track.name for track in tracks],
    }
    if warning:
        state["warning"] = warning
        log(f"Subtitle warning for {video_id}: {warning}")
        log("The video itself is valid and remains localized; subtitle errors are non-fatal.")
    else:
        log(f"Subtitles ready for {video_id}: {len(tracks)} track(s).")
    _write_subtitle_state(video_dir, state)
    return warning


def _finish_media_record(
    video_id: str,
    video_dir: Path,
    media: dict[str, object],
    sub_langs: str | None,
    auto_subtitles: bool,
    cookies_from_browser: str | None,
    extra_args: list[str],
    log: LogFn,
    controller: ProcessController | None,
    newly_downloaded: bool,
) -> dict[str, object]:
    warning = download_subtitles_best_effort(
        video_id,
        video_dir,
        sub_langs,
        auto_subtitles,
        cookies_from_browser,
        extra_args,
        log,
        controller,
        newly_downloaded,
    )
    poster = locate_poster(video_dir)
    if poster:
        media["poster"] = poster
    tracks = locate_tracks(video_dir)
    if tracks:
        media["tracks"] = tracks
    info = load_info(video_dir, video_id)
    media["title"] = str(info.get("title") or "")
    media["uploader"] = str(info.get("uploader") or "")
    if warning:
        media["subtitle_warning"] = warning
    create_player_page(video_id, video_dir, media)
    return media


def download_video(
    video_id: str,
    media_root: Path,
    max_height: int,
    sub_langs: str | None,
    auto_subtitles: bool,
    cookies_from_browser: str | None,
    recode_mp4: bool,
    extra_args: list[str],
    log: LogFn,
    controller: ProcessController | None,
    existing_hint: Path | None = None,
    allow_download: bool = True,
    manifest_entry: dict[str, object] | None = None,
    on_progress: Callable[[dict[str, float | None]], None] | None = None,
) -> tuple[dict[str, object] | None, str | None]:
    del allow_download  # SiteVault always verifies and downloads only when needed.
    video_dir = media_root / video_id
    video_dir.mkdir(parents=True, exist_ok=True)
    candidates: list[Path] = []
    if existing_hint:
        candidates.append(existing_hint)
    located = locate_video(video_dir)
    if located and located not in candidates:
        candidates.append(located)
    for candidate in candidates:
        metadata, error = verify_video_file(candidate, manifest_entry, controller=controller)
        if metadata:
            log(f"Verified existing video {video_id}: {candidate.name}")
            media: dict[str, object] = {"video": candidate, **metadata}
            media = _finish_media_record(
                video_id, candidate.parent, media, sub_langs, auto_subtitles,
                cookies_from_browser, extra_args, log, controller, False,
            )
            if on_progress:
                on_progress({"fraction": 1.0, "downloaded": float(metadata.get("size", 0) or 0), "total": float(metadata.get("size", 0) or 0), "eta": 0.0, "speed": None})
            return media, None
        log(f"Existing video {video_id} failed verification: {error}")
        quarantine_invalid(candidate, log)

    yt_dlp = shutil.which("yt-dlp")
    if not yt_dlp:
        return None, "yt-dlp is missing"
    incoming = video_dir / f".incoming-{uuid.uuid4().hex[:10]}"
    incoming.mkdir(parents=True, exist_ok=True)
    format_selector = (
        f"bestvideo[height<={max_height}][ext=mp4][vcodec^=avc1]+bestaudio[ext=m4a]/"
        f"best[height<={max_height}][ext=mp4][vcodec^=avc1]/"
        f"bestvideo[height<={max_height}]+bestaudio/best[height<={max_height}]/best"
    )
    command = [
        yt_dlp,
        "--no-playlist",
        "--newline",
        "--part",
        "--continue",
        "--retries", "10",
        "--fragment-retries", "10",
        "--retry-sleep", "fragment:exp=1:20",
        "--write-info-json",
        "--write-thumbnail",
        "--convert-thumbnails", "jpg",
        "--format", format_selector,
        "--merge-output-format", "mp4",
        "--progress-template", "download:__SITEVAULT_PROGRESS__|%(progress.downloaded_bytes)s|%(progress.total_bytes_estimate)s|%(progress.eta)s|%(progress.speed)s",
        "--print", "after_move:__SITEVAULT_FILE__|%(filepath)s",
        "--output", str(incoming / "video.%(ext)s"),
    ]
    if cookies_from_browser:
        command += ["--cookies-from-browser", cookies_from_browser]
    if recode_mp4:
        command += ["--recode-video", "mp4"]
    command += extra_args
    # These flags are intentionally after user extras.  Media is always
    # downloaded first without optional subtitles, so a caption 429 can never
    # abort or invalidate the video download.
    command += [
        "--no-write-subs",
        "--no-write-auto-subs",
        f"https://www.youtube.com/watch?v={video_id}",
    ]
    log(f"Downloading missing or invalid video {video_id} …")
    result, recent = run_ytdlp(command, log, controller, on_progress, video_dir / "download.log")
    if result == 130 or (controller and controller.cancel_event.is_set()):
        shutil.rmtree(incoming, ignore_errors=True)
        return None, "cancelled"
    if result != 0:
        shutil.rmtree(incoming, ignore_errors=True)
        useful = next((line for line in reversed(recent) if "ERROR:" in line), "")
        return None, useful or f"yt-dlp exited with status {result}"
    downloaded = locate_video(incoming)
    if not downloaded:
        shutil.rmtree(incoming, ignore_errors=True)
        return None, "yt-dlp finished but produced no video file"
    metadata, error = verify_video_file(downloaded, None, controller=controller, deep_for_untrusted=True)
    if not metadata:
        shutil.rmtree(incoming, ignore_errors=True)
        return None, f"downloaded file failed validation: {error}"

    # Atomically promote only after validation. Existing good files are never overwritten mid-download.
    for old in video_dir.glob("video.*"):
        if old.parent == incoming or old.name.endswith(".part"):
            continue
        if old.is_file():
            try:
                old.unlink()
            except OSError:
                pass
    final_video = video_dir / f"video{downloaded.suffix.lower()}"
    os.replace(downloaded, final_video)
    for artifact in list(incoming.iterdir()):
        if artifact.is_file():
            target = video_dir / artifact.name
            try:
                os.replace(artifact, target)
            except OSError:
                shutil.copy2(artifact, target)
    shutil.rmtree(incoming, ignore_errors=True)

    media: dict[str, object] = {"video": final_video, **metadata}
    # Report media completion before starting the optional subtitle pass.
    if on_progress:
        on_progress({"fraction": 1.0, "downloaded": float(metadata.get("size", 0) or 0), "total": float(metadata.get("size", 0) or 0), "eta": 0.0, "speed": None})
    media = _finish_media_record(
        video_id, video_dir, media, sub_langs, auto_subtitles,
        cookies_from_browser, extra_args, log, controller, True,
    )
    return media, None

def audit_local_video_rewrite(root: Path, media_root: Path, media_by_id: dict[str, dict[str, object]]) -> dict[str, object]:
    unresolved: list[str] = []
    missing: list[str] = []
    remote_video_sources: list[str] = []
    for path in iter_files(root, HTML_EXTENSIONS):
        if media_root in path.parents or path.name.endswith((".pre-sitevault.bak", ".pre-local-video.bak")):
            continue
        try:
            text = path.read_text(encoding="latin-1")
        except OSError:
            continue
        for match in IFRAME_RE.finditer(text):
            found = get_attribute(match.group(0), "src")
            value = found[0] if found else ""
            if youtube_id_from_url(value):
                unresolved.append(f"{path.relative_to(root)} -> {value}")
        for video_match in re.finditer(r"(?is)<video\b[^>]*>.*?</video\s*>", text):
            block = video_match.group(0)
            for attr in re.finditer(r"(?is)\b(?:src|poster)\s*=\s*([\"'])(.*?)\1", block):
                value = attr.group(2)
                if re.match(r"(?i)^https?://", value):
                    remote_video_sources.append(f"{path.relative_to(root)} -> {value}")
                else:
                    target = resolve_local_reference(value, path, root)
                    if target is not None and not target.is_file():
                        missing.append(f"{path.relative_to(root)} -> {value}")
    for video_id, media in media_by_id.items():
        video = media.get("video")
        if not isinstance(video, Path):
            continue
        for candidate in (video, video.parent / "player.html"):
            if not candidate.is_file():
                missing.append(str(candidate.relative_to(root)))
    return {
        "ok": not (unresolved or missing or remote_video_sources),
        "unresolved_youtube_iframes": unresolved,
        "missing_local_media": missing,
        "remote_video_sources": remote_video_sources,
    }


def patch_siteone_export(
    config: PatchConfig,
    log: LogFn = console_log,
    progress: ProgressFn = console_progress,
    controller: ProcessController | None = None,
) -> int:
    root = resolve_siteone_export_root(config.root)
    if not root.is_dir():
        log(f"Error: SiteOne export directory does not exist: {root}")
        return 1
    html_files = [p for p in iter_files(root, HTML_EXTENSIONS) if "offline_media" not in p.parts]
    if not html_files:
        log(f"Error: no HTML files were found under: {root}")
        return 1
    emit_progress(progress, 0.45, "Finding media", "Scanning mirrored pages")
    media_root = root / config.media_dir
    media_root.mkdir(parents=True, exist_ok=True)
    video_ids = discover_video_ids(root, log)
    old_manifest = load_any_manifest(root)
    previous_video_ids: set[str] = set()
    if isinstance(old_manifest, dict):
        for section in ("videos", "failures"):
            values = old_manifest.get(section, {})
            if isinstance(values, dict):
                previous_video_ids.update(key for key in values if isinstance(key, str) and valid_video_id(key))
    external_video_ids: set[str] = set()
    external_root = root / EXTERNAL_ARCHIVE_DIR
    if external_root.is_dir():
        external_video_ids = discover_video_ids(external_root, lambda _message: None)
    newly_discovered = video_ids - previous_video_ids
    new_from_external = newly_discovered & external_video_ids
    if newly_discovered:
        detail = f"; {len(new_from_external)} came from newly archived external snapshots" if new_from_external else ""
        log(f"Discovered {len(newly_discovered)} video ID(s) not present in the previous manifest{detail}.")
    if external_video_ids:
        log(f"External snapshots currently reference {len(external_video_ids)} unique YouTube video(s).")
    if not video_ids:
        log("No individual YouTube video embeds or links were found.")
        return 0
    sorted_ids = sorted(video_ids)
    log(f"Found {len(sorted_ids)} unique YouTube video(s).")
    media_by_id: dict[str, dict[str, object]] = {}
    failures: dict[str, str] = {}
    subtitle_warnings: dict[str, str] = {}
    eta_estimator = VideoEtaEstimator(len(sorted_ids))

    for index, video_id in enumerate(sorted_ids):
        if controller and controller.cancel_event.is_set():
            return 130
        item_start = time.monotonic()
        eta_estimator.start_item(index)
        entry = manifest_video_entry(old_manifest, video_id)
        hint = resolve_manifest_video(root, entry)

        def item_progress(data: dict[str, float | None]) -> None:
            media_fraction, stable_eta, media_detail = eta_estimator.update(data)
            overall = 0.47 + media_fraction * 0.39
            emit_progress(
                progress,
                overall,
                "Localizing videos",
                f"{media_detail} — {video_id}",
                eta=stable_eta,
            )

        media, error = download_video(
            video_id,
            media_root,
            config.max_height,
            config.sub_langs,
            config.auto_subtitles,
            config.cookies_from_browser,
            config.recode_mp4,
            config.yt_dlp_args,
            log,
            controller,
            existing_hint=hint,
            manifest_entry=entry,
            on_progress=item_progress,
        )
        elapsed = time.monotonic() - item_start
        size = media.get("size") if media else None
        finished_fraction, stable_eta = eta_estimator.finish_item(size if isinstance(size, (int, float)) else None, elapsed)
        if media:
            media_by_id[video_id] = media
            subtitle_warning = media.get("subtitle_warning")
            if isinstance(subtitle_warning, str) and subtitle_warning:
                subtitle_warnings[video_id] = subtitle_warning
        else:
            failures[video_id] = error or "unknown failure"
            log(f"Failed {video_id}: {failures[video_id]}")
        emit_progress(
            progress,
            0.47 + finished_fraction * 0.39,
            "Localizing videos",
            f"{index + 1} of {len(sorted_ids)} complete",
            eta=stable_eta,
        )

    changed: list[str] = []
    total_html = len(html_files)
    for index, path in enumerate(html_files, start=1):
        if controller and controller.cancel_event.is_set():
            return 130
        if path.name.endswith((".pre-sitevault.bak", ".pre-local-video.bak")):
            continue
        if patch_html_file(path, media_by_id, config.backup, log):
            changed.append(str(path.relative_to(root)))
        emit_progress(progress, 0.86 + (index / max(1, total_html)) * 0.10, "Rewriting pages", f"{index} of {total_html}")

    emit_progress(progress, 0.97, "Verifying mirror", "Checking players and local files")
    audit = audit_local_video_rewrite(root, media_root, media_by_id)
    manifest = {
        "application": APP_NAME,
        "version": APP_VERSION,
        "generated_at": dt.datetime.now(dt.timezone.utc).isoformat(),
        "root": str(root),
        "videos": {},
        "failures": failures,
        "subtitle_warnings": subtitle_warnings,
        "changed_html": changed,
        "audit": audit,
    }
    videos_out = manifest["videos"]
    assert isinstance(videos_out, dict)
    for video_id, media in sorted(media_by_id.items()):
        video = media.get("video")
        if not isinstance(video, Path):
            continue
        videos_out[video_id] = {
            "status": "ok",
            "video": str(video.relative_to(root)),
            "player": str((video.parent / "player.html").relative_to(root)),
            "size": int(media.get("size", video.stat().st_size)),
            "sha256": str(media.get("sha256", "")),
            "duration": float(media.get("duration", 0.0)),
            "video_codec": str(media.get("video_codec", "")),
            "audio_codec": str(media.get("audio_codec", "")),
            "width": int(media.get("width", 0) or 0),
            "height": int(media.get("height", 0) or 0),
            "subtitle_tracks": [str(track.relative_to(root)) for track in media.get("tracks", []) if isinstance(track, Path)],
            "subtitle_warning": str(media.get("subtitle_warning", "")),
        }
    manifest_path = root / SITEVAULT_MANIFEST
    manifest_path.write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    # Keep the old filename as a compatibility copy for users/tools from 2.x.
    (root / LEGACY_MANIFEST).write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    emit_progress(progress, 0.96, "Finalizing mirror", f"{len(media_by_id)} videos ready; checking external snapshots", eta=None)
    log("")
    log(f"Patched {len(changed)} HTML file(s).")
    log(f"Verified/localized videos: {len(media_by_id)}")
    if failures:
        log(f"Video failures: {len(failures)}")
    if subtitle_warnings:
        log(f"Subtitle warnings (videos remain usable): {len(subtitle_warnings)}")
    log("Local-video audit: OK." if audit.get("ok") else "Local-video audit found unresolved items; see the manifest.")
    log(f"Manifest: {manifest_path}")
    return 2 if failures or subtitle_warnings or not audit.get("ok") else 0


def parse_siteone_fraction(line: str) -> float | None:
    clean = strip_ansi(line)
    match = re.search(r"(?<!\d)(100|\d{1,2})(?:\.\d+)?\s*%", clean)
    if match:
        value = float(match.group(0).replace("%", "").strip()) / 100.0
        return max(0.0, min(1.0, value))
    for pattern in (r"\b(\d+)\s*/\s*(\d+)\b", r"\bprocessed\s+(\d+)\s+of\s+(\d+)\b"):
        match = re.search(pattern, clean, re.I)
        if match and int(match.group(2)) > 0:
            return max(0.0, min(1.0, int(match.group(1)) / int(match.group(2))))
    return None


def run_siteone_process(
    command: Sequence[str],
    log: LogFn,
    progress: ProgressFn,
    controller: ProcessController | None,
    *,
    progress_base: float = 0.04,
    progress_span: float = 0.39,
    phase: str = "Mirroring website",
) -> int:
    printable = " ".join(shlex.quote(str(part)) for part in command)
    log(f"$ {printable}")
    process = subprocess.Popen(
        [str(part) for part in command],
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        errors="replace",
        bufsize=1,
    )
    if controller:
        controller.register(process)
    started = time.monotonic()
    observed = 0
    try:
        assert process.stdout is not None
        for raw in process.stdout:
            if controller and controller.cancel_event.is_set() and process.poll() is None:
                process.terminate()
            line = raw.rstrip()
            log(line)
            if re.search(r"https?://|\b(GET|HTML|CSS|JS|IMG)\b", strip_ansi(line), re.I):
                observed += 1
            fraction = parse_siteone_fraction(line)
            if fraction is not None:
                elapsed = time.monotonic() - started
                eta = elapsed * (1 - fraction) / fraction if fraction > 0.02 else None
                emit_progress(progress, progress_base + fraction * progress_span, phase, f"{observed} resources observed", eta=eta)
            elif observed % 20 == 0 and observed:
                emit_progress(progress, progress_base, phase, f"{observed} resources observed — estimating total", indeterminate=True)
        return int(process.wait())
    finally:
        if controller:
            controller.unregister(process)



def canonical_host(host: str | None) -> str:
    value = (host or "").lower().rstrip(".")
    return value[4:] if value.startswith("www.") else value


def canonical_external_url(raw: str, base_url: str) -> str | None:
    value = html.unescape(raw).strip()
    if not value or value.startswith(("#", "mailto:", "tel:", "javascript:", "data:")):
        return None
    absolute = urljoin(base_url, value)
    try:
        parsed = urlsplit(absolute)
    except ValueError:
        return None
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        return None
    return parsed._replace(fragment="").geturl()


def external_url_aliases(raw: str, base_url: str) -> list[str]:
    """Return stable lookup aliases for an external URL.

    SiteOne exports and websites often vary only by www, scheme, tracking query,
    or a trailing slash.  Treat those forms as the same archived destination so
    a successfully archived product page is not missed during HTML rewriting.
    """
    canonical = canonical_external_url(raw, base_url)
    if not canonical:
        return []
    parsed = urlsplit(canonical)
    host = canonical_host(parsed.hostname)
    if not host:
        return []
    port = parsed.port
    authority = host if not port or (parsed.scheme == "https" and port == 443) or (parsed.scheme == "http" and port == 80) else f"{host}:{port}"
    path = parsed.path or "/"
    paths = {path}
    if path != "/":
        paths.add(path.rstrip("/"))
        paths.add(path.rstrip("/") + "/")
    queries = {parsed.query, ""} if parsed.query else {""}
    aliases: list[str] = []
    for candidate_path in paths:
        for query in queries:
            suffix = f"?{query}" if query else ""
            aliases.append(f"https://{authority}{candidate_path}{suffix}")
            aliases.append(f"http://{authority}{candidate_path}{suffix}")
    aliases.append(canonical)
    return list(dict.fromkeys(aliases))


def external_mapping_lookup(mapping: dict[str, Path], raw: str, base_url: str) -> Path | None:
    for alias in external_url_aliases(raw, base_url):
        target = mapping.get(alias)
        if target and target.is_file():
            return target
    return None


def external_url_from_siteone_path(raw: str, base_url: str) -> str | None:
    """Recover an online URL from SiteOne's pseudo-local external paths.

    Example:
      ../../_rocknrescue.com/product/item/embed/index.jpg
    becomes:
      https://rocknrescue.com/product/item/embed/
    """
    value = html.unescape(raw).strip()
    if not value:
        return None
    direct = canonical_external_url(value, base_url)
    if direct and re.match(r"(?i)^https?://", value):
        return direct
    try:
        split = urlsplit(value)
    except ValueError:
        return None
    path = unquote(split.path).replace("\\", "/")
    segments = [segment for segment in path.split("/") if segment not in {"", ".", ".."}]
    host_index = None
    host = None
    for index, segment in enumerate(segments):
        match = re.fullmatch(r"_((?:www\.)?[A-Za-z0-9.-]+\.[A-Za-z]{2,})", segment)
        if match:
            host_index = index
            host = match.group(1)
            break
    if host_index is None or not host:
        return None
    remainder = segments[host_index + 1:]
    if remainder and re.fullmatch(r"(?i)index\.(?:html?|xhtml|shtml|jpe?g|png|gif|webp|svg)", remainder[-1]):
        remainder = remainder[:-1]
    online_path = "/" + "/".join(quote(part, safe="-._~!$&'()*+,;=:@") for part in remainder)
    if not remainder or value.split("#", 1)[0].rstrip().endswith("/") or "/embed/" in path.lower():
        if not online_path.endswith("/"):
            online_path += "/"
    return f"https://{host}{online_path}"


def iframe_external_url(element: str, base_url: str) -> str | None:
    opening = element[: element.find(">") + 1] if ">" in element else element
    online_attr = get_attribute(opening, "data-sitevault-online-src")
    if online_attr:
        return canonical_external_url(online_attr[0], base_url)
    src_attr = get_attribute(opening, "src")
    if not src_attr:
        return None
    raw = src_attr[0]
    direct = canonical_external_url(raw, base_url)
    if direct and re.match(r"(?i)^(?:https?:)?//", html.unescape(raw).strip()):
        return direct
    return external_url_from_siteone_path(raw, base_url)


def external_candidate_priority(url: str) -> int:
    parsed = urlsplit(url)
    host = canonical_host(parsed.hostname)
    path = (parsed.path or "/").lower()
    social_hosts = {
        "facebook.com", "instagram.com", "x.com", "twitter.com", "linkedin.com",
        "pinterest.com", "tiktok.com", "threads.net"
    }
    if host in social_hosts or any(host.endswith("." + item) for item in social_hosts):
        return 90
    if "/product/" in path or "/products/" in path or "/article/" in path or "/blog/" in path:
        return 10
    if path.rstrip("/"):
        return 20
    return 60


def external_url_identity(url: str) -> str:
    parsed = urlsplit(url)
    host = canonical_host(parsed.hostname)
    path = parsed.path or "/"
    if path != "/":
        path = path.rstrip("/")
    return f"{host}{path}" + (("?" + parsed.query) if parsed.query else "")


def _is_sitevault_managed_archive_path(root: Path, path: Path) -> bool:
    """Return True for SiteVault output trees that must never seed a new crawl.

    Repair runs operate inside the same mirror directory.  Older external
    archives and dated migration backups contain thousands of rewritten links;
    treating those generated links as fresh source links causes the external
    queue to grow exponentially on every repair.  Only the primary SiteOne
    mirror is a discovery source.
    """
    try:
        relative = path.relative_to(root)
    except ValueError:
        return False
    for part in relative.parts[:-1]:
        lowered = part.lower()
        if lowered == "offline_media":
            return True
        if lowered.startswith("offline_external"):
            return True
        if lowered.startswith(".sitevault-external-"):
            return True
    return False


def _normalize_discovered_external_url(url: str) -> str:
    """Collapse SiteOne-generated index filenames back to their online URL.

    SiteOne may emit sibling files such as ``index.174b41c4e6.html`` while
    resolving collisions.  Those are local export artifacts, not distinct
    online pages, and must not become new crawl seeds during repair.
    """
    try:
        parsed = urlsplit(url)
    except ValueError:
        return url
    path = parsed.path or "/"
    path = re.sub(r"(?i)/index(?:\.[0-9a-f]{8,64})?\.html?$", "/", path)
    return urlunsplit((parsed.scheme, parsed.netloc, path, parsed.query, ""))


def discover_external_page_links(root: Path, source_url: str, limit: int, log: LogFn) -> list[str]:
    """Discover useful direct external pages plus WordPress oEmbed endpoints.

    ``limit`` controls visible external links, not crawl depth.  Embedded-card
    endpoints are auxiliary resources and are added separately so product cards
    can work offline without consuming the user's visible-link allowance.
    """
    source_host = canonical_host(urlsplit(source_url).hostname)
    excluded_hosts = {"youtube.com", "youtu.be", "youtube-nocookie.com"}
    primary: dict[str, tuple[int, int]] = {}
    embeds: dict[str, int] = {}
    primary_identities: set[str] = set()
    embed_identities: set[str] = set()
    order = 0

    def acceptable(url: str | None) -> str | None:
        if not url:
            return None
        url = _normalize_discovered_external_url(url)
        host = canonical_host(urlsplit(url).hostname)
        if not host or host == source_host or host in excluded_hosts or host.endswith(".youtube.com"):
            return None
        return url

    skipped_managed = 0
    for path in iter_files(root, HTML_EXTENSIONS):
        if (
            _is_sitevault_managed_archive_path(root, path)
            or any(part.startswith(SINGLEFILE_STAGING_PREFIX) for part in path.parts)
            or path.name.endswith((".bak", ".pre-sitevault.bak"))
        ):
            skipped_managed += 1
            continue
        try:
            text = path.read_text(encoding="latin-1")
        except OSError:
            continue
        for match in A_OPEN_RE.finditer(text):
            tag = match.group(0)
            found_attr = get_attribute(tag, "data-sitevault-online") or get_attribute(tag, "href")
            url = acceptable(canonical_external_url(found_attr[0], source_url) if found_attr else None)
            if not url:
                continue
            identity = external_url_identity(url)
            if identity not in primary_identities:
                primary_identities.add(identity)
                primary[url] = (external_candidate_priority(url), order)
                order += 1
        for match in IFRAME_RE.finditer(text):
            element = match.group(0)
            opening = element[: element.find(">") + 1] if ">" in element else element
            classes = (get_attribute(opening, "class") or ("", None))[0].lower()
            url = acceptable(iframe_external_url(element, source_url))
            if not url:
                continue
            path_lower = (urlsplit(url).path or "").lower()
            if "wp-embedded-content" in classes or "/embed/" in path_lower:
                identity = external_url_identity(url)
                if identity not in embed_identities:
                    embed_identities.add(identity)
                    embeds[url] = order
                    order += 1

    if skipped_managed:
        log(
            f"External discovery ignored {skipped_managed} generated archive/backup HTML file(s); "
            "only the primary mirror supplied crawl seeds."
        )

    ordered_primary = sorted(primary, key=lambda item: (primary[item][0], primary[item][1]))
    if limit > 0:
        selected_primary = ordered_primary[:limit]
        if len(ordered_primary) > len(selected_primary):
            log(
                f"External-link archive limit reached ({limit} visible links); "
                f"{len(ordered_primary) - len(selected_primary)} lower-priority links stay online-only."
            )
    else:
        selected_primary = ordered_primary
        if len(selected_primary) > 100:
            log(
                f"Unlimited external-link mode selected: {len(selected_primary)} unique direct links "
                "will be archived. This can use substantial time, bandwidth, and disk space."
            )
    selected = list(selected_primary)
    embed_urls = [url for url in sorted(embeds, key=embeds.get) if url not in selected]
    if embed_urls:
        selected.extend(embed_urls)
        log(f"Added {len(embed_urls)} external embedded-card endpoint(s) for offline iframe playback.")
    return selected


def resolve_external_redirect(url: str, log: LogFn) -> str:
    """Resolve HTTP and small HTML/JavaScript redirects before capture.

    Some retired store domains return HTTP 200 with a tiny meta-refresh page
    instead of a Location header. Sending that wrapper to SiteOne repeatedly
    cannot discover the cross-domain destination, so resolve it here and make
    the final URL the actual capture seed while retaining the original URL as
    a manifest alias.
    """
    headers = {
        "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 Chrome/124 Safari/537.36",
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    }
    original = url
    current = url
    visited: set[str] = set()
    for _hop in range(6):
        identity = external_url_identity(current)
        if identity in visited:
            break
        visited.add(identity)
        request = urllib.request.Request(current, headers=headers, method="GET")
        try:
            with urllib.request.urlopen(request, timeout=18) as response:
                final = canonical_external_url(response.geturl() or current, current) or current
                body = response.read(65536)
                content_type = response.headers.get_content_type().lower()
                charset = response.headers.get_content_charset() or "utf-8"
        except urllib.error.HTTPError as exc:
            final = canonical_external_url(exc.geturl() or current, current) or current
            try:
                body = exc.read(65536)
            except OSError:
                body = b""
            content_type = (exc.headers.get_content_type().lower() if exc.headers else "text/html")
            charset = (exc.headers.get_content_charset() if exc.headers else None) or "utf-8"
        except (urllib.error.URLError, TimeoutError, ValueError, OSError):
            break
        if external_url_identity(final) != external_url_identity(current):
            current = final
            continue
        if content_type in {"text/html", "application/xhtml+xml"} or body.lstrip().startswith(b"<"):
            try:
                text = body.decode(charset, errors="replace")
            except LookupError:
                text = body.decode("utf-8", errors="replace")
            target = _meta_refresh_target(text)
            if not target:
                patterns = (
                    r"(?is)\b(?:window\.)?location(?:\.href)?\s*=\s*(['\"])(.*?)\1",
                    r"(?is)\b(?:window\.)?location\.(?:replace|assign)\s*\(\s*(['\"])(.*?)\1\s*\)",
                )
                for pattern in patterns:
                    match = re.search(pattern, text)
                    if match:
                        target = match.group(2).strip()
                        break
            redirected = canonical_external_url(target, current) if target else None
            if redirected and external_url_identity(redirected) != external_url_identity(current):
                current = redirected
                continue
        break
    if external_url_identity(current) != external_url_identity(original):
        log(f"External redirect resolved before capture: {original} -> {current}")
    return current


def external_target_dir(root: Path, url: str) -> Path:
    parsed = urlsplit(url)
    host = re.sub(r"[^A-Za-z0-9._-]+", "_", parsed.hostname or "external")
    slug = re.sub(r"[^A-Za-z0-9._-]+", "-", parsed.path.strip("/") or "index")[:70].strip("-") or "index"
    digest = hashlib.sha1(url.encode("utf-8")).hexdigest()[:10]
    return root / EXTERNAL_ARCHIVE_DIR / host / f"{slug}-{digest}"


def exact_page_include_regex(url: str) -> str:
    parsed = urlsplit(url)
    path = parsed.path or "/"
    escaped = re.escape(path)
    return f"#^{escaped.rstrip('/')}/?(?:\\?.*)?$#"


def choose_external_entry(export_dir: Path) -> Path | None:
    """Choose the actual archived HTML page, never an arbitrary asset."""
    root = resolve_siteone_export_root(export_dir)
    preferred = root / "index.html"
    if preferred.is_file() and file_looks_like_html(preferred):
        return preferred
    candidates = list(iter_html_documents(root))
    if not candidates:
        return None

    def candidate_key(path: Path) -> tuple[int, int, int, int, str]:
        rel = path.relative_to(root)
        name = path.name.lower()
        index_like = 0 if name.startswith("index.") or name == "index" else 1
        normal_html = 0 if path.suffix.lower() in HTML_EXTENSIONS else 1
        try:
            size_rank = -path.stat().st_size
        except OSError:
            size_rank = 0
        return index_like, len(rel.parts), normal_html, size_rank, str(rel)

    return sorted(candidates, key=candidate_key)[0]


def ensure_external_entry_html(entry: Path | None) -> Path | None:
    """Return an HTML-suffixed copy beside a mislabeled HTML entry file."""
    if not entry or not entry.is_file() or not file_looks_like_html(entry):
        return None
    if entry.suffix.lower() in HTML_EXTENSIONS:
        return entry
    normalized = entry.with_name(entry.name + ".sitevault.html")
    try:
        source_bytes = entry.read_bytes()
        if not normalized.is_file() or normalized.read_bytes() != source_bytes:
            normalized.write_bytes(source_bytes)
    except OSError:
        return None
    return normalized


def normalize_external_entry(entry: Path | None) -> Path | None:
    """Return a usable external entry while preserving direct documents.

    SiteOne occasionally stores HTML behind a misleading suffix; those files
    need an HTML-suffixed sibling so browsers render them as pages.  Genuine
    PDFs, images, and other directly downloaded documents must retain their
    original path and type.
    """
    if not entry or not entry.is_file():
        return None
    if file_looks_like_html(entry):
        return ensure_external_entry_html(entry)
    return entry


def external_archive_dir_for_entry(root: Path, entry: Path) -> Path:
    """Find the per-link archive job directory that contains an entry file."""
    archive_root = (root / EXTERNAL_ARCHIVE_DIR).resolve()
    try:
        rel = entry.resolve().relative_to(archive_root)
    except (OSError, ValueError):
        return entry.parent
    # Layout: offline_external/<host>/<url-slug-hash>/...
    if len(rel.parts) >= 2:
        return archive_root / rel.parts[0] / rel.parts[1]
    return entry.parent


def build_bounded_external_command(
    config: CreateConfig,
    prefix: Sequence[str],
    help_text: str,
    url: str,
    target: Path,
    log: LogFn,
) -> list[str]:
    command = [str(part) for part in prefix] + [f"--url={url}", f"--offline-export-dir={target}"]
    append_siteone_option(command, help_text, "--allowed-domain-for-external-files=*", log)
    # Needed when a short link or consent endpoint redirects to a different host.
    append_siteone_option(command, help_text, "--allowed-domain-for-crawling=*", log)
    append_siteone_option(command, help_text, f"--include-regex={exact_page_include_regex(url)}", log)
    append_siteone_option(command, help_text, "--regex-filtering-only-for-pages", log)
    append_siteone_option(command, help_text, "--offline-export-remove-unwanted-code=0", log)
    append_siteone_option(command, help_text, "--ignore-store-file-error", log)
    if siteone_option_supported(help_text, "--no-cache"):
        command.append("--no-cache")
    elif siteone_option_supported(help_text, "--http-cache-dir"):
        command.append("--http-cache-dir=off")
    if config.ignore_robots:
        append_siteone_option(command, help_text, "--ignore-robots-txt", log)
    if config.preserve_url_structure:
        append_siteone_option(command, help_text, "--offline-export-preserve-url-structure", log)
    if config.use_browser:
        append_siteone_option(
            command, help_text, "--browser", log,
            "Compatibility: JavaScript rendering is unavailable for this external snapshot."
        )
        # Newer SiteOne builds expose optional browser wait controls.  Add them
        # only when advertised; 1.0.8 will simply use its normal browser wait.
        if siteone_option_supported(help_text, "--browser-wait-until"):
            command.append("--browser-wait-until=networkidle")
        if siteone_option_supported(help_text, "--browser-wait-timeout"):
            command.append("--browser-wait-timeout=20")
    if siteone_option_supported(help_text, "--max-visited-urls"):
        command.append("--max-visited-urls=1200")
    # External snapshot jobs need the exporter, not SiteOne's SEO/security
    # analysis and report generation. Disabling those per-process features cuts
    # several seconds of startup/teardown overhead on SiteOne 1.0.8.
    append_siteone_option(command, help_text, "--analyzer-filter-regex=#(?!)#", log)
    append_siteone_option(command, help_text, "--output-html-report=", log)
    append_siteone_option(command, help_text, "--output-json-file=", log)
    append_siteone_option(command, help_text, "--output-text-file=", log)
    append_siteone_option(command, help_text, "--hide-progress-bar", log)
    append_siteone_option(command, help_text, "--no-color", log)
    append_siteone_option(command, help_text, "--console-width=140", log)
    command += config.siteone_args
    return command


def _external_entry_is_resource_artifact(entry: Path | None, requested_url: str = "") -> bool:
    """Reject crawler assets that were accidentally normalized into HTML pages.

    Older manifests sometimes pointed a human-facing article URL at a saved
    JavaScript widget such as ``bootstrap.js.sitevault.html``.  Those files can
    contain enough text to pass a generic HTML validator, but they are never a
    useful archived destination.
    """
    if entry is None:
        return False
    name = entry.name.lower()
    resource_suffix = re.search(
        r"\.(?:js|mjs|css|json|xml|map)(?:\.[0-9a-f]{6,})?\.sitevault\.html$",
        name,
    )
    if resource_suffix:
        return True
    rel = "/".join(part.lower() for part in entry.parts)
    if any(marker in rel for marker in (
        "/_js.", "/_css.", "/_json.", "/_xml.",
        "/messenger/bootstrap.js", "/smile-lite", "/pinit_main.js",
    )) and name.endswith((".html", ".sitevault.html")):
        return True
    if requested_url:
        requested_path = (urlsplit(requested_url).path or "/").lower()
        if not re.search(r"\.(?:js|mjs|css|json|xml|map)(?:$|[?#])", requested_path):
            return bool(resource_suffix)
    return False


def load_external_mapping(root: Path) -> dict[str, Path]:
    """Load only working external-page entries and repair stale manifests.

    Older SiteVault builds could point at a missing file or at HTML that SiteOne
    saved with a media suffix.  This loader resolves the archive directory,
    rediscovers the actual entry, and creates an HTML-suffixed copy when needed.
    """
    path = root / EXTERNAL_MANIFEST
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    pages = data.get("pages", {}) if isinstance(data, dict) else {}
    strategy = str(data.get("strategy", "")) if isinstance(data, dict) else ""
    mapping: dict[str, Path] = {}
    if not isinstance(pages, dict):
        return mapping
    manifest_changed = bool(isinstance(data, dict) and data.get("version") != APP_VERSION)
    for key, value in pages.items():
        if not isinstance(key, str) or not isinstance(value, dict):
            continue
        status = str(value.get("status", "")).lower()
        # A failed v4 capture may still leave a rejected HTML file on disk. It
        # must never be mapped to a different verified file merely because all
        # v4 snapshots share one output directory.
        if strategy == SINGLEFILE_STRATEGY and status != "ok":
            continue
        if status in {"failed", "error", "online-only", "unavailable"}:
            continue
        entry_value = value.get("entry")
        target: Path | None = None
        if isinstance(entry_value, str) and entry_value:
            candidate = root / entry_value
            if candidate.is_file():
                target = normalize_external_entry(candidate)
        if target is None and strategy != SINGLEFILE_STRATEGY:
            output_value = value.get("output")
            if isinstance(output_value, str) and output_value:
                output_dir = root / output_value
                candidate = choose_external_entry(output_dir) if output_dir.is_dir() else None
                target = normalize_external_entry(candidate)
        if target is None or not target.is_file():
            continue
        requested_for_check = str(value.get("requested_url") or key)
        if _external_entry_is_resource_artifact(target, requested_for_check):
            value["status"] = "online-only"
            value["quality"] = {
                "ok": False,
                "reason": "captured output is a script/resource artifact, not the requested page",
                "size": target.stat().st_size if target.is_file() else 0,
            }
            manifest_changed = True
            continue
        normalized_rel = str(target.relative_to(root))
        if value.get("entry") != normalized_rel:
            value["entry"] = normalized_rel
            manifest_changed = True
        mapping[key] = target
        requested = value.get("requested_url")
        resolved = value.get("resolved_url")
        if isinstance(requested, str):
            mapping[requested] = target
        if isinstance(resolved, str):
            mapping[resolved] = target
    if manifest_changed:
        try:
            if isinstance(data, dict):
                data["version"] = APP_VERSION
            path.write_text(json.dumps(data, indent=2), encoding="utf-8")
        except OSError:
            pass
    return mapping


def _path_inside(path: Path, root: Path) -> bool:
    try:
        path.resolve().relative_to(root.resolve())
        return True
    except (OSError, ValueError):
        return False


def resolve_local_href(page: Path, root: Path, raw_href: str) -> tuple[Path, str, str] | None:
    value = html.unescape(raw_href).strip()
    if not value or value.startswith(("#", "mailto:", "tel:", "javascript:", "data:")):
        return None
    split = urlsplit(value)
    if split.scheme or split.netloc:
        return None
    raw_path = unquote(split.path)
    if not raw_path:
        return None
    candidate = (root / raw_path.lstrip("/")) if raw_path.startswith("/") else (page.parent / raw_path)
    try:
        candidate = candidate.resolve()
    except OSError:
        return None
    if not _path_inside(candidate, root):
        return None
    if candidate.is_dir():
        candidate = candidate / "index.html"
    elif not candidate.exists() and candidate.suffix == "":
        possible = candidate / "index.html"
        if possible.exists():
            candidate = possible
    if not candidate.exists():
        return None
    return candidate, split.query, split.fragment


def online_url_for_local(target: Path, root: Path, source_url: str, query: str = "", fragment: str = "") -> str:
    rel = target.resolve().relative_to(root.resolve())
    parts = list(rel.parts)
    if parts and parts[-1].lower() == "index.html":
        parts = parts[:-1]
        path = "/" + "/".join(quote(part) for part in parts)
        if not path.endswith("/"):
            path += "/"
    else:
        path = "/" + "/".join(quote(part) for part in parts)
    origin = urlsplit(source_url)
    base = f"{origin.scheme}://{origin.netloc}"
    result = base + path
    if query:
        result += "?" + query
    if fragment:
        result += "#" + fragment
    return result


def link_runtime_markup(default_mode: str, source_url: str) -> str:
    mode = default_mode if default_mode in {"local", "ask", "online"} else "local"
    project_key = hashlib.sha1(source_url.encode("utf-8")).hexdigest()[:12]
    return f"""
<style id="sitevault-link-style">
#sitevault-link-tool{{position:fixed;right:14px;bottom:14px;z-index:2147483000;font:13px/1.2 system-ui,sans-serif}}
#sitevault-link-tool button{{border:1px solid color-mix(in srgb,currentColor 24%,transparent);border-radius:999px;padding:8px 12px;background:Canvas;color:CanvasText;box-shadow:0 4px 20px #0005;cursor:pointer}}
#sitevault-link-panel,#sitevault-link-menu{{position:fixed;z-index:2147483001;min-width:210px;padding:8px;border:1px solid color-mix(in srgb,currentColor 24%,transparent);border-radius:10px;background:Canvas;color:CanvasText;box-shadow:0 8px 32px #0007;font:13px/1.3 system-ui,sans-serif}}
#sitevault-link-panel button,#sitevault-link-menu button{{display:block;width:100%;padding:8px 10px;border:0;border-radius:7px;background:transparent;color:inherit;text-align:left;cursor:pointer}}
#sitevault-link-panel button:hover,#sitevault-link-menu button:hover{{background:color-mix(in srgb,Highlight 18%,transparent)}}
a[data-sitevault-local][data-sitevault-online]{{text-decoration-style:dotted}}
a[data-sitevault-status="online-only"]{{text-decoration-style:dashed}}
</style>
<script id="sitevault-link-runtime">(function(){{
const KEY='sitevault-link-mode-{project_key}',CFG=KEY+':default',DEF={json.dumps(mode)};let panel=null,menu=null,mem=DEF;
function get(k){{try{{return localStorage.getItem(k)}}catch(_e){{return k===KEY?mem:null}}}}function put(k,v){{try{{localStorage.setItem(k,v)}}catch(_e){{if(k===KEY)mem=v}}}}
if(get(CFG)!==DEF){{put(KEY,DEF);put(CFG,DEF)}}
function mode(){{return get(KEY)||mem||DEF}}function preferred(a){{return a.dataset.sitevaultKind==='internal'?'local':mode()}}function label(m){{return m==='online'?'Online originals':m==='ask'?'Ask each time':'Offline copies'}}
function close(){{if(panel){{panel.remove();panel=null}}if(menu){{menu.remove();menu=null}}}}
function go(url,newTab){{if(newTab)window.open(url,'_blank','noopener');else location.href=url}}
function choice(a,x,y){{close();menu=document.createElement('div');menu.id='sitevault-link-menu';menu.innerHTML='<button data-v="local">Open offline copy</button><button data-v="online">Open original online</button><button data-v="copy">Copy original URL</button>';document.body.appendChild(menu);menu.style.left=Math.min(x,innerWidth-menu.offsetWidth-8)+'px';menu.style.top=Math.min(y,innerHeight-menu.offsetHeight-8)+'px';menu.onclick=function(e){{const v=e.target&&e.target.dataset.v;if(!v)return;if(v==='copy')navigator.clipboard&&navigator.clipboard.writeText(a.dataset.sitevaultOnline);else go(v==='local'?a.dataset.sitevaultLocal:a.dataset.sitevaultOnline,true);close()}}}}
function install(){{if(document.getElementById('sitevault-link-tool'))return;const box=document.createElement('div');box.id='sitevault-link-tool';const b=document.createElement('button');function sync(){{b.textContent='External links: '+label(mode())}}sync();b.onclick=function(e){{e.stopPropagation();close();panel=document.createElement('div');panel.id='sitevault-link-panel';panel.style.right='14px';panel.style.bottom='54px';panel.innerHTML='<button data-m="local">Prefer offline copies</button><button data-m="ask">Ask each time</button><button data-m="online">Prefer original online</button>';document.body.appendChild(panel);panel.onclick=function(ev){{const m=ev.target&&ev.target.dataset.m;if(!m)return;put(KEY,m);sync();close()}}}};box.appendChild(b);document.body.appendChild(box)}}
document.addEventListener('click',function(e){{const a=e.target.closest&&e.target.closest('a[data-sitevault-local][data-sitevault-online]');if(!a)return;const m=preferred(a);if(m==='ask'&&!e.metaKey&&!e.ctrlKey&&!e.shiftKey&&!e.altKey){{e.preventDefault();choice(a,e.clientX||innerWidth/2,e.clientY||innerHeight/2);return}}const u=m==='online'?a.dataset.sitevaultOnline:a.dataset.sitevaultLocal;if(u){{e.preventDefault();go(u,e.metaKey||e.ctrlKey||e.shiftKey||a.target==='_blank')}}}},true);
document.addEventListener('contextmenu',function(e){{const a=e.target.closest&&e.target.closest('a[data-sitevault-local][data-sitevault-online]');if(!a)return;e.preventDefault();choice(a,e.clientX,e.clientY)}},true);
document.addEventListener('click',function(e){{if(panel&&!panel.contains(e.target))close()}},false);if(document.readyState==='loading')document.addEventListener('DOMContentLoaded',install);else install();
}})();</script>\n"""


LINK_STYLE_RE = re.compile(r"(?is)<style\b[^>]*\bid\s*=\s*[\"']sitevault-link-style[\"'][^>]*>.*?</style\s*>")
LINK_RUNTIME_RE = re.compile(r"(?is)<script\b[^>]*\bid\s*=\s*[\"']sitevault-link-runtime[\"'][^>]*>.*?</script\s*>")


def decorate_site_links(root: Path, source_url: str, mapping: dict[str, Path], default_mode: str, backup: bool, log: LogFn, *, primary_only: bool = False) -> list[str]:
    """Add reliable local/original choices to links in the primary mirror.

    External snapshots themselves stay terminal and do not receive the global
    dual-link runtime.  Stale attributes from earlier releases are rebuilt from
    the preserved online URL, so a previously broken local path cannot survive
    a repair run.
    """
    source_host = canonical_host(urlsplit(source_url).hostname)
    canonical_mapping: dict[str, Path] = {}
    reverse_mapping: dict[Path, str] = {}
    for online, target in mapping.items():
        target = normalize_external_entry(target)
        if not target or not target.is_file():
            continue
        canonical = canonical_external_url(online, source_url)
        if canonical:
            for alias in external_url_aliases(canonical, source_url):
                canonical_mapping[alias] = target
            try:
                reverse_mapping.setdefault(target.resolve(), canonical)
            except OSError:
                pass

    def clear_dual_attributes(tag: str) -> str:
        cleaned = remove_attribute(tag, "data-sitevault-local")
        cleaned = remove_attribute(cleaned, "data-sitevault-online")
        cleaned = remove_attribute(cleaned, "data-sitevault-kind")
        cleaned = remove_attribute(cleaned, "data-sitevault-status")
        return cleaned

    def online_only_tag(tag: str, absolute: str) -> str:
        patched = set_attribute(tag, "href", absolute)
        patched = set_attribute(patched, "data-sitevault-status", "online-only")
        note = "SiteVault: no verified offline copy is available; this opens the original online page."
        title = get_attribute(patched, "title")
        if not title or not title[0].strip() or "SiteVault:" in title[0]:
            return set_attribute(patched, "title", note)
        return set_attribute(patched, "title", title[0].strip() + " - " + note)

    changed: list[str] = []
    for path in iter_html_documents(root):
        if "offline_media" in path.parts or path.name.endswith((".bak", ".pre-sitevault.bak")):
            continue
        if primary_only and _is_sitevault_managed_archive_path(root, path):
            continue
        in_external_archive = EXTERNAL_ARCHIVE_DIR in path.parts
        try:
            original, source_encoding, original_bytes = read_html_document(path)
        except OSError:
            continue
        text = LINK_STYLE_RE.sub("", original)
        text = LINK_RUNTIME_RE.sub("", text)

        if in_external_archive:
            # Older versions injected the main-mirror chooser into snapshots,
            # allowing links inside a supposedly terminal page to navigate to
            # another local archive.  Remove that runtime and stale dual-link
            # metadata; make_external_snapshot_terminal owns these pages.
            text = A_OPEN_RE.sub(lambda m: clear_dual_attributes(m.group(0)), text)
            if text != original:
                try:
                    write_html_document(path, text, source_encoding)
                    changed.append(str(path.relative_to(root)))
                except (OSError, UnicodeError) as exc:
                    log(f"Warning: could not clean external snapshot links in {path}: {exc}")
            continue

        def replace_anchor(match: re.Match[str]) -> str:
            original_tag = match.group(0)
            if get_attribute(original_tag, "data-sitevault-force-online"):
                return original_tag
            found_href = get_attribute(original_tag, "href")
            if not found_href:
                return original_tag

            stored_online = get_attribute(original_tag, "data-sitevault-online")
            raw_href = found_href[0]
            source_value = stored_online[0] if stored_online else raw_href
            raw_decoded = html.unescape(source_value).strip()
            tag = clear_dual_attributes(original_tag)
            if not raw_decoded or raw_decoded.startswith(("#", "mailto:", "tel:", "javascript:", "data:")):
                return tag

            online: str | None = None
            local_href: str | None = None
            link_kind = "internal"
            is_absolute_web = bool(re.match(r"(?i)^https?://", raw_decoded) or raw_decoded.startswith("//"))

            if is_absolute_web:
                absolute = raw_decoded if not raw_decoded.startswith("//") else "https:" + raw_decoded
                external = canonical_external_url(absolute, source_url)
                if not external:
                    return tag
                external_host = canonical_host(urlsplit(external).hostname)
                if external_host != source_host:
                    target = external_mapping_lookup(canonical_mapping, external, source_url)
                    if target:
                        local_href = relative_url(target, path.parent)
                        online = absolute
                        link_kind = "external"
                    else:
                        # The archive may have failed because of login, bot
                        # protection, or a network error.  Never leave a stale
                        # local path: fall back to the working online URL.
                        return online_only_tag(tag, absolute)
                else:
                    parsed_raw = urlsplit(urljoin(source_url, absolute))
                    local_candidate = parsed_raw.path or "/"
                    if parsed_raw.query:
                        local_candidate += "?" + parsed_raw.query
                    if parsed_raw.fragment:
                        local_candidate += "#" + parsed_raw.fragment
                    local = resolve_local_href(path, root, local_candidate)
                    if local:
                        target, query, fragment = local
                        local_href = relative_url(target, path.parent)
                        if query:
                            local_href += "?" + query
                        if fragment:
                            local_href += "#" + fragment
                        online = absolute
                    else:
                        return set_attribute(tag, "href", absolute)
            else:
                # Recover SiteOne 1.0.8 pseudo-external paths such as
                # ../../_rocknrescue.com/product/item/index.jpg.  These are not
                # valid local destinations unless SiteVault has an explicit
                # archived mapping for them.
                pseudo_external = external_url_from_siteone_path(raw_decoded, source_url)
                if pseudo_external:
                    target = external_mapping_lookup(canonical_mapping, pseudo_external, source_url)
                    if target:
                        local_href = relative_url(target, path.parent)
                        online = pseudo_external
                        link_kind = "external"
                    else:
                        return online_only_tag(tag, pseudo_external)
                else:
                    local = resolve_local_href(path, root, raw_decoded)
                    if not local:
                        return tag
                    target, query, fragment = local
                    archived_original = reverse_mapping.get(target.resolve())
                    if archived_original:
                        local_href = relative_url(target, path.parent)
                        online = archived_original
                        link_kind = "external"
                    else:
                        local_href = raw_decoded
                        online = online_url_for_local(target, root, source_url, query, fragment)

            if not local_href or not online:
                return tag
            patched = set_attribute(tag, "href", local_href)
            patched = set_attribute(patched, "data-sitevault-local", local_href)
            patched = set_attribute(patched, "data-sitevault-online", online)
            patched = set_attribute(patched, "data-sitevault-kind", link_kind)
            title = get_attribute(patched, "title")
            note = "SiteVault: offline and original versions available; right-click to choose."
            if title and title[0].strip():
                if "SiteVault:" in title[0]:
                    patched = set_attribute(patched, "title", note)
                else:
                    patched = set_attribute(patched, "title", title[0].strip() + " - " + note)
            else:
                patched = set_attribute(patched, "title", note)
            return patched

        patched = A_OPEN_RE.sub(replace_anchor, text)
        runtime = link_runtime_markup(default_mode, source_url)
        body_close = re.search(r"(?is)</body\s*>", patched)
        if body_close:
            patched = patched[:body_close.start()] + runtime + patched[body_close.start():]
        else:
            patched += runtime
        if patched == original:
            continue
        try:
            if backup:
                backup_path = path.with_name(path.name + ".pre-sitevault-links.bak")
                if not backup_path.exists():
                    backup_path.write_bytes(original_bytes)
            write_html_document(path, patched, source_encoding)
            changed.append(str(path.relative_to(root)))
        except (OSError, UnicodeError) as exc:
            log(f"Warning: could not update link choices in {path}: {exc}")
    if changed:
        log(f"Updated local/original link choices in {len(changed)} mirrored page(s).")
    return changed


SITEVAULT_EMBED_STYLE_RE = re.compile(
    r"(?is)<style\b[^>]*\bid\s*=\s*[\"']sitevault-external-embed-style[\"'][^>]*>.*?</style\s*>"
)
SITEVAULT_EMBED_CHOICE_RE = re.compile(
    r"(?is)<div\b[^>]*\bclass\s*=\s*[\"'][^\"']*sitevault-external-embed-choice[^\"']*[\"'][^>]*>.*?</div\s*>"
)


def _set_element_opening_attribute(element: str, attribute: str, value: str) -> str:
    end = element.find(">")
    if end < 0:
        return element
    opening = element[: end + 1]
    return set_attribute(opening, attribute, value) + element[end + 1:]


def decorate_external_embeds(
    root: Path,
    source_url: str,
    mapping: dict[str, Path],
    backup: bool,
    log: LogFn,
    *,
    primary_only: bool = False,
) -> list[str]:
    """Point external WordPress/oEmbed iframes at verified local HTML copies.

    When an external snapshot is unavailable, restore the genuine online iframe
    URL instead of leaving SiteOne's broken pseudo-local ``index.jpg`` path.
    """
    source_host = canonical_host(urlsplit(source_url).hostname)
    alias_mapping: dict[str, Path] = {}
    for online, target in mapping.items():
        target = ensure_external_entry_html(target)
        if not target or not target.is_file():
            continue
        for alias in external_url_aliases(online, source_url):
            alias_mapping[alias] = target
    changed: list[str] = []
    localized_count = 0
    online_fallback_count = 0
    style = """\n<style id=\"sitevault-external-embed-style\">
.sitevault-external-embed-choice{display:flex;gap:.55rem;align-items:center;justify-content:flex-end;margin:.35rem 0 .9rem;font:12px/1.3 system-ui,sans-serif;opacity:.86}
.sitevault-external-embed-choice a{display:inline-block;padding:.28rem .55rem;border:1px solid color-mix(in srgb,currentColor 24%,transparent);border-radius:999px;text-decoration:none}
iframe[data-sitevault-local-src]{display:block!important;position:relative!important;visibility:visible!important;width:100%!important;max-width:550px!important;min-height:282px!important;margin:.4rem 0!important;background:Canvas;color:CanvasText;border:0}
</style>\n"""
    for path in iter_html_documents(root):
        if primary_only and _is_sitevault_managed_archive_path(root, path):
            continue
        if EXTERNAL_ARCHIVE_DIR in path.parts or "offline_media" in path.parts or path.name.endswith((".bak", ".pre-sitevault.bak")):
            continue
        try:
            original, source_encoding, original_bytes = read_html_document(path)
        except OSError:
            continue
        text = SITEVAULT_EMBED_STYLE_RE.sub("", original)
        text = SITEVAULT_EMBED_CHOICE_RE.sub("", text)
        page_localized = 0

        def replace_iframe(match: re.Match[str]) -> str:
            nonlocal page_localized, localized_count, online_fallback_count
            element = match.group(0)
            end = element.find(">")
            opening = element[: end + 1] if end >= 0 else element
            classes = (get_attribute(opening, "class") or ("", None))[0].lower()
            stored_online = get_attribute(opening, "data-sitevault-online-src")
            online = canonical_external_url(stored_online[0], source_url) if stored_online else iframe_external_url(element, source_url)
            if not online:
                return element
            host = canonical_host(urlsplit(online).hostname)
            path_lower = (urlsplit(online).path or "").lower()
            is_embed = "wp-embedded-content" in classes or "/embed/" in path_lower or bool(stored_online)
            if (
                not is_embed or not host or host == source_host
                or host in {"youtube.com", "youtu.be", "youtube-nocookie.com"}
                or host.endswith(".youtube.com")
            ):
                return element

            old_src = (get_attribute(opening, "src") or ("", None))[0]
            fragment = urlsplit(html.unescape(old_src)).fragment if old_src else ""
            online_src = online + (("#" + fragment) if fragment else "")
            target = external_mapping_lookup(alias_mapping, online, source_url)

            # Remove stale attributes first so a repair run cannot retain a
            # dead local destination from an earlier manifest.
            patched = _set_element_opening_attribute(element, "data-sitevault-online-src", online_src)
            patched_open = patched[: patched.find(">") + 1] if ">" in patched else patched
            patched_open = remove_attribute(patched_open, "data-sitevault-local-src")
            patched = patched_open + patched[patched.find(">") + 1:] if ">" in patched else patched_open

            if not target:
                online_fallback_count += 1
                return _set_element_opening_attribute(patched, "src", online_src)

            target = ensure_external_entry_html(target)
            if not target:
                online_fallback_count += 1
                return _set_element_opening_attribute(patched, "src", online_src)
            local_src = relative_url(target, path.parent)
            if fragment:
                local_src += "#" + fragment
            patched = _set_element_opening_attribute(patched, "src", local_src)
            patched = _set_element_opening_attribute(patched, "data-sitevault-local-src", local_src)
            patched = _set_element_opening_attribute(patched, "loading", "lazy")
            patched = _set_element_opening_attribute(
                patched,
                "style",
                "display:block!important;position:relative!important;visibility:visible!important;"
                "width:100%!important;max-width:550px!important;min-height:282px!important;"
                "margin:.4rem 0!important;border:0",
            )
            patched = _set_element_opening_attribute(patched, "title", "Archived product card")
            patched_opening = patched[: patched.find(">") + 1] if ">" in patched else patched
            sandbox_attr = get_attribute(patched_opening, "sandbox")
            tokens = sandbox_attr[0].split() if sandbox_attr else []
            for token in (
                "allow-same-origin",
                "allow-popups",
                "allow-popups-to-escape-sandbox",
                "allow-top-navigation-by-user-activation",
            ):
                if token not in tokens:
                    tokens.append(token)
            patched = _set_element_opening_attribute(patched, "sandbox", " ".join(tokens))
            safe_local = html.escape(local_src, quote=True)
            safe_online = html.escape(online_src, quote=True)
            chooser = (
                '<div class="sitevault-external-embed-choice">'
                f'<a href="{safe_local}" data-sitevault-local="{safe_local}" data-sitevault-online="{safe_online}">Open archived card</a>'
                f'<a href="{safe_online}" target="_blank" rel="noopener" data-sitevault-force-online="1">Open original online</a>'
                '</div>'
            )
            page_localized += 1
            localized_count += 1
            return patched + chooser

        patched = IFRAME_RE.sub(replace_iframe, text)
        if page_localized:
            head_close = re.search(r"(?is)</head\s*>", patched)
            if head_close:
                patched = patched[:head_close.start()] + style + patched[head_close.start():]
            else:
                patched = style + patched
        if patched == original:
            continue
        safe, reason = _patch_preserves_page_structure(original, patched)
        if not safe:
            log(f"Safety check refused external-embed rewrite for {path}: {reason}")
            continue
        try:
            if backup:
                backup_path = path.with_name(path.name + ".pre-sitevault-embeds.bak")
                if not backup_path.exists():
                    backup_path.write_bytes(original_bytes)
            write_html_document(path, patched, source_encoding)
            changed.append(str(path.relative_to(root)))
        except (OSError, UnicodeError) as exc:
            log(f"Warning: could not localize external embed in {path}: {exc}")
    if localized_count:
        log(f"Localized {localized_count} external embedded card(s) in {len(changed)} HTML page(s).")
    if online_fallback_count:
        log(
            f"External embed fallback: {online_fallback_count} card iframe(s) could not be archived; "
            "their real online URLs were restored instead of broken local paths."
        )
    return changed



def audit_external_local_targets(root: Path, log: LogFn) -> list[str]:
    """Verify every SiteVault local link/embed target exists on disk."""
    broken: list[str] = []
    for path in iter_html_documents(root):
        if "offline_media" in path.parts or path.name.endswith((".bak", ".pre-sitevault.bak")):
            continue
        try:
            text = path.read_bytes().decode("latin-1")
        except OSError:
            continue
        checks: list[tuple[str, str]] = []
        for match in A_OPEN_RE.finditer(text):
            tag = match.group(0)
            attr = get_attribute(tag, "data-sitevault-local")
            if attr:
                checks.append(("link", attr[0]))
        for match in IFRAME_RE.finditer(text):
            opening = match.group(0).split(">", 1)[0] + ">"
            attr = get_attribute(opening, "data-sitevault-local-src")
            if attr:
                checks.append(("embed", attr[0]))
        for kind, value in checks:
            target = resolve_local_reference(value, path, root)
            if target is None or not target.is_file():
                broken.append(f"{path.relative_to(root)}: {kind} -> {value}")
    if broken:
        log(f"External-link audit warning: {len(broken)} local target(s) are missing.")
        for item in broken[:12]:
            log("  Missing: " + item)
        if len(broken) > 12:
            log(f"  … and {len(broken) - 12} more")
    else:
        log("External-link audit: OK (all localized links and embedded cards exist).")
    return broken


def audit_primary_link_contract(
    root: Path,
    source_url: str,
    mapping: dict[str, Path],
    log: LogFn,
) -> list[str]:
    """Verify actual primary HTML agrees with the local/external manifest.

    This catches the two failures that path-existence audits miss: internal
    navigation being forced online by the runtime, and manifest entries marked
    successful without the corresponding anchors/iframes being localized.
    """
    source_host = canonical_host(urlsplit(source_url).hostname)
    expected_mapping: dict[str, Path] = {}
    for online, target in mapping.items():
        target = normalize_external_entry(target)
        if not target or not target.is_file():
            continue
        for alias in external_url_aliases(online, source_url):
            expected_mapping[alias] = target.resolve()
    failures: list[str] = []
    internal_links = 0
    localized_external_links = 0
    localized_embeds = 0
    runtime_guard = "dataset.sitevaultKind==='internal'?'local':mode()"

    for path in iter_html_documents(root):
        if _is_sitevault_managed_archive_path(root, path) or "offline_media" in path.parts or ".bak" in path.name:
            continue
        try:
            text, _encoding, _raw = read_html_document(path)
        except OSError:
            continue
        rel = str(path.relative_to(root))
        if runtime_guard not in text:
            failures.append(f"{rel}: link runtime does not force internal navigation to local copies")
        for match in A_OPEN_RE.finditer(text):
            tag = match.group(0)
            href_attr = get_attribute(tag, "href")
            if not href_attr or get_attribute(tag, "data-sitevault-force-online"):
                continue
            href = html.unescape(href_attr[0]).strip()
            online_attr = get_attribute(tag, "data-sitevault-online")
            local_attr = get_attribute(tag, "data-sitevault-local")
            kind_attr = get_attribute(tag, "data-sitevault-kind")
            online = html.unescape(online_attr[0]).strip() if online_attr else ""
            kind = kind_attr[0].strip().lower() if kind_attr else ""

            online_host = canonical_host(urlsplit(online).hostname) if online else ""
            if kind == "internal" or (online and online_host == source_host):
                internal_links += 1
                if not local_attr:
                    failures.append(f"{rel}: internal link lacks a local target: {href}")
                    continue
                local_value = html.unescape(local_attr[0]).strip()
                resolved = resolve_local_reference(local_value, path, root)
                if resolved is None or not resolved.is_file():
                    failures.append(f"{rel}: internal local target is missing: {local_value}")
                if href != local_value:
                    failures.append(f"{rel}: internal href is not its local target: {href}")
                continue

            candidate_online = online or href
            external = canonical_external_url(candidate_online, source_url)
            if not external or canonical_host(urlsplit(external).hostname) == source_host:
                continue
            expected = external_mapping_lookup(expected_mapping, external, source_url)
            if not expected:
                continue
            localized_external_links += 1
            if kind != "external" or not local_attr:
                failures.append(f"{rel}: verified external page was not decorated locally: {external}")
                continue
            local_value = html.unescape(local_attr[0]).strip()
            actual = resolve_local_reference(local_value, path, root)
            if actual is None or actual.resolve() != expected.resolve() or href != local_value:
                failures.append(f"{rel}: external link does not match its verified manifest entry: {external}")

        for match in IFRAME_RE.finditer(text):
            element = match.group(0)
            opening = element.split(">", 1)[0] + ">"
            online_attr = get_attribute(opening, "data-sitevault-online-src")
            if not online_attr:
                continue
            online = canonical_external_url(online_attr[0], source_url)
            expected = external_mapping_lookup(expected_mapping, online or "", source_url)
            if not expected:
                continue
            localized_embeds += 1
            local_attr = get_attribute(opening, "data-sitevault-local-src")
            src_attr = get_attribute(opening, "src")
            if not local_attr or not src_attr:
                failures.append(f"{rel}: verified external embed was not localized: {online}")
                continue
            actual = resolve_local_reference(local_attr[0], path, root)
            if actual is None or actual.resolve() != expected.resolve() or src_attr[0] != local_attr[0]:
                failures.append(f"{rel}: external embed does not match its verified manifest entry: {online}")

    if failures:
        log(f"Primary-link contract FAILED: {len(failures)} issue(s) across the actual mirrored HTML.")
        for item in failures[:20]:
            log("  " + item)
        if len(failures) > 20:
            log(f"  … and {len(failures) - 20} more")
    else:
        log(
            f"Primary-link contract: OK ({internal_links} internal links forced local; "
            f"{localized_external_links} verified external links and {localized_embeds} embeds mapped)."
        )
    return failures



TERMINAL_EXTERNAL_STYLE_RE = re.compile(
    r"(?is)<style\b[^>]*\bid\s*=\s*[\"']sitevault-terminal-external-style[\"'][^>]*>.*?</style\s*>"
)
TERMINAL_EXTERNAL_RUNTIME_RE = re.compile(
    r"(?is)<script\b[^>]*\bid\s*=\s*[\"']sitevault-terminal-external-runtime[\"'][^>]*>.*?</script\s*>"
)
EXTERNAL_MEDIA_OPEN_RE = re.compile(r"(?is)<(?:img|source)\b[^>]*>")


def repair_external_snapshot_fidelity_text(text: str) -> tuple[str, int]:
    """Activate safe, already-local media without restoring site JavaScript.

    Some storefront themes render a skeleton until their JavaScript carousel
    marks the real product grid ready.  SiteVault deliberately strips that
    application JavaScript from one-page snapshots, so the downloaded grid can
    remain transparent even though its images and markup are complete.  Make
    local lazy media deterministic and let the SiteVault terminal stylesheet
    reveal the captured content instead.
    """
    changed = 0

    def patch_media(match: re.Match[str]) -> str:
        nonlocal changed
        tag = match.group(0)
        patched = tag
        is_img = bool(re.match(r"(?is)<img\b", tag))

        src = get_attribute(patched, "src")
        lazy_src = (
            get_attribute(patched, "data-src")
            or get_attribute(patched, "data-lazy-src")
            or get_attribute(patched, "data-original")
        )
        current = html.unescape(src[0]).strip() if src else ""
        candidate = html.unescape(lazy_src[0]).strip() if lazy_src else ""
        placeholder = (
            not current
            or current.lower() in {"about:blank", "#"}
            or current.lower().startswith("data:image/gif")
            or "placeholder" in current.lower()
        )
        if candidate and placeholder and not re.match(r"(?i)^(?:https?:)?//", candidate):
            patched = _set_element_opening_attribute(patched, "src", candidate)

        srcset = get_attribute(patched, "srcset")
        lazy_srcset = get_attribute(patched, "data-srcset")
        if lazy_srcset and (not srcset or not srcset[0].strip()):
            patched = _set_element_opening_attribute(patched, "srcset", lazy_srcset[0])

        if is_img:
            patched = _set_element_opening_attribute(patched, "loading", "eager")
        if patched != tag:
            changed += 1
        return patched

    return EXTERNAL_MEDIA_OPEN_RE.sub(patch_media, text), changed


def make_external_snapshot_terminal(export_dir: Path, online_base: str, log: LogFn) -> int:
    """Make archived foreign pages terminal snapshots.

    SiteOne fetches the selected page and its assets. SiteVault preserves each
    original destination in the anchor href, but blocks normal left-click
    navigation inside the archived page. The browser's native right-click menu
    can still open or copy the original online destination.
    """
    if not export_dir.exists():
        return 0
    style = """<style id=\"sitevault-terminal-external-style\">
#sitevault-terminal-toast{position:fixed;z-index:2147483647;left:50%;bottom:1rem;transform:translateX(-50%);max-width:min(42rem,calc(100vw - 2rem));padding:.65rem .9rem;border:1px solid color-mix(in srgb,CanvasText 25%,transparent);border-radius:.6rem;background:Canvas;color:CanvasText;box-shadow:0 .4rem 1.5rem #0005;font:13px/1.35 system-ui,sans-serif;display:none}
.preloader.skeleton,.preloader.skeleton-carousel,.product-gallery-skeleton,.product-gallery-skeleton-thumbs{display:none!important}
.portfolio-preloader-wrapper{display:grid!important;opacity:1!important;visibility:visible!important;height:auto!important;max-height:none!important;overflow:visible!important}
.portfolio-preloader-wrapper .portfolio,.portfolio-preloader-wrapper .portfolio-set,.portfolio-preloader-wrapper .portfolio-row{opacity:1!important;visibility:visible!important}
.product-gallery{display:block!important;opacity:1!important;visibility:visible!important;height:auto!important;max-height:none!important;overflow:visible!important}
img.lazyload,img.lazyloading,img[loading=\"lazy\"],source.lazyload,source.lazyloading{opacity:1!important;visibility:visible!important}
</style>"""
    runtime = """<script id=\"sitevault-terminal-external-runtime\">
(()=>{let t;function reveal(){document.querySelectorAll('.preloader.skeleton,.preloader.skeleton-carousel,.product-gallery-skeleton,.product-gallery-skeleton-thumbs').forEach(n=>n.style.setProperty('display','none','important'));document.querySelectorAll('.portfolio-preloader-wrapper,.product-gallery').forEach(w=>{w.style.setProperty('opacity','1','important');w.style.setProperty('visibility','visible','important');const h=Math.max(0,...Array.from(w.children).map(c=>Math.max(c.scrollHeight||0,c.offsetHeight||0)));if(h)w.style.setProperty('min-height',h+'px','important')});document.querySelectorAll('img').forEach(i=>{const s=i.getAttribute('src')||'',d=i.getAttribute('data-src')||i.getAttribute('data-lazy-src')||i.getAttribute('data-original')||'';if(d&&(!s||s==='about:blank'||s.startsWith('data:image/gif')||s.toLowerCase().includes('placeholder'))&&!d.startsWith('http://')&&!d.startsWith('https://')&&!d.startsWith('//'))i.src=d;i.loading='eager';i.style.setProperty('opacity','1','important');i.style.setProperty('visibility','visible','important')})}function toast(){let n=document.getElementById('sitevault-terminal-toast');if(!n){n=document.createElement('div');n.id='sitevault-terminal-toast';n.textContent='One-page offline snapshot: further left-click navigation is disabled. Right-click a link to open or copy its original online address.';document.body.appendChild(n)}n.style.display='block';clearTimeout(t);t=setTimeout(()=>n.style.display='none',4200)}reveal();addEventListener('load',reveal,{once:true});addEventListener('resize',reveal);document.addEventListener('click',e=>{const a=e.target.closest&&e.target.closest('a[href]');if(!a||e.button!==0)return;const h=(a.getAttribute('href')||'').trim();if(!h||h.startsWith('#'))return;e.preventDefault();e.stopImmediatePropagation();toast()},true);document.addEventListener('submit',e=>{e.preventDefault();e.stopImmediatePropagation();toast()},true)})();
</script>"""
    changed = 0
    for path in iter_html_documents(export_dir):
        try:
            original, source_encoding, _original_bytes = read_html_document(path)
        except OSError:
            continue
        text = TERMINAL_EXTERNAL_STYLE_RE.sub("", original)
        text = TERMINAL_EXTERNAL_RUNTIME_RE.sub("", text)
        text, _media_changes = repair_external_snapshot_fidelity_text(text)

        def patch_anchor(match: re.Match[str]) -> str:
            tag = match.group(0)
            href_attr = get_attribute(tag, "href")
            if not href_attr:
                return tag
            raw = html.unescape(href_attr[0]).strip()
            if not raw or raw.startswith(("#", "javascript:", "data:")):
                return tag
            online = external_url_from_siteone_path(raw, online_base)
            if not online:
                online = canonical_external_url(raw, online_base)
            if not online:
                return tag
            patched = _set_element_opening_attribute(tag, "href", online)
            patched = _set_element_opening_attribute(patched, "data-sitevault-terminal-online", online)
            if not get_attribute(patched, "title"):
                patched = _set_element_opening_attribute(
                    patched, "title", "Archived one-page snapshot; right-click for original online link"
                )
            return patched

        text = A_OPEN_RE.sub(patch_anchor, text)
        head_close = re.search(r"(?is)</head\s*>", text)
        if head_close:
            text = text[:head_close.start()] + style + "\n" + text[head_close.start():]
        else:
            text = style + "\n" + text
        body_close = re.search(r"(?is)</body\s*>", text)
        if body_close:
            text = text[:body_close.start()] + runtime + "\n" + text[body_close.start():]
        else:
            text += "\n" + runtime
        if text != original:
            try:
                write_html_document(path, text, source_encoding)
                changed += 1
            except (OSError, UnicodeError) as exc:
                log(f"Warning: could not make external snapshot terminal for {path}: {exc}")
                continue
    if changed:
        log(f"Made {changed} archived external HTML page(s) terminal one-page snapshots.")
    return changed


def write_project_manifest(root: Path, config: CreateConfig) -> None:
    data = {
        "application": APP_NAME,
        "version": APP_VERSION,
        "source_url": config.url,
        "generated_at": dt.datetime.now(dt.timezone.utc).isoformat(),
        "external_depth": int(getattr(config, "external_depth", 0) or 0),
        "external_limit": max(0, int(getattr(config, "external_limit", 0) or 0)),
        "external_workers": max(1, min(4, int(getattr(config, "external_workers", 4) or 4))),
        "terminal_external_pages": bool(getattr(config, "terminal_external_pages", True)),
        "clean_external_rebuild": bool(getattr(config, "clean_external_rebuild", False)),
        "external_recovery": str(getattr(config, "external_recovery", "live-history")),
        "retry_external_failures_only": bool(getattr(config, "retry_external_failures_only", False)),
        "link_preference": str(getattr(config, "link_preference", "local")),
    }
    (root / PROJECT_MANIFEST).write_text(json.dumps(data, indent=2), encoding="utf-8")


SINGLEFILE_SAFE_WORKER_CAP = 4


def _singlefile_capture_options(
    browser: str,
    *,
    workers: int,
    error_file: Path,
) -> list[str]:
    """Return the shared options for a bounded SingleFile capture process.

    The standalone SingleFile executable has one V8 heap shared by all URLs in
    that process. A very large URL file with many parallel pages can therefore
    exhaust the roughly 4 GiB default heap even on a machine with abundant
    system RAM. SiteVault deliberately runs short rolling batches so each
    process exits and releases its heap before the next batch starts.
    """
    return [
        f"--max-parallel-workers={max(1, workers)}",
        f"--browser-executable-path={browser}",
        "--browser-headless=true",
        "--browser-load-max-time=90000",
        "--browser-capture-max-time=120000",
        "--browser-wait-until=networkIdle",
        "--browser-wait-until-delay=1500",
        "--browser-wait-until-fallback=true",
        "--browser-wait-delay=2000",
        "--load-deferred-images=true",
        "--load-deferred-images-dispatch-scroll-event=true",
        "--load-deferred-images-max-idle-time=6000",
        "--load-deferred-images-before-frames=true",
        "--block-images=false", "--block-alternative-images=false",
        "--block-fonts=false", "--block-stylesheets=false",
        "--block-scripts=false", "--block-videos=true", "--block-audios=true",
        "--remove-hidden-elements=false", "--remove-unused-styles=false",
        "--remove-unused-fonts=false", "--remove-alternative-images=false",
        "--remove-alternative-fonts=false", "--remove-alternative-medias=false",
        "--self-extracting-archive=false", "--compress-content=false",
        "--compress-HTML=true", "--insert-meta-CSP=true",
        "--save-original-URLs=true", "--resolve-links=true", "--dump-content=false",
        f"--errors-file={error_file}",
    ]


def _singlefile_urls_file_line(url: str) -> str:
    filename = singlefile_filename(url)
    return f"{url} --filename-template={filename} --filename-conflict-action=overwrite"


def _singlefile_retryable_failure(quality: dict[str, object]) -> bool:
    reason = str(quality.get("reason", "")).lower()
    return any(token in reason for token in (
        "missing output", "read error", "capture is only", "too little rendered text",
        "contains image elements but no embedded image data",
        "product/card capture contains no embedded image",
    ))


def archive_external_pages(
    config: CreateConfig,
    log: LogFn,
    progress: ProgressFn,
    controller: ProcessController | None,
) -> dict[str, object]:
    root = resolve_siteone_export_root(config.output)
    limit = max(0, int(getattr(config, "external_limit", 0) or 0))
    workers = max(1, min(16, int(getattr(config, "external_workers", 4) or 4)))
    urls = discover_external_page_links(root, config.url, limit, log)
    if not urls:
        log("No direct external pages were found to archive.")
        return {"strategy": "parallel-bounded-per-link", "pages": {}, "changed_html": []}
    prefix = resolve_siteone_command(config.siteone_binary, log)
    help_text = probe_siteone_help(prefix, log)
    required = ("--include-regex", "--regex-filtering-only-for-pages")
    missing_options = [option for option in required if not siteone_option_supported(help_text, option)]
    if missing_options:
        raise RuntimeError(
            "This SiteOne build cannot perform bounded external-page crawls; missing: "
            + ", ".join(missing_options)
        )

    old_mapping = load_external_mapping(root)
    old_pages: dict[str, object] = {}
    old_manifest_path = root / EXTERNAL_MANIFEST
    try:
        old_data = json.loads(old_manifest_path.read_text(encoding="utf-8")) if old_manifest_path.is_file() else {}
        if isinstance(old_data, dict) and isinstance(old_data.get("pages"), dict):
            old_pages = dict(old_data["pages"])
    except (OSError, json.JSONDecodeError):
        old_pages = {}

    total = len(urls)
    actual_workers = min(workers, total)
    if limit == 0:
        log(f"Archiving all {total} unique directly linked external page(s)/embed endpoint(s).")
    else:
        log(f"Archiving {total} directly linked external page(s)/embed endpoint(s).")
    log(
        f"External archive concurrency: {actual_workers} SiteOne worker(s). "
        "Each worker is constrained to one selected page plus its assets."
    )

    pages: dict[str, object] = old_pages
    queued: list[tuple[int, str]] = []
    completed = 0
    terminal_pages = 0
    started = time.monotonic()

    for index, requested_url in enumerate(urls):
        target = external_target_dir(root, requested_url)
        old_target = external_mapping_lookup(old_mapping, requested_url, config.url)
        entry = ensure_external_entry_html(old_target) if old_target else None
        if entry and (not entry.is_file() or entry.stat().st_size <= 128):
            entry = None
        old_info = old_pages.get(requested_url)
        resolved_url = requested_url
        if isinstance(old_info, dict) and isinstance(old_info.get("resolved_url"), str):
            resolved_url = str(old_info["resolved_url"])
        old_browser_rendered = bool(old_info.get("browser_rendered")) if isinstance(old_info, dict) else False
        is_embed_endpoint = "/embed/" in (urlsplit(requested_url).path or "").lower()
        refresh_for_browser = bool(config.use_browser and is_embed_endpoint and not old_browser_rendered)
        if entry and not refresh_for_browser:
            # Reused entries may live under an older URL-hash directory.  Patch
            # the directory that actually contains the file, not a newly
            # calculated empty directory.
            target = external_archive_dir_for_entry(root, entry)
            if bool(getattr(config, "terminal_external_pages", True)):
                terminal_pages += make_external_snapshot_terminal(target, resolved_url, lambda _message: None)
            pages[requested_url] = {
                "status": "ok",
                "requested_url": requested_url,
                "resolved_url": resolved_url,
                "output": str(target.relative_to(root)),
                "entry": str(entry.relative_to(root)),
                "exit_status": 0,
                "reused": True,
                "browser_rendered": old_browser_rendered,
            }
            completed += 1
        else:
            if refresh_for_browser:
                log(f"Refreshing embedded-card snapshot with browser rendering: {requested_url}")
            queued.append((index, requested_url))

    if completed:
        log(f"Reusing {completed} previously archived external page(s).")
        emit_progress(
            progress,
            0.30 + (completed / max(1, total)) * 0.14,
            "Archiving external pages",
            f"{completed} of {total} complete; {len(queued)} need downloading",
            eta=None,
        )

    progress_lock = threading.Lock()

    def archive_one(item: tuple[int, str]) -> tuple[int, str, str, Path, Path | None, int, int]:
        index, requested_url = item
        if controller and controller.cancel_event.is_set():
            return index, requested_url, requested_url, external_target_dir(root, requested_url), None, 130, 0
        resolved_url = resolve_external_redirect(requested_url, log)
        target = external_target_dir(root, requested_url)
        target.mkdir(parents=True, exist_ok=True)
        command = build_bounded_external_command(config, prefix, help_text, resolved_url, target, log)
        label = f"External {index + 1}/{total} {urlsplit(requested_url).hostname or requested_url}"
        log(f"[{label}] Starting one-page archive: {requested_url}")
        full_log_path = target.parent / f"{target.name}.siteone.log"
        full_log_lock = threading.Lock()

        def archive_log(message: str) -> None:
            try:
                with full_log_lock:
                    with full_log_path.open("a", encoding="utf-8") as stream:
                        stream.write(message + "\n")
            except OSError:
                pass
            clean = strip_ansi(message).strip()
            if clean and re.search(
                r"(?i)(?:^ERROR|unknown option|fatal|exception|offline website generated|total execution time)",
                clean,
            ):
                log(f"[{label}] {clean}")

        result = run_siteone_process(
            command,
            archive_log,
            lambda *_args, **_kwargs: None,
            controller,
            progress_base=0.0,
            progress_span=0.0,
            phase="External archive",
        )
        entry = ensure_external_entry_html(choose_external_entry(target))
        terminal_count = 0
        if entry and bool(getattr(config, "terminal_external_pages", True)):
            terminal_count = make_external_snapshot_terminal(target, resolved_url, lambda _message: None)
            # Terminalization may update the normalized copy. Re-resolve it in
            # case SiteOne used a misleading media extension.
            entry = ensure_external_entry_html(entry)
        return index, requested_url, resolved_url, target, entry, result, terminal_count

    if queued and not (controller and controller.cancel_event.is_set()):
        with concurrent.futures.ThreadPoolExecutor(max_workers=min(actual_workers, len(queued))) as executor:
            futures = {executor.submit(archive_one, item): item for item in queued}
            for future in concurrent.futures.as_completed(futures):
                if controller and controller.cancel_event.is_set():
                    for pending in futures:
                        pending.cancel()
                item = futures[future]
                try:
                    index, requested_url, resolved_url, target, entry, result, terminal_count = future.result()
                except Exception as exc:
                    index, requested_url = item
                    resolved_url = requested_url
                    target = external_target_dir(root, requested_url)
                    entry = None
                    result = 1
                    terminal_count = 0
                    log(f"External archive failed for {requested_url}: {exc}")
                terminal_pages += terminal_count
                status = "ok" if result == 0 and entry else "failed"
                pages[requested_url] = {
                    "status": status,
                    "requested_url": requested_url,
                    "resolved_url": resolved_url,
                    "output": str(target.relative_to(root)),
                    "entry": str(entry.relative_to(root)) if entry else None,
                    "exit_status": result,
                    "reused": False,
                    "browser_rendered": bool(config.use_browser),
                }
                completed += 1
                elapsed = max(0.001, time.monotonic() - started)
                done_downloads = max(1, completed - (total - len(queued)))
                throughput = done_downloads / elapsed
                eta = (total - completed) / throughput if throughput > 0 and completed < total else 0.0
                with progress_lock:
                    emit_progress(
                        progress,
                        0.30 + (completed / max(1, total)) * 0.14,
                        "Archiving external pages",
                        f"{completed} of {total} complete; up to {actual_workers} active",
                        eta=eta,
                    )
                if entry:
                    log(f"Archived external page {completed}/{total}: {requested_url}")
                elif result != 130:
                    log(f"External page could not be archived: {requested_url}")

    if terminal_pages:
        log(f"Updated {terminal_pages} archived HTML page(s) as terminal one-page snapshots.")

    manifest = {
        "application": APP_NAME,
        "version": APP_VERSION,
        "generated_at": dt.datetime.now(dt.timezone.utc).isoformat(),
        "strategy": "parallel-bounded-per-link",
        "external_limit": limit,
        "workers": actual_workers,
        "terminal_external_pages": bool(getattr(config, "terminal_external_pages", True)),
        "pages": pages,
        "changed_html": [],
    }
    (root / EXTERNAL_MANIFEST).write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    return manifest



# ---------------------------------------------------------------------------
# SiteVault 4 external snapshot engine
# ---------------------------------------------------------------------------
SINGLEFILE_STRATEGY = "singlefile-batch-v4"
SINGLEFILE_VENDOR_REL = Path("vendor") / "single-file-cli" / "single-file"
SINGLEFILE_ARCHIVE_DIR = "offline_external"
SINGLEFILE_STAGING_PREFIX = ".sitevault-external-v4-staging-"
SINGLEFILE_FAILURE_MARKERS = (
    "checking your browser before accessing", "just a moment...", "cf-chl-",
    "cloudflare ray id", "access denied", "captcha", "verify you are human",
    "enable javascript and cookies to continue", "this site can't be reached",
    "err_name_not_resolved", "err_connection", "service unavailable",
)


def find_chromium_binary() -> str | None:
    configured = os.environ.get("SITEVAULT_BROWSER", "").strip()
    candidates = [
        configured,
        "google-chrome-stable", "google-chrome", "chromium", "chromium-browser",
        "brave", "brave-browser", "vivaldi", "microsoft-edge-stable",
    ]
    for candidate in candidates:
        if not candidate:
            continue
        resolved = shutil.which(candidate)
        if resolved:
            return resolved
        path = Path(candidate).expanduser()
        if path.is_file() and os.access(path, os.X_OK):
            return str(path.resolve())
    return None


def find_singlefile_binary() -> str | None:
    configured = os.environ.get("SITEVAULT_SINGLEFILE", "").strip()
    candidates: list[Path | str] = []
    if configured:
        candidates.append(configured)
    candidates.extend([
        Path.home() / ".local" / "share" / "sitevault" / SINGLEFILE_VENDOR_REL,
        Path.home() / ".local" / "bin" / "single-file",
        "single-file",
    ])
    for candidate in candidates:
        if isinstance(candidate, str) and os.sep not in candidate:
            resolved = shutil.which(candidate)
            if resolved:
                return resolved
            continue
        path = Path(candidate).expanduser()
        if path.is_file():
            return str(path.resolve())
    return None


def resolve_singlefile_command(log: LogFn = console_log) -> list[str]:
    binary = find_singlefile_binary()
    if not binary:
        raise RuntimeError(
            "SingleFile CLI is not installed. Re-run SiteVault's install.sh or run "
            "~/.local/share/sitevault/install-singlefile.sh."
        )
    path = Path(binary)
    if os.access(path, os.X_OK):
        return [str(path)]
    try:
        is_script = path.read_bytes()[:2] == b"#!"
    except OSError:
        is_script = False
    if is_script:
        return ["bash", str(path)]
    raise RuntimeError(f"SingleFile exists but is not executable: {path}. Run: chmod +x {shlex.quote(str(path))}")


def external_product_url_for_embed(url: str) -> str | None:
    try:
        parsed = urlsplit(url)
    except ValueError:
        return None
    path = parsed.path or "/"
    if not re.search(r"(?i)/embed/?$", path):
        return None
    path = re.sub(r"(?i)/embed/?$", "/", path)
    return parsed._replace(path=path, query="", fragment="").geturl()


def augment_embed_product_urls(urls: list[str]) -> list[str]:
    result = list(urls)
    identities = {external_url_identity(url) for url in result}
    for url in list(result):
        product = external_product_url_for_embed(url)
        if product and external_url_identity(product) not in identities:
            identities.add(external_url_identity(product))
            result.append(product)
    return result


def singlefile_filename(url: str) -> str:
    parsed = urlsplit(url)
    host = re.sub(r"[^a-z0-9.-]+", "-", canonical_host(parsed.hostname)).strip("-.") or "external"
    path_bits = [unquote(part) for part in (parsed.path or "/").split("/") if part]
    slug_source = "-".join(path_bits[-4:]) or "home"
    slug = re.sub(r"[^A-Za-z0-9._-]+", "-", slug_source).strip("-._")[:88] or "page"
    digest = hashlib.sha256(url.encode("utf-8")).hexdigest()[:14]
    return f"{host}--{slug}--{digest}.html"


def _html_visible_text(text: str) -> str:
    stripped = re.sub(r"(?is)<(?:script|style|noscript|template)\b.*?</(?:script|style|noscript|template)\s*>", " ", text)
    stripped = re.sub(r"(?is)<!--.*?-->", " ", stripped)
    stripped = re.sub(r"(?is)<[^>]+>", " ", stripped)
    return re.sub(r"\s+", " ", html.unescape(stripped)).strip()


def _active_remote_resource_urls(text: str) -> list[str]:
    urls: list[str] = []
    tag_re = re.compile(r"(?is)<(?:img|source|script|iframe|video|audio|track|link)\b[^>]*>")
    for match in tag_re.finditer(text):
        tag = match.group(0)
        tag_name_match = re.match(r"(?is)<\s*([a-z0-9:-]+)", tag)
        tag_name = tag_name_match.group(1).lower() if tag_name_match else ""
        for attr in ("src", "href", "poster", "data"):
            if tag_name == "link" and attr == "href":
                rel = (get_attribute(tag, "rel") or ("", None))[0].lower().split()
                if not any(token in {"stylesheet", "icon", "preload", "modulepreload"} for token in rel):
                    continue
            found = get_attribute(tag, attr)
            if found:
                remote = html.unescape(found[0]).strip()
                if re.match(r"(?i)^https?://", remote):
                    host = canonical_host(urlsplit(remote).hostname)
                    if host in {"youtube.com", "youtu.be", "youtube-nocookie.com"} or host.endswith(".youtube.com"):
                        continue
                    urls.append(remote)
        found_srcset = get_attribute(tag, "srcset")
        if found_srcset:
            for item in found_srcset[0].split(","):
                candidate = item.strip().split(" ", 1)[0]
                if re.match(r"(?i)^https?://", candidate):
                    urls.append(candidate)
    for match in re.finditer(r"(?is)url\(\s*['\"]?(https?://[^)'\"\s]+)", text):
        urls.append(html.unescape(match.group(1)))
    return list(dict.fromkeys(urls))


def validate_singlefile_snapshot(path: Path, requested_url: str) -> dict[str, object]:
    result: dict[str, object] = {
        "ok": False, "reason": "missing output", "size": 0, "visible_text": 0,
        "images": 0, "embedded_images": 0, "remote_active_resources": 0,
    }
    if not path.is_file():
        return result
    try:
        data = path.read_bytes()
    except OSError as exc:
        result["reason"] = f"read error: {exc}"
        return result
    result["size"] = len(data)
    if len(data) < 1800:
        result["reason"] = f"capture is only {len(data)} bytes"
        return result
    text = data.decode("utf-8", errors="replace")
    visible = _html_visible_text(text)
    result["visible_text"] = len(visible)
    lower = (visible + " " + text[:200000]).lower()
    marker = next((item for item in SINGLEFILE_FAILURE_MARKERS if item in lower), None)
    if marker:
        result["reason"] = f"browser challenge/error page detected ({marker})"
        return result
    is_embed = bool(re.search(r"(?i)/embed/?$", urlsplit(requested_url).path or ""))
    min_text = 18 if is_embed else 100
    if len(visible) < min_text:
        result["reason"] = f"too little rendered text ({len(visible)} characters)"
        return result
    image_tags = len(re.findall(r"(?is)<img\b", text))
    embedded_images = len(re.findall(r"(?i)data:image/", text))
    result["images"] = image_tags
    result["embedded_images"] = embedded_images
    remote_resources = _active_remote_resource_urls(text)
    result["remote_active_resources"] = len(remote_resources)
    result["remote_resource_examples"] = remote_resources[:8]
    if remote_resources:
        result["reason"] = f"{len(remote_resources)} active image/style/script/frame resource(s) still require internet"
        return result
    path_lower = (urlsplit(requested_url).path or "").lower()
    expects_product_image = "/product/" in path_lower or "/products/" in path_lower or is_embed
    if expects_product_image and embedded_images == 0:
        result["reason"] = "product/card capture contains no embedded image"
        return result
    if image_tags and embedded_images == 0:
        result["reason"] = "page contains image elements but no embedded image data"
        return result
    result["ok"] = True
    result["reason"] = "self-contained capture passed"
    return result


def _extract_meta_content(text: str, key: str) -> str | None:
    for match in re.finditer(r"(?is)<meta\b[^>]*>", text):
        tag = match.group(0)
        prop = get_attribute(tag, "property") or get_attribute(tag, "name")
        content = get_attribute(tag, "content")
        if prop and content and prop[0].strip().lower() == key.lower():
            return html.unescape(content[0]).strip()
    return None


def _largest_embedded_image(text: str) -> str | None:
    values = re.findall(
        r"(?i)data:image/(?:png|jpe?g|webp|gif|svg\+xml);base64,[A-Za-z0-9+/=\r\n]+",
        text,
    )
    values = [re.sub(r"\s+", "", value) for value in values if len(value) > 1200]
    return max(values, key=len) if values else None


def generate_static_embed_card(embed_url: str, product_url: str, product_entry: Path, card_entry: Path) -> dict[str, object] | None:
    try:
        product_text = product_entry.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    title = _extract_meta_content(product_text, "og:title")
    if not title:
        title_match = re.search(r"(?is)<title\b[^>]*>(.*?)</title\s*>", product_text)
        title = re.sub(r"\s+", " ", html.unescape(title_match.group(1))).strip() if title_match else "Archived product"
    title = re.sub(r"\s+[|–—-]\s+[^|–—]{2,80}$", "", title).strip() or "Archived product"
    image = _largest_embedded_image(product_text)
    if not image:
        return None
    visible = _html_visible_text(product_text)
    price_match = re.search(r"(?<!\w)(?:US\s*)?\$\s?\d{1,5}(?:[,.]\d{2})?", visible)
    price = price_match.group(0) if price_match else ""
    host = canonical_host(urlsplit(product_url).hostname) or "external shop"
    product_href = html.escape(product_entry.name, quote=True)
    safe_online = html.escape(product_url, quote=True)
    safe_title = html.escape(title)
    safe_host = html.escape(host)
    safe_price = html.escape(price)
    card = f'''<!doctype html><html><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>{safe_title}</title><style>
html,body{{margin:0;min-height:100%;font-family:system-ui,-apple-system,sans-serif;background:#fff;color:#18202a}}
*{{box-sizing:border-box}}.card{{display:grid;grid-template-columns:minmax(130px,34%) 1fr;gap:16px;padding:16px;border:1px solid #d9dee7;border-radius:12px;background:#fff;min-height:180px}}
.image{{display:flex;align-items:center;justify-content:center;min-height:145px;background:#f4f6f8;border-radius:9px;overflow:hidden}}.image img{{width:100%;height:100%;max-height:220px;object-fit:contain}}
.info{{display:flex;min-width:0;flex-direction:column;justify-content:center}}h1{{font-size:18px;line-height:1.25;margin:0 0 7px}}.host{{font-size:13px;color:#667085;margin-bottom:8px}}.price{{font-size:17px;font-weight:700;margin-bottom:12px}}
.actions{{display:flex;flex-wrap:wrap;gap:8px}}a{{display:inline-block;padding:8px 11px;border-radius:8px;text-decoration:none;font-size:13px;font-weight:650}}.local{{background:#245fdb;color:#fff}}.online{{border:1px solid #aeb7c4;color:#27313d}}
@media(max-width:520px){{.card{{grid-template-columns:1fr}}.image{{min-height:160px}}}}
</style></head><body><article class="card"><div class="image"><img src="{image}" alt="{safe_title}"></div><div class="info"><h1>{safe_title}</h1><div class="host">{safe_host}</div><div class="price">{safe_price}</div><div class="actions"><a class="local" href="{product_href}" target="_top">Open archived product</a><a class="online" href="{safe_online}" target="_blank" rel="noopener">Open original online</a></div></div></article></body></html>'''
    try:
        card_entry.write_text(card, encoding="utf-8")
    except OSError:
        return None
    return {
        "ok": True, "reason": "generated static card from verified product snapshot",
        "size": card_entry.stat().st_size, "visible_text": len(title), "images": 1,
        "embedded_images": 1, "remote_active_resources": 0,
    }


def terminalize_singlefile_snapshot(
    entry: Path, online_url: str, log: LogFn, *,
    historical_timestamp: str | None = None,
) -> bool:
    try:
        original, encoding, _ = read_html_document(entry)
    except OSError as exc:
        log(f"Warning: could not read external snapshot {entry}: {exc}")
        return False
    text = TERMINAL_EXTERNAL_STYLE_RE.sub("", original)
    text = TERMINAL_EXTERNAL_RUNTIME_RE.sub("", text)
    banner_re = re.compile(r"(?is)<div\b[^>]*\bid=[\"']sitevault-snapshot-banner[\"'][^>]*>.*?</div\s*>")
    text = banner_re.sub("", text)

    # Enforce one-page depth in the HTML itself instead of depending only on
    # JavaScript. SingleFile normally inserts a restrictive CSP, and that CSP
    # can intentionally block an added inline click handler. Replacing each
    # ordinary navigation target with a local fragment makes the snapshot
    # terminal even when scripts are disabled. The original target is kept in
    # a data attribute for inspection and future repair.
    def terminal_anchor(match: re.Match[str]) -> str:
        tag = match.group(0)
        found = get_attribute(tag, "href")
        if not found:
            return tag
        href = html.unescape(found[0]).strip()
        if not href or href.startswith(("#", "data:", "mailto:", "tel:", "javascript:")):
            return tag
        tag = set_attribute(tag, "data-sitevault-online", href)
        tag = set_attribute(tag, "href", "#sitevault-snapshot-banner")
        tag = set_attribute(tag, "title", "Further navigation is disabled in this one-page offline snapshot")
        tag = remove_attribute(tag, "target")
        return tag

    text = A_OPEN_RE.sub(terminal_anchor, text)

    def terminal_form(match: re.Match[str]) -> str:
        tag = match.group(0)
        found = get_attribute(tag, "action")
        if found and found[0].strip():
            tag = set_attribute(tag, "data-sitevault-online-action", html.unescape(found[0]).strip())
        tag = set_attribute(tag, "action", "#sitevault-snapshot-banner")
        tag = set_attribute(tag, "method", "get")
        return tag

    text = re.sub(r"(?is)<form\b[^>]*>", terminal_form, text)
    safe_online = html.escape(online_url, quote=True)
    provenance = (
        f"Historical snapshot {html.escape(historical_timestamp)}"
        if historical_timestamp else "SiteVault one-page offline snapshot"
    )
    banner = f'''<div id="sitevault-snapshot-banner" style="position:sticky;top:0;z-index:2147483646;padding:9px 13px;background:#162033;color:#fff;font:13px/1.3 system-ui,sans-serif;box-shadow:0 2px 10px #0005">{provenance} · <a href="{safe_online}" target="_blank" rel="noopener" style="color:#9fc2ff;font-weight:700">Open original online</a></div>'''
    runtime = f'''<script id="sitevault-terminal-external-runtime">(()=>{{let t;function toast(){{let n=document.getElementById('sitevault-terminal-toast');if(!n){{n=document.createElement('div');n.id='sitevault-terminal-toast';n.textContent='This is a one-page offline snapshot. Further left-click navigation is disabled; use the original-online link in the banner.';document.body.appendChild(n)}}n.style.display='block';clearTimeout(t);t=setTimeout(()=>n.style.display='none',3800)}}document.addEventListener('click',e=>{{const a=e.target.closest&&e.target.closest('a[href]');if(!a||e.button!==0||a.closest('#sitevault-snapshot-banner'))return;const h=(a.getAttribute('href')||'').trim();if(!h||h.startsWith('#')||h.startsWith('data:'))return;e.preventDefault();e.stopImmediatePropagation();toast()}},true);document.addEventListener('submit',e=>{{e.preventDefault();e.stopImmediatePropagation();toast()}},true)}})();</script>'''
    style = '''<style id="sitevault-terminal-external-style">#sitevault-terminal-toast{position:fixed;z-index:2147483647;left:50%;bottom:1rem;transform:translateX(-50%);max-width:min(42rem,calc(100vw - 2rem));padding:.65rem .9rem;border:1px solid #778;border-radius:.6rem;background:#fff;color:#111;box-shadow:0 .4rem 1.5rem #0005;font:13px/1.35 system-ui,sans-serif;display:none}</style>'''
    head_close = re.search(r"(?is)</head\s*>", text)
    if head_close:
        text = text[:head_close.start()] + style + text[head_close.start():]
    else:
        text = style + text
    body_open = re.search(r"(?is)<body\b[^>]*>", text)
    if body_open:
        text = text[:body_open.end()] + banner + text[body_open.end():]
    else:
        text = banner + text
    body_close = re.search(r"(?is)</body\s*>", text)
    if body_close:
        text = text[:body_close.start()] + runtime + text[body_close.start():]
    else:
        text += runtime
    try:
        write_html_document(entry, text, encoding)
        return True
    except (OSError, UnicodeError) as exc:
        log(f"Warning: could not terminalize external snapshot {entry}: {exc}")
        return False


def _neutralize_historical_remote_resources(entry: Path) -> int:
    """Disable residual active internet dependencies in a historical snapshot."""
    try:
        text, encoding, _ = read_html_document(entry)
    except OSError:
        return 0
    changed = 0

    def strip_block(match: re.Match[str]) -> str:
        nonlocal changed
        opening = match.group(1)
        source = get_attribute(opening, "src")
        if source and re.match(r"(?i)^https?://", html.unescape(source[0]).strip()):
            changed += 1
            return ""
        return match.group(0)

    text = re.sub(r"(?is)(<script\b[^>]*>).*?</script\s*>", strip_block, text)
    text = re.sub(r"(?is)(<iframe\b[^>]*>).*?</iframe\s*>", strip_block, text)

    def strip_tag(match: re.Match[str]) -> str:
        nonlocal changed
        tag = match.group(0)
        name_match = re.match(r"(?is)<\s*([a-z0-9:-]+)", tag)
        name = name_match.group(1).lower() if name_match else ""
        remote = False
        for attribute in ("src", "href", "poster", "srcset"):
            found = get_attribute(tag, attribute)
            if not found:
                continue
            value = html.unescape(found[0]).strip()
            if re.search(r"(?i)(?:^|[\s,])https?://", value):
                tag = remove_attribute(tag, attribute)
                remote = True
                changed += 1
        if remote and name in {"link", "source", "track"}:
            return ""
        return tag

    text = re.sub(r"(?is)<(?:img|source|link|video|audio|track)\b[^>]*>", strip_tag, text)

    def strip_css_url(match: re.Match[str]) -> str:
        nonlocal changed
        changed += 1
        return "url()"

    text = re.sub(r"(?is)url\(\s*['\"]?https?://[^)'\"\s]+['\"]?\s*\)", strip_css_url, text)
    if changed:
        write_html_document(entry, text, encoding)
    return changed


def _run_singlefile_batch(
    command: Sequence[str], expected: list[Path], log: LogFn, progress: ProgressFn,
    controller: ProcessController | None, base: float = 0.30, span: float = 0.14,
    *, labels: Sequence[str] | None = None, workers: int = 1,
    error_file: Path | None = None,
) -> int:
    """Run a SingleFile URL batch while providing an independent heartbeat.

    SingleFile CLI can remain completely silent while Chromium is loading and
    serializing its first group of pages.  The previous UI therefore appeared
    frozen at the phase boundary (normally 30%) even though the browser workers
    were active.  We monitor committed output files and staging-directory
    activity instead of relying on SingleFile's stdout.
    """
    printable = " ".join(shlex.quote(str(part)) for part in command)
    log(f"$ {printable}")
    if controller and controller.cancel_event.is_set():
        return 130

    process = subprocess.Popen(
        [str(part) for part in command], stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        text=True, errors="replace", bufsize=1,
    )
    if controller:
        controller.register(process)

    lines: queue.Queue[str] = queue.Queue()

    def reader() -> None:
        assert process.stdout is not None
        for line in process.stdout:
            lines.put(line.rstrip())

    thread = threading.Thread(target=reader, daemon=True)
    thread.start()
    started = time.monotonic()
    last_done = -1
    last_heartbeat = 0.0
    last_status = 0.0
    last_activity = started
    last_staging_bytes = -1
    completed_seen: set[Path] = set()
    label_by_path = {
        path: str(labels[index])
        for index, path in enumerate(expected)
        if labels is not None and index < len(labels)
    }
    capture_dir = expected[0].parent if expected else None

    def short_bytes(value: int) -> str:
        amount = float(max(0, value))
        for unit in ("B", "KiB", "MiB", "GiB", "TiB"):
            if amount < 1024 or unit == "TiB":
                return f"{amount:.0f} {unit}" if unit == "B" else f"{amount:.1f} {unit}"
            amount /= 1024
        return f"{amount:.1f} TiB"

    def snapshot_state() -> tuple[list[Path], int, int]:
        complete: list[Path] = []
        committed_bytes = 0
        for path in expected:
            try:
                size = path.stat().st_size
            except OSError:
                continue
            if size > 256:
                complete.append(path)
                committed_bytes += size
        staging_bytes = committed_bytes
        if capture_dir and capture_dir.is_dir():
            staging_bytes = 0
            try:
                for candidate in capture_dir.iterdir():
                    try:
                        if candidate.is_file():
                            staging_bytes += candidate.stat().st_size
                    except OSError:
                        continue
            except OSError:
                staging_bytes = committed_bytes
        return complete, committed_bytes, staging_bytes

    def error_count() -> int:
        if not error_file or not error_file.is_file():
            return 0
        try:
            with error_file.open("r", encoding="utf-8", errors="replace") as handle:
                return sum(1 for line in handle if line.strip())
        except OSError:
            return 0

    log(
        "SingleFile may be silent while its first Chromium pages load and serialize. "
        "SiteVault will print a live heartbeat every 10 seconds."
    )
    log(
        "The first completed files can take up to about 3 minutes 30 seconds because "
        "each page has a 90-second load limit plus a 120-second capture limit."
    )

    try:
        while process.poll() is None:
            if controller and controller.cancel_event.is_set():
                process.terminate()

            while True:
                try:
                    line = lines.get_nowait()
                except queue.Empty:
                    break
                clean = strip_ansi(line).strip()
                if clean:
                    log("[SingleFile] " + clean)

            now = time.monotonic()
            complete, committed_bytes, staging_bytes = snapshot_state()
            done = len(complete)
            if done != last_done or staging_bytes != last_staging_bytes:
                last_activity = now
                last_staging_bytes = staging_bytes

            newly_complete = [path for path in complete if path not in completed_seen]
            for path in newly_complete:
                completed_seen.add(path)
                label = label_by_path.get(path, path.name)
                try:
                    size_text = short_bytes(path.stat().st_size)
                except OSError:
                    size_text = "saved"
                log(
                    f"[SingleFile] Completed {len(completed_seen)} of {len(expected)}: "
                    f"{label} ({size_text})"
                )

            elapsed = max(0.1, now - started)
            eta = None
            if done >= 2 and done < len(expected):
                rate = done / elapsed
                if rate > 0:
                    eta = (len(expected) - done) / rate

            idle_for = max(0.0, now - last_activity)
            details = [
                f"{done} of {len(expected)} pages saved",
                f"{workers} Chromium worker{'s' if workers != 1 else ''} configured",
                f"{format_seconds(elapsed)} elapsed",
                f"{short_bytes(staging_bytes)} staged",
            ]
            errors = error_count()
            if errors:
                details.append(f"{errors} error record{'s' if errors != 1 else ''}")
            if done == 0:
                details.append("waiting for the first page to finish")
            if idle_for >= 180:
                details.append(
                    "no committed output recently; workers may be waiting for network-idle or a page timeout"
                )

            # Keep the GUI visibly alive even before the first output exists.
            if now - last_status >= 1.0 or done != last_done:
                emit_progress(
                    progress,
                    base + span * (done / max(1, len(expected))),
                    "Capturing external pages",
                    " · ".join(details),
                    eta=eta,
                    indeterminate=(done == 0),
                )
                last_status = now

            if now - last_heartbeat >= 10.0 or done != last_done:
                heartbeat = " · ".join(details)
                if eta is not None:
                    heartbeat += f" · estimated {format_seconds(eta)} remaining"
                log("[SingleFile heartbeat] " + heartbeat)
                last_heartbeat = now

            last_done = done
            time.sleep(0.25)

        thread.join(timeout=2)
        while True:
            try:
                line = lines.get_nowait()
            except queue.Empty:
                break
            clean = strip_ansi(line).strip()
            if clean:
                log("[SingleFile] " + clean)

        # Report any files that appeared between the final polling iteration
        # and process exit.
        complete, _, _ = snapshot_state()
        for path in complete:
            if path not in completed_seen:
                completed_seen.add(path)
                label = label_by_path.get(path, path.name)
                log(f"[SingleFile] Completed {len(completed_seen)} of {len(expected)}: {label}")
        return int(process.wait())
    finally:
        if controller:
            controller.unregister(process)


def _old_external_manifest(root: Path) -> dict[str, object]:
    path = root / EXTERNAL_MANIFEST
    try:
        value = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
        return value if isinstance(value, dict) else {}
    except (OSError, json.JSONDecodeError):
        return {}


def archive_external_pages(
    config: CreateConfig,
    log: LogFn,
    progress: ProgressFn,
    controller: ProcessController | None,
) -> dict[str, object]:
    root = resolve_siteone_export_root(config.output)
    limit = max(0, int(getattr(config, "external_limit", 0) or 0))
    workers = max(1, min(12, int(getattr(config, "external_workers", 3) or 3)))
    discovered = discover_external_page_links(root, config.url, limit, log)
    urls = augment_embed_product_urls(discovered)
    if not urls:
        log("No direct external pages were found to archive.")
        return {"strategy": SINGLEFILE_STRATEGY, "pages": {}, "changed_html": []}

    singlefile = resolve_singlefile_command(log)
    browser = find_chromium_binary()
    if not browser:
        raise RuntimeError("Chrome/Chromium was not found. Install Chromium or set SITEVAULT_BROWSER to its executable.")
    old_manifest = _old_external_manifest(root)
    old_strategy = str(old_manifest.get("strategy", ""))
    old_pages = old_manifest.get("pages", {}) if isinstance(old_manifest.get("pages"), dict) else {}
    legacy_migration = old_strategy != SINGLEFILE_STRATEGY
    final_dir = root / SINGLEFILE_ARCHIVE_DIR
    if legacy_migration:
        capture_dir = root / f"{SINGLEFILE_STAGING_PREFIX}{os.getpid()}-{int(time.time())}"
        if capture_dir.exists():
            shutil.rmtree(capture_dir)
        capture_dir.mkdir(parents=True)
        log("Migrating external snapshots from SiteOne to self-contained SingleFile captures.")
    else:
        capture_dir = final_dir
        capture_dir.mkdir(parents=True, exist_ok=True)

    total = len(urls)
    visible_count = len(discovered)
    auxiliary = total - visible_count
    log(
        f"SingleFile queue: {visible_count} discovered external URL(s)"
        + (f" plus {auxiliary} product-page helper URL(s) for embedded cards" if auxiliary else "")
        + f"; {workers} Chromium worker(s)."
    )
    if workers >= 8:
        log(
            f"High-concurrency warning: {workers} SingleFile workers can mean {workers} full "
            "Chromium page sessions at once. This is substantially heavier than the old SiteOne "
            "worker setting; 4–6 is usually a better balance of speed, memory use, and rate-limit risk."
        )

    pages: dict[str, object] = {}
    queued: list[str] = []
    for url in urls:
        filename = singlefile_filename(url)
        existing_entry: Path | None = None
        old_info = old_pages.get(url)
        if not legacy_migration and isinstance(old_info, dict) and isinstance(old_info.get("entry"), str):
            candidate = root / str(old_info["entry"])
            if candidate.is_file():
                quality = validate_singlefile_snapshot(candidate, url)
                if quality.get("ok"):
                    existing_entry = candidate
                    pages[url] = {
                        "status": "ok", "requested_url": url,
                        "resolved_url": str(old_info.get("resolved_url") or url),
                        "output": str(candidate.parent.relative_to(root)),
                        "entry": str(candidate.relative_to(root)), "reused": True,
                        "archiver": "SingleFile", "quality": quality,
                    }
        if existing_entry is None:
            # Version 4.0.3 does not spend another full strict-capture pass on
            # URLs that a completed 4.0.2+ quality audit already rejected.
            # Carry the failure forward so the separate visual-fallback pass
            # can handle it immediately. New URLs and entries without a prior
            # quality result still receive the preferred interactive capture.
            prior_version = str(old_manifest.get("version", ""))
            if (
                not legacy_migration
                and isinstance(old_info, dict)
                and old_info.get("status") != "ok"
                and prior_version in {"4.0.2", "4.0.3"}
                and isinstance(old_info.get("quality"), dict)
            ):
                pages[url] = dict(old_info)
                pages[url]["carried_forward_for_visual_fallback"] = True
            else:
                queued.append(url)

    reused_ok_count = sum(
        1 for info in pages.values()
        if isinstance(info, dict) and info.get("status") == "ok" and info.get("reused")
    )
    carried_failure_count = sum(
        1 for info in pages.values()
        if isinstance(info, dict) and info.get("carried_forward_for_visual_fallback")
    )
    if reused_ok_count:
        log(f"Reusing {reused_ok_count} verified self-contained external snapshot(s).")
    if carried_failure_count:
        log(
            f"Skipping redundant strict recapture for {carried_failure_count} page(s) already rejected by "
            "the previous quality audit; they will go directly to the visual fallback pass."
        )

    if queued:
        requested_workers = min(workers, len(queued))
        effective_workers = min(requested_workers, SINGLEFILE_SAFE_WORKER_CAP)
        batch_size = effective_workers
        batch_count = (len(queued) + batch_size - 1) // batch_size
        if requested_workers > effective_workers:
            log(
                f"SingleFile memory-safety cap: {requested_workers} workers were requested, but "
                f"SiteVault will use {effective_workers} concurrent Chromium pages per rolling batch. "
                "SingleFile's standalone process has one shared JavaScript heap, so 8–12 pages in "
                "one process can exhaust that heap regardless of total system RAM."
            )
        log(
            f"Rolling-batch capture: {len(queued)} URL(s) in {batch_count} batch(es) of up to "
            f"{batch_size}. Each batch exits after saving its pages so SingleFile releases its heap."
        )

        processed = 0
        for batch_index in range(batch_count):
            if controller and controller.cancel_event.is_set():
                if legacy_migration:
                    shutil.rmtree(capture_dir, ignore_errors=True)
                return old_manifest

            batch_urls = queued[batch_index * batch_size:(batch_index + 1) * batch_size]
            batch_tag = f"{batch_index + 1:04d}"
            urls_file = capture_dir / f".sitevault-singlefile-batch-{batch_tag}.urls.txt"
            error_file = capture_dir / f".sitevault-singlefile-batch-{batch_tag}.errors.log"
            urls_file.write_text(
                "\n".join(_singlefile_urls_file_line(url) for url in batch_urls) + "\n",
                encoding="utf-8",
            )
            expected = [capture_dir / singlefile_filename(url) for url in batch_urls]
            command = singlefile + [
                f"--urls-file={urls_file}",
                f"--output-directory={capture_dir}",
            ] + _singlefile_capture_options(
                browser, workers=min(effective_workers, len(batch_urls)), error_file=error_file,
            )
            phase_base = 0.30 + 0.14 * (processed / max(1, len(queued)))
            phase_span = 0.14 * (len(batch_urls) / max(1, len(queued)))
            log(
                f"SingleFile batch {batch_index + 1} of {batch_count}: "
                f"capturing {len(batch_urls)} page(s)."
            )
            result = _run_singlefile_batch(
                command, expected, log, progress, controller,
                base=phase_base, span=phase_span, labels=batch_urls,
                workers=min(effective_workers, len(batch_urls)), error_file=error_file,
            )
            if result == 130 or (controller and controller.cancel_event.is_set()):
                if legacy_migration:
                    shutil.rmtree(capture_dir, ignore_errors=True)
                return old_manifest
            if result != 0:
                log(
                    f"SingleFile batch {batch_index + 1} exited with status {result}. "
                    "Any missing/partial pages will be retried one at a time in a fresh process."
                )

            # A crash in a multi-page SingleFile process can occur before any
            # output is committed. Retry only missing/partial results in an
            # isolated one-URL process; this guarantees the JavaScript heap is
            # released between difficult pages.
            retry_urls: list[str] = []
            for url, entry in zip(batch_urls, expected):
                quality = validate_singlefile_snapshot(entry, url)
                if not quality.get("ok") and _singlefile_retryable_failure(quality):
                    retry_urls.append(url)

            for retry_index, url in enumerate(retry_urls, start=1):
                entry = capture_dir / singlefile_filename(url)
                try:
                    entry.unlink(missing_ok=True)
                except OSError:
                    pass
                retry_error = capture_dir / (
                    f".sitevault-singlefile-batch-{batch_tag}-retry-{retry_index:02d}.errors.log"
                )
                retry_command = singlefile + [
                    url,
                    str(entry),
                    "--filename-conflict-action=overwrite",
                ] + _singlefile_capture_options(browser, workers=1, error_file=retry_error)
                log(
                    f"SingleFile isolated retry {retry_index} of {len(retry_urls)} "
                    f"for batch {batch_index + 1}: {url}"
                )
                retry_result = _run_singlefile_batch(
                    retry_command, [entry], log, progress, controller,
                    base=phase_base, span=phase_span, labels=[url], workers=1,
                    error_file=retry_error,
                )
                if retry_result == 130 or (controller and controller.cancel_event.is_set()):
                    if legacy_migration:
                        shutil.rmtree(capture_dir, ignore_errors=True)
                    return old_manifest
                if retry_result != 0:
                    log(f"SingleFile isolated retry exited with status {retry_result}: {url}")

            for url in batch_urls:
                entry = capture_dir / singlefile_filename(url)
                quality = validate_singlefile_snapshot(entry, url)
                if quality.get("ok"):
                    if bool(getattr(config, "terminal_external_pages", True)):
                        terminalize_singlefile_snapshot(entry, url, log)
                    quality = validate_singlefile_snapshot(entry, url)
                status = "ok" if quality.get("ok") else "failed"
                pages[url] = {
                    "status": status, "requested_url": url, "resolved_url": url,
                    "output": str(entry.parent.relative_to(root)) if not legacy_migration else SINGLEFILE_ARCHIVE_DIR,
                    "entry": str(entry.relative_to(root)) if not legacy_migration and status == "ok" else None,
                    "reused": False, "archiver": "SingleFile", "quality": quality,
                }
                if status == "ok":
                    log(f"Captured self-contained external page: {url}")
                else:
                    try:
                        entry.unlink(missing_ok=True)
                    except OSError:
                        pass
                    log(f"External page stays online-only: {url} — {quality.get('reason')}")

            processed += len(batch_urls)
            emit_progress(
                progress,
                0.30 + 0.14 * (processed / max(1, len(queued))),
                "Capturing external pages",
                f"Completed rolling batch {batch_index + 1} of {batch_count} · "
                f"{processed} of {len(queued)} URLs processed",
            )

        # These control/error files are useful during a running batch but not
        # part of the finished offline archive.
        for control_file in capture_dir.glob(".sitevault-singlefile-batch-*"):
            try:
                control_file.unlink()
            except OSError:
                pass

    # Replace WordPress embed captures with stable SiteVault cards whenever the
    # corresponding verified product page contains an embedded product image.
    temporary_entries: dict[str, Path] = {}
    for url, info in pages.items():
        if not isinstance(info, dict) or info.get("status") != "ok":
            continue
        if legacy_migration:
            candidate = capture_dir / singlefile_filename(url)
        else:
            entry_value = info.get("entry")
            candidate = (root / str(entry_value)) if isinstance(entry_value, str) else capture_dir / singlefile_filename(url)
        if candidate.is_file():
            for alias in external_url_aliases(url, config.url):
                temporary_entries[alias] = candidate

    generated_cards = 0
    for embed_url in [url for url in urls if external_product_url_for_embed(url)]:
        product_url = external_product_url_for_embed(embed_url)
        if not product_url:
            continue
        product_entry = external_mapping_lookup(temporary_entries, product_url, config.url)
        if not product_entry:
            continue
        card_entry = capture_dir / singlefile_filename(embed_url)
        quality = generate_static_embed_card(embed_url, product_url, product_entry, card_entry)
        if quality:
            pages[embed_url] = {
                "status": "ok", "requested_url": embed_url, "resolved_url": embed_url,
                "output": SINGLEFILE_ARCHIVE_DIR if legacy_migration else str(card_entry.parent.relative_to(root)),
                "entry": None if legacy_migration else str(card_entry.relative_to(root)),
                "reused": False, "archiver": "SiteVault static card", "quality": quality,
            }
            generated_cards += 1
    if generated_cards:
        log(f"Generated {generated_cards} self-contained local shop card(s) from verified product snapshots.")

    success_count = sum(1 for info in pages.values() if isinstance(info, dict) and info.get("status") == "ok")
    if legacy_migration:
        if success_count == 0:
            shutil.rmtree(capture_dir, ignore_errors=True)
            raise RuntimeError("SingleFile did not produce any verified external snapshots; the existing external archive was left untouched.")
        timestamp = dt.datetime.now().strftime("%Y%m%d-%H%M%S")
        backup_dir = root.parent / f"{root.name}-offline_external.siteone-backup-{timestamp}"
        if final_dir.exists():
            final_dir.rename(backup_dir)
            old_manifest_path = root / EXTERNAL_MANIFEST
            if old_manifest_path.is_file():
                try:
                    shutil.copy2(old_manifest_path, backup_dir / "sitevault-external-manifest-v3.json")
                except OSError:
                    pass
        capture_dir.rename(final_dir)
        log(f"Preserved the previous SiteOne external archive at: {backup_dir}")
        for url, info in pages.items():
            if not isinstance(info, dict) or info.get("status") != "ok":
                continue
            entry = final_dir / singlefile_filename(url)
            info["output"] = str(final_dir.relative_to(root))
            info["entry"] = str(entry.relative_to(root)) if entry.is_file() else None
            if not info["entry"]:
                info["status"] = "failed"
                quality = info.get("quality") if isinstance(info.get("quality"), dict) else {}
                quality["ok"] = False
                quality["reason"] = "verified staging file was not present after migration"
                info["quality"] = quality

    failed_count = sum(1 for info in pages.values() if isinstance(info, dict) and info.get("status") != "ok")
    manifest = {
        "application": APP_NAME, "version": APP_VERSION,
        "generated_at": dt.datetime.now(dt.timezone.utc).isoformat(),
        "strategy": SINGLEFILE_STRATEGY, "external_limit": limit,
        "workers": min(workers, total),
        "effective_singlefile_workers": min(workers, SINGLEFILE_SAFE_WORKER_CAP, total),
        "terminal_external_pages": bool(getattr(config, "terminal_external_pages", True)),
        "pages": pages, "successful": success_count, "failed": failed_count,
        "changed_html": [],
    }
    (root / EXTERNAL_MANIFEST).write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    log(f"SingleFile external archive: {success_count} verified local page(s); {failed_count} online-only fallback(s).")
    return manifest


def audit_external_snapshot_quality(root: Path, log: LogFn) -> list[str]:
    manifest = _old_external_manifest(root)
    pages = manifest.get("pages", {}) if isinstance(manifest.get("pages"), dict) else {}
    failures: list[str] = []
    verified = 0
    for url, info in pages.items():
        if not isinstance(url, str) or not isinstance(info, dict):
            continue
        entry_value = info.get("entry")
        if info.get("status") != "ok" or not isinstance(entry_value, str):
            failures.append(f"{url}: {info.get('quality', {}).get('reason', 'not archived') if isinstance(info.get('quality'), dict) else 'not archived'}")
            continue
        entry = root / entry_value
        quality = validate_singlefile_snapshot(entry, url)
        if quality.get("ok") or info.get("archiver") == "SiteVault static card":
            verified += 1
        else:
            failures.append(f"{url}: {quality.get('reason')}")
    if failures:
        log(f"External snapshot quality audit: {verified} verified; {len(failures)} remain online-only or failed validation.")
        for item in failures[:12]:
            log("  " + item)
        if len(failures) > 12:
            log(f"  … and {len(failures) - 12} more")
    else:
        log(f"External snapshot quality audit: OK ({verified} self-contained page(s) verified).")
    return failures


def build_siteone_command(config: CreateConfig, log: LogFn = console_log) -> list[str]:
    prefix = resolve_siteone_command(config.siteone_binary, log)
    help_text = probe_siteone_help(prefix, log)
    command = prefix + [f"--url={config.url}", f"--offline-export-dir={config.output}"]
    append_siteone_option(command, help_text, "--offline-export-remove-unwanted-code=0", log,
                          "Compatibility: this SiteOne build cannot preserve all embedded code.")
    append_siteone_option(command, help_text, "--allowed-domain-for-external-files=*", log,
                          "Compatibility: this SiteOne build cannot explicitly download all external assets.")
    append_siteone_option(command, help_text, "--force-relative-urls", log,
                          "Compatibility: canonical URL normalization is unavailable.")
    append_siteone_option(command, help_text, "--ignore-store-file-error", log,
                          "Compatibility: file-store error tolerance is unavailable.")
    # Fresh crawl without stale HTTP bodies when supported.
    if siteone_option_supported(help_text, "--no-cache"):
        command.append("--no-cache")
    elif siteone_option_supported(help_text, "--http-cache-dir"):
        command.append("--http-cache-dir=off")
    if config.use_browser:
        append_siteone_option(command, help_text, "--browser", log,
                              "Compatibility: browser rendering is unavailable; using normal HTTP crawling.")
    if config.preserve_url_structure:
        append_siteone_option(command, help_text, "--offline-export-preserve-url-structure", log,
                              "Compatibility: preserved URL folders are unavailable.")
    if config.ignore_robots:
        append_siteone_option(command, help_text, "--ignore-robots-txt", log,
                              "Compatibility: ignoring robots.txt is unavailable.")
    external_depth = int(getattr(config, "external_depth", 0) or 0)
    setattr(config, "_external_strategy", "off")
    if external_depth == 1:
        setattr(config, "_external_strategy", "singlefile")
        log(
            "External links: direct foreign pages will be captured as isolated, bounded one-page jobs. "
            "Links inside each archived page stay terminal."
        )
    command += config.siteone_args
    return command


def create_siteone_export(
    config: CreateConfig,
    log: LogFn = console_log,
    progress: ProgressFn = console_progress,
    controller: ProcessController | None = None,
) -> int:
    if not re.match(r"(?i)^https?://", config.url.strip()):
        log("Error: enter a complete URL beginning with http:// or https://")
        return 1
    config.output = config.output.expanduser().resolve()
    config.output.mkdir(parents=True, exist_ok=True)
    emit_progress(progress, 0.01, "Preflight", "Checking SiteOne, yt-dlp, and FFmpeg")
    command = build_siteone_command(config, log)
    external_strategy = str(getattr(config, "_external_strategy", "off"))
    main_span = 0.26 if external_strategy == "singlefile" else 0.39
    emit_progress(progress, 0.04, "Mirroring website", "Starting SiteOne Crawler", indeterminate=True)
    result = run_siteone_process(
        command, log, progress, controller,
        progress_base=0.04, progress_span=main_span, phase="Mirroring website",
    )
    if result == 130:
        return 130
    if result != 0:
        log(f"SiteOne Crawler exited with status {result}.")
        if count_html_files(config.output, limit=1) == 0:
            return result
        log("A partial export exists; media localization will continue.")
    if external_strategy == "singlefile":
        archive_external_pages(config, log, progress, controller)
        if controller and controller.cancel_event.is_set():
            return 130
    emit_progress(progress, 0.44, "Mirror complete", "Scanning for localizable media")
    patch = config.patch or PatchConfig(root=config.output)
    patch.root = config.output
    patch.existing_only = False
    patch_result = patch_siteone_export(patch, log, progress, controller)
    root = resolve_siteone_export_root(config.output)
    repair_primary_module_assets(root, config.url, bool(patch.backup), log)
    repair_external_archive_asset_aliases(root, log)
    external_mapping = load_external_mapping(root)
    refresh_external_product_cards(root, config.url, external_mapping, log)
    decorate_external_embeds(root, config.url, external_mapping, bool(patch.backup), log)
    decorate_site_links(
        root, config.url, external_mapping,
        str(getattr(config, "link_preference", "local")),
        bool(patch.backup), log,
    )
    target_failures = audit_external_local_targets(root, log)
    link_contract_failures = audit_primary_link_contract(root, config.url, external_mapping, log)
    external_failures = audit_external_snapshot_quality(root, log)
    write_project_manifest(root, config)
    base_result = patch_result if patch_result else result
    all_link_failures = target_failures + link_contract_failures
    final_result = 2 if (external_failures or all_link_failures) and base_result == 0 else base_result
    detail = (
        f"{len(external_failures)} external page(s) remain online-only; {len(all_link_failures)} link-contract issue(s)"
        if (external_failures or all_link_failures) else "Mirror verification finished"
    )
    emit_progress(progress, 1.0, "Completed with warnings" if final_result == 2 else "Complete", detail, eta=0)
    return final_result


def repair_existing_export(
    config: CreateConfig,
    patch: PatchConfig,
    log: LogFn = console_log,
    progress: ProgressFn = console_progress,
    controller: ProcessController | None = None,
) -> int:
    config.output = config.output.expanduser().resolve()
    root = resolve_siteone_export_root(config.output)
    if int(getattr(config, "external_depth", 0) or 0) == 1:
        if bool(getattr(config, "retry_external_failures_only", False)):
            log("External linked-page repair: RETRY ONLINE-ONLY PAGES — existing verified archives will be preserved.")
            recover_online_only_external_pages(config, log, progress, controller)
        else:
            log("External linked-page repair: ENABLED — starting the isolated bounded capture engine before media patching.")
            archive_external_pages(config, log, progress, controller)
        if controller and controller.cancel_event.is_set():
            return 130
    else:
        log("External linked-page repair: DISABLED — existing external pages will only be audited, not recaptured.")
    code = patch_siteone_export(patch, log, progress, controller)
    if code == 130:
        return code
    repair_primary_module_assets(root, config.url, bool(patch.backup), log)
    repair_external_archive_asset_aliases(root, log)
    external_mapping = load_external_mapping(root)
    refresh_external_product_cards(root, config.url, external_mapping, log)
    decorate_external_embeds(root, config.url, external_mapping, bool(patch.backup), log)
    decorate_site_links(
        root, config.url, external_mapping,
        str(getattr(config, "link_preference", "local")),
        bool(patch.backup), log,
    )
    target_failures = audit_external_local_targets(root, log)
    link_contract_failures = audit_primary_link_contract(root, config.url, external_mapping, log)
    external_failures = audit_external_snapshot_quality(root, log)
    write_project_manifest(root, config)
    all_link_failures = target_failures + link_contract_failures
    final_result = 2 if (external_failures or all_link_failures) and code == 0 else code
    detail = (
        f"{len(external_failures)} external page(s) remain online-only; {len(all_link_failures)} link-contract issue(s)"
        if (external_failures or all_link_failures) else "Mirror verification finished"
    )
    emit_progress(progress, 1.0, "Completed with warnings" if final_result == 2 else "Complete", detail, eta=0)
    return final_result


def detect_dark_mode() -> bool:
    # KDE: use actual window background color when available.
    kdeglobals = Path.home() / ".config" / "kdeglobals"
    try:
        parser = configparser.ConfigParser(interpolation=None)
        parser.optionxform = str
        parser.read(kdeglobals, encoding="utf-8")
        value = parser.get("Colors:Window", "BackgroundNormal", fallback="")
        match = re.match(r"\s*(\d+)\s*,\s*(\d+)\s*,\s*(\d+)", value)
        if match:
            r, g, b = map(int, match.groups())
            luminance = (0.2126 * r + 0.7152 * g + 0.0722 * b) / 255
            return luminance < 0.48
        scheme = parser.get("General", "ColorScheme", fallback="").lower()
        if scheme:
            return any(word in scheme for word in ("dark", "black", "night", "breeze-dark"))
    except (OSError, configparser.Error):
        pass
    for command in (
        ["gsettings", "get", "org.gnome.desktop.interface", "color-scheme"],
        ["gsettings", "get", "org.gnome.desktop.interface", "gtk-theme"],
    ):
        if shutil.which(command[0]):
            try:
                value = subprocess.check_output(command, text=True, stderr=subprocess.DEVNULL, timeout=1).lower()
                if "dark" in value:
                    return True
                if value.strip() and "default" not in value:
                    return False
            except (subprocess.SubprocessError, OSError):
                pass
    theme = os.environ.get("GTK_THEME", "").lower()
    return "dark" in theme


def launch_gui() -> int:
    try:
        import tkinter as tk
        import tkinter.font as tkfont
        from tkinter import filedialog, messagebox, scrolledtext, ttk
    except ImportError:
        print("Tkinter is required. On Arch install it with: sudo pacman -S --needed tk", file=sys.stderr)
        return 1

    class SiteVaultApp:
        def __init__(self, root: tk.Tk) -> None:
            self.root = root
            root.title(f"{APP_NAME} {APP_VERSION}")
            screen_w = max(1100, root.winfo_screenwidth())
            screen_h = max(800, root.winfo_screenheight())
            window_w = min(1320, max(1120, screen_w - 100))
            window_h = min(960, max(840, screen_h - 120))
            pos_x = max(0, (screen_w - window_w) // 2)
            pos_y = max(0, (screen_h - window_h) // 2)
            root.geometry(f"{window_w}x{window_h}+{pos_x}+{pos_y}")
            root.minsize(min(1080, window_w), min(800, window_h))
            self.events: queue.Queue[tuple[str, object]] = queue.Queue()
            self.controller: ProcessController | None = None
            self.worker: threading.Thread | None = None
            self.preview_server: ThreadingHTTPServer | None = None
            self.preview_thread: threading.Thread | None = None
            self.preview_url = ""
            self.last_export_root: Path | None = None
            self.dark = detect_dark_mode()
            self.progress_samples: deque[tuple[float, float]] = deque(maxlen=60)
            self.progress_started = 0.0
            self.argument_help_boxes: list[object] = []

            self.mode = tk.StringVar(value="create")
            self.url = tk.StringVar(value="")
            self.output_dir = tk.StringVar(value=str(Path.home() / "Websites" / "offline-site" / "site-mirror"))
            self.siteone_binary = tk.StringVar(value=find_siteone_binary())
            self.max_height = tk.StringVar(value="1080")
            self.cookies_browser = tk.StringVar(value="firefox")
            self.subtitle_mode = tk.StringVar(value="All manual/original subtitles")
            self.subtitle_custom = tk.StringVar(value="en-orig,en,ja,-live_chat")
            self.use_browser = tk.BooleanVar(value=True)
            self.preserve_structure = tk.BooleanVar(value=True)
            self.ignore_robots = tk.BooleanVar(value=False)
            self.backup = tk.BooleanVar(value=True)
            self.recode_mp4 = tk.BooleanVar(value=False)
            self.external_depth = tk.StringVar(value="One linked page")
            self.external_limit = tk.StringVar(value="0")
            self.external_workers = tk.StringVar(value="3")
            self.terminal_external_pages = tk.BooleanVar(value=True)
            self.clean_external_rebuild = tk.BooleanVar(value=True)
            self.external_recovery = tk.StringVar(value="Live browser + public web archive")
            self.retry_external_failures_only = tk.BooleanVar(value=False)
            self.link_preference = tk.StringVar(value="Prefer offline copies")
            self.siteone_extra = tk.StringVar()
            self.ytdlp_extra = tk.StringVar(value="--sleep-requests 1")
            self.status = tk.StringVar(value="Ready")
            self.detail = tk.StringVar(value="Create a complete offline mirror with verified local video players.")
            self.percent_text = tk.StringVar(value="0%")
            self.eta_text = tk.StringVar(value="")
            self.dependency_text = tk.StringVar(value="")

            self._apply_theme()
            self._build_ui()
            self._update_mode()
            self._update_subtitle_controls()
            self._refresh_dependencies()
            root.protocol("WM_DELETE_WINDOW", self._close)
            root.after(100, self._poll)
            root.after(2500, self._watch_theme)

        def _palette(self) -> dict[str, str]:
            return ({
                "bg": "#17191d", "card": "#22252a", "input": "#2c3036", "fg": "#f3f5f7",
                "muted": "#aab1bc", "accent": "#5b8cff", "accent_hover": "#77a1ff", "border": "#353a42",
                "danger": "#e66a73", "success": "#57c48d",
            } if self.dark else {
                "bg": "#f3f5f8", "card": "#ffffff", "input": "#ffffff", "fg": "#20242a",
                "muted": "#667085", "accent": "#356ae6", "accent_hover": "#2858c8", "border": "#d9dee7",
                "danger": "#c9434e", "success": "#21865a",
            })

        def _apply_theme(self) -> None:
            p = self._palette()
            self.root.configure(bg=p["bg"])
            style = ttk.Style(self.root)
            try:
                style.theme_use("clam")
            except tk.TclError:
                pass
            default_font = tkfont.nametofont("TkDefaultFont")
            default_font.configure(size=10)
            heading = default_font.copy(); heading.configure(size=19, weight="bold")
            subheading = default_font.copy(); subheading.configure(size=11)
            style.configure("TFrame", background=p["bg"])
            style.configure("Card.TFrame", background=p["card"], relief="solid", borderwidth=1)
            style.configure("TLabel", background=p["bg"], foreground=p["fg"])
            style.configure("Card.TLabel", background=p["card"], foreground=p["fg"])
            style.configure("Muted.TLabel", background=p["bg"], foreground=p["muted"])
            style.configure("CardMuted.TLabel", background=p["card"], foreground=p["muted"])
            style.configure("Title.TLabel", background=p["bg"], foreground=p["fg"], font=heading)
            style.configure("Subtitle.TLabel", background=p["bg"], foreground=p["muted"], font=subheading)
            style.configure("TEntry", fieldbackground=p["input"], foreground=p["fg"], bordercolor=p["border"], insertcolor=p["fg"], padding=8)
            style.configure("TCombobox", fieldbackground=p["input"], background=p["input"], foreground=p["fg"], arrowcolor=p["fg"], bordercolor=p["border"], padding=6)
            style.map("TCombobox", fieldbackground=[("readonly", p["input"])], foreground=[("readonly", p["fg"])])
            style.configure("TButton", padding=(12, 8), background=p["card"], foreground=p["fg"], bordercolor=p["border"])
            style.map("TButton", background=[("active", p["input"])])
            style.configure("Accent.TButton", background=p["accent"], foreground="#ffffff", bordercolor=p["accent"], padding=(18, 10))
            style.map("Accent.TButton", background=[("active", p["accent_hover"]), ("disabled", p["border"])])
            style.configure("Danger.TButton", foreground=p["danger"])
            style.configure("TCheckbutton", background=p["card"], foreground=p["fg"])
            style.map("TCheckbutton", background=[("active", p["card"])])
            style.configure("TRadiobutton", background=p["card"], foreground=p["fg"])
            style.configure("Horizontal.TProgressbar", troughcolor=p["border"], background=p["accent"], bordercolor=p["border"], lightcolor=p["accent"], darkcolor=p["accent"])
            style.configure("TNotebook", background=p["bg"], borderwidth=0)
            style.configure("TNotebook.Tab", background=p["card"], foreground=p["muted"], padding=(14, 8))
            style.map("TNotebook.Tab", background=[("selected", p["input"])], foreground=[("selected", p["fg"])])
            if hasattr(self, "log_box"):
                self.log_box.configure(bg=p["input"], fg=p["fg"], insertbackground=p["fg"], selectbackground=p["accent"], relief="flat")
            for box in getattr(self, "argument_help_boxes", []):
                try:
                    box.configure(
                        bg=p["input"], fg=p["fg"], insertbackground=p["fg"],
                        selectbackground=p["accent"], relief="flat",
                    )
                except tk.TclError:
                    pass

        def _watch_theme(self) -> None:
            new = detect_dark_mode()
            if new != self.dark:
                self.dark = new
                self._apply_theme()
            self.root.after(2500, self._watch_theme)

        def _card(self, parent, padding=16):
            frame = ttk.Frame(parent, style="Card.TFrame", padding=padding)
            return frame

        def _help_text_box(self, parent, content: str):
            box = scrolledtext.ScrolledText(
                parent, wrap="word", font=("monospace", 9), borderwidth=0,
                padx=14, pady=12, undo=False,
            )
            box.insert("1.0", content)
            box.configure(state="disabled")
            box.pack(fill="both", expand=True)
            self.argument_help_boxes.append(box)
            return box

        def _build_argument_tabs(self, siteone_tab, ytdlp_tab) -> None:
            siteone_controls = self._card(siteone_tab, padding=14)
            siteone_controls.pack(fill="x", pady=(0, 10))
            siteone_controls.columnconfigure(1, weight=1)
            ttk.Label(
                siteone_controls, text="Extra SiteOne arguments",
                style="Card.TLabel", font=("TkDefaultFont", 11, "bold"),
            ).grid(row=0, column=0, columnspan=2, sticky="w", pady=(0, 7))
            ttk.Label(
                siteone_controls,
                text="Optional additions for the primary-site crawl only. SiteVault supplies the external SiteOne and Browsertrix arguments automatically.",
                style="CardMuted.TLabel", wraplength=980,
            ).grid(row=1, column=0, columnspan=2, sticky="w", pady=(0, 8))
            ttk.Label(siteone_controls, text="Arguments", style="CardMuted.TLabel").grid(row=2, column=0, sticky="w")
            self.siteone_extra_entry = ttk.Entry(siteone_controls, textvariable=self.siteone_extra)
            self.siteone_extra_entry.grid(row=2, column=1, sticky="ew", padx=(12, 0))
            siteone_help = self._card(siteone_tab, padding=0)
            siteone_help.pack(fill="both", expand=True)
            self._help_text_box(siteone_help, SITEONE_ARGUMENT_HELP)

            ytdlp_controls = self._card(ytdlp_tab, padding=14)
            ytdlp_controls.pack(fill="x", pady=(0, 10))
            ytdlp_controls.columnconfigure(1, weight=1)
            ttk.Label(
                ytdlp_controls, text="Extra yt-dlp arguments",
                style="Card.TLabel", font=("TkDefaultFont", 11, "bold"),
            ).grid(row=0, column=0, columnspan=2, sticky="w", pady=(0, 7))
            ttk.Label(ytdlp_controls, text="Arguments", style="CardMuted.TLabel").grid(row=1, column=0, sticky="w", pady=4)
            self.ytdlp_extra_entry = ttk.Entry(ytdlp_controls, textvariable=self.ytdlp_extra)
            self.ytdlp_extra_entry.grid(row=1, column=1, sticky="ew", padx=(12, 0), pady=4)
            ttk.Label(ytdlp_controls, text="Custom subtitle expression", style="CardMuted.TLabel").grid(row=2, column=0, sticky="w", pady=4)
            self.subtitle_custom_help_entry = ttk.Entry(ytdlp_controls, textvariable=self.subtitle_custom)
            self.subtitle_custom_help_entry.grid(row=2, column=1, sticky="ew", padx=(12, 0), pady=4)
            ttk.Label(
                ytdlp_controls,
                text="This field is synchronized with Mirror setup and is used only when Subtitles is set to Custom.",
                style="CardMuted.TLabel", wraplength=980,
            ).grid(row=3, column=0, columnspan=2, sticky="w", pady=(5, 0))
            ytdlp_help = self._card(ytdlp_tab, padding=0)
            ytdlp_help.pack(fill="both", expand=True)
            self._help_text_box(ytdlp_help, YTDLP_ARGUMENT_HELP)

        def _build_ui(self) -> None:
            outer = ttk.Frame(self.root, padding=18)
            outer.pack(fill="both", expand=True)
            header = ttk.Frame(outer)
            header.pack(fill="x")
            ttk.Label(header, text="SiteVault", style="Title.TLabel").pack(anchor="w")
            ttk.Label(header, text="Fast SiteOne mirrors, bounded external-page archives, optional WACZ replay, and verified local YouTube playback.", style="Subtitle.TLabel").pack(anchor="w", pady=(1, 14))

            self.tabs = ttk.Notebook(outer)
            self.tabs.pack(fill="both", expand=True)
            setup_tab = ttk.Frame(self.tabs, padding=(0, 12, 0, 0))
            siteone_tab = ttk.Frame(self.tabs, padding=(0, 12, 0, 0))
            ytdlp_tab = ttk.Frame(self.tabs, padding=(0, 12, 0, 0))
            log_tab = ttk.Frame(self.tabs, padding=(0, 12, 0, 0))
            self.tabs.add(setup_tab, text="Mirror setup")
            self.tabs.add(siteone_tab, text="SiteOne arguments")
            self.tabs.add(ytdlp_tab, text="yt-dlp arguments")
            self.tabs.add(log_tab, text="Activity log")
            self._build_argument_tabs(siteone_tab, ytdlp_tab)

            workflow = self._card(setup_tab)
            workflow.pack(fill="x", pady=(0, 10))
            ttk.Label(workflow, text="Workflow", style="Card.TLabel", font=("TkDefaultFont", 11, "bold")).grid(row=0, column=0, columnspan=4, sticky="w", pady=(0, 8))
            ttk.Radiobutton(workflow, text="Create a new mirror", variable=self.mode, value="create", command=self._update_mode).grid(row=1, column=0, sticky="w")
            ttk.Radiobutton(workflow, text="Update or repair an existing mirror", variable=self.mode, value="patch", command=self._update_mode).grid(row=1, column=1, sticky="w", padx=(24, 0))

            source = self._card(setup_tab)
            source.pack(fill="x", pady=(0, 10))
            source.columnconfigure(1, weight=1)
            ttk.Label(source, text="Source and destination", style="Card.TLabel", font=("TkDefaultFont", 11, "bold")).grid(row=0, column=0, columnspan=3, sticky="w", pady=(0, 8))
            ttk.Label(source, text="Website URL", style="CardMuted.TLabel").grid(row=1, column=0, sticky="w", pady=5)
            self.url_entry = ttk.Entry(source, textvariable=self.url)
            self.url_entry.grid(row=1, column=1, columnspan=2, sticky="ew", padx=(12, 0), pady=5)
            ttk.Label(source, text="Mirror folder", style="CardMuted.TLabel").grid(row=2, column=0, sticky="w", pady=5)
            ttk.Entry(source, textvariable=self.output_dir).grid(row=2, column=1, sticky="ew", padx=(12, 8), pady=5)
            ttk.Button(source, text="Browse", command=self._browse_output).grid(row=2, column=2, pady=5)
            ttk.Label(source, text="SiteOne CLI or AppImage", style="CardMuted.TLabel").grid(row=3, column=0, sticky="w", pady=5)
            self.binary_entry = ttk.Entry(source, textvariable=self.siteone_binary)
            self.binary_entry.grid(row=3, column=1, sticky="ew", padx=(12, 8), pady=5)
            self.binary_button = ttk.Button(source, text="Browse", command=self._browse_binary)
            self.binary_button.grid(row=3, column=2, pady=5)

            options = self._card(setup_tab)
            options.pack(fill="x", pady=(0, 10))
            for c in (1, 3): options.columnconfigure(c, weight=1)
            ttk.Label(options, text="Archive options", style="Card.TLabel", font=("TkDefaultFont", 11, "bold")).grid(row=0, column=0, columnspan=4, sticky="w", pady=(0, 8))
            ttk.Label(options, text="Video quality", style="CardMuted.TLabel").grid(row=1, column=0, sticky="w", pady=5)
            ttk.Combobox(options, textvariable=self.max_height, values=("480", "720", "1080", "1440", "2160"), state="readonly", width=12).grid(row=1, column=1, sticky="w", padx=(12, 20), pady=5)
            ttk.Label(options, text="YouTube cookies", style="CardMuted.TLabel").grid(row=1, column=2, sticky="w", pady=5)
            ttk.Combobox(options, textvariable=self.cookies_browser, values=("None", "firefox", "chrome", "chromium", "brave", "edge"), state="readonly", width=14).grid(row=1, column=3, sticky="w", padx=(12, 0), pady=5)
            ttk.Label(options, text="External linked pages", style="CardMuted.TLabel").grid(row=2, column=0, sticky="w", pady=5)
            self.external_combo = ttk.Combobox(options, textvariable=self.external_depth, values=("Off", "One linked page"), state="readonly", width=18)
            self.external_combo.grid(row=2, column=1, sticky="w", padx=(12, 20), pady=5)
            ttk.Label(options, text="Maximum external links (0 = all)", style="CardMuted.TLabel").grid(row=2, column=2, sticky="w", pady=5)
            ttk.Spinbox(options, from_=0, to=100000, textvariable=self.external_limit, width=8).grid(row=2, column=3, sticky="w", padx=(12, 0), pady=5)
            ttk.Label(options, text="Parallel external page jobs (1–4)", style="CardMuted.TLabel").grid(row=3, column=0, sticky="w", pady=5)
            ttk.Spinbox(options, from_=1, to=4, textvariable=self.external_workers, width=8).grid(row=3, column=1, sticky="w", padx=(12, 20), pady=5)
            ttk.Checkbutton(
                options,
                text="Make each archived external page terminal (disable deeper left-click navigation)",
                variable=self.terminal_external_pages,
            ).grid(row=3, column=2, columnspan=2, sticky="w", pady=4)
            ttk.Label(options, text="Difficult-page recovery", style="CardMuted.TLabel").grid(row=4, column=0, sticky="w", pady=5)
            ttk.Combobox(
                options, textvariable=self.external_recovery,
                values=("Live browser + public web archive", "Live browser only", "SiteOne only"),
                state="readonly", width=30,
            ).grid(row=4, column=1, sticky="w", padx=(12, 20), pady=5)
            ttk.Checkbutton(
                options,
                text="Retry only online-only external pages (reuse every working page and all videos)",
                variable=self.retry_external_failures_only,
            ).grid(row=4, column=2, columnspan=2, sticky="w", pady=4)
            ttk.Checkbutton(
                options,
                text="Clean rebuild external archive (preserve the main mirror and all local videos)",
                variable=self.clean_external_rebuild,
            ).grid(row=5, column=0, columnspan=4, sticky="w", pady=4)
            ttk.Label(options, text="Browser recovery records only each exact linked page. If the live page is gone or returns an error, the optional public-archive step locates a historical snapshot and stores that replay locally with its source and date. Retry-only mode does not recrawl successful pages.", style="CardMuted.TLabel", wraplength=1000).grid(row=6, column=0, columnspan=4, sticky="w", pady=(0, 6))
            ttk.Label(options, text="Default external-link behavior", style="CardMuted.TLabel").grid(row=7, column=0, sticky="w", pady=5)
            ttk.Combobox(options, textvariable=self.link_preference, values=("Prefer offline copies", "Ask each time", "Prefer original online"), state="readonly", width=22).grid(row=7, column=1, sticky="w", padx=(12, 20), pady=5)
            ttk.Label(options, text="Internal navigation always stays local. Archived external links keep both addresses and use this preference; right-click always offers an explicit choice.", style="CardMuted.TLabel", wraplength=580).grid(row=7, column=2, columnspan=2, sticky="w", pady=5)
            ttk.Checkbutton(options, text="Render the primary SiteOne mirror in Chromium when supported", variable=self.use_browser).grid(row=8, column=0, columnspan=2, sticky="w", pady=4)
            ttk.Checkbutton(options, text="Preserve directory-style URLs", variable=self.preserve_structure).grid(row=8, column=2, columnspan=2, sticky="w", pady=4)
            ttk.Label(options, text="Subtitles", style="CardMuted.TLabel").grid(row=9, column=0, sticky="w", pady=5)
            self.subtitle_combo = ttk.Combobox(
                options, textvariable=self.subtitle_mode,
                values=("All manual/original subtitles", "English", "Japanese", "English + Japanese", "All automatic translations (high risk)", "Custom", "None"),
                state="readonly", width=20,
            )
            self.subtitle_combo.grid(row=9, column=1, sticky="w", padx=(12, 20), pady=5)
            ttk.Label(options, text="Custom yt-dlp language expression", style="CardMuted.TLabel").grid(row=9, column=2, sticky="w", pady=5)
            self.subtitle_custom_entry = ttk.Entry(options, textvariable=self.subtitle_custom)
            self.subtitle_custom_entry.grid(row=9, column=3, sticky="ew", padx=(12, 0), pady=5)
            self.subtitle_combo.bind("<<ComboboxSelected>>", lambda _event: self._update_subtitle_controls())
            ttk.Checkbutton(options, text="Back up modified HTML", variable=self.backup).grid(row=10, column=0, columnspan=2, sticky="w", pady=4)
            ttk.Checkbutton(options, text="Recode incompatible video to MP4", variable=self.recode_mp4).grid(row=10, column=2, columnspan=2, sticky="w", pady=4)

            advanced = self._card(setup_tab, padding=10)
            advanced.pack(fill="x", pady=(0, 10))
            ttk.Label(
                advanced,
                text="Advanced command fields and plain-language examples are available in the SiteOne arguments and yt-dlp arguments tabs.",
                style="CardMuted.TLabel", wraplength=1000,
            ).pack(anchor="w")

            progress_card = self._card(setup_tab)
            progress_card.pack(fill="x")
            top = ttk.Frame(progress_card, style="Card.TFrame")
            top.pack(fill="x")
            ttk.Label(top, textvariable=self.status, style="Card.TLabel", font=("TkDefaultFont", 11, "bold")).pack(side="left")
            ttk.Label(top, textvariable=self.percent_text, style="Card.TLabel", font=("TkDefaultFont", 11, "bold")).pack(side="right")
            self.progressbar = ttk.Progressbar(progress_card, maximum=100, mode="determinate")
            self.progressbar.pack(fill="x", pady=(10, 7))
            info = ttk.Frame(progress_card, style="Card.TFrame")
            info.pack(fill="x")
            ttk.Label(info, textvariable=self.detail, style="CardMuted.TLabel").pack(side="left")
            ttk.Label(info, textvariable=self.eta_text, style="CardMuted.TLabel").pack(side="right")
            ttk.Label(progress_card, textvariable=self.dependency_text, style="CardMuted.TLabel").pack(anchor="w", pady=(9, 0))
            buttons = ttk.Frame(progress_card, style="Card.TFrame")
            buttons.pack(fill="x", pady=(12, 0))
            self.start_button = ttk.Button(buttons, text="Create mirror", style="Accent.TButton", command=self._start)
            self.start_button.pack(side="left")
            self.cancel_button = ttk.Button(buttons, text="Cancel", style="Danger.TButton", command=self._cancel, state="disabled")
            self.cancel_button.pack(side="left", padx=(8, 0))
            self.preview_button = ttk.Button(buttons, text="Open preview", command=self._preview, state="disabled")
            self.preview_button.pack(side="right")
            self.folder_button = ttk.Button(buttons, text="Open folder", command=self._open_folder, state="disabled")
            self.folder_button.pack(side="right", padx=(0, 8))

            log_card = self._card(log_tab)
            log_card.pack(fill="both", expand=True)
            self.log_box = scrolledtext.ScrolledText(log_card, wrap="word", font=("monospace", 9), borderwidth=0)
            self.log_box.pack(fill="both", expand=True)
            self.log_box.configure(state="disabled")
            self._apply_theme()

        def _browse_output(self) -> None:
            selected = filedialog.askdirectory(initialdir=str(Path(self.output_dir.get()).expanduser().parent))
            if selected: self.output_dir.set(selected)

        def _browse_binary(self) -> None:
            selected = filedialog.askopenfilename(title="Select SiteOne CLI or AppImage")
            if selected:
                self.siteone_binary.set(selected)
                self._refresh_dependencies()

        def _update_subtitle_controls(self) -> None:
            custom = self.subtitle_mode.get() == "Custom"
            state = "normal" if custom else "disabled"
            self.subtitle_custom_entry.configure(state=state)
            if hasattr(self, "subtitle_custom_help_entry"):
                self.subtitle_custom_help_entry.configure(state=state)

        def _subtitle_selection(self) -> tuple[str | None, bool]:
            mode = self.subtitle_mode.get()
            presets: dict[str, tuple[str | None, bool]] = {
                "All manual/original subtitles": ("all,-live_chat", False),
                "English": ("en-orig,en,-live_chat", True),
                "Japanese": ("ja,-live_chat", True),
                "English + Japanese": ("en-orig,en,ja,-live_chat", True),
                "All automatic translations (high risk)": ("all,-live_chat", True),
                "None": (None, False),
            }
            if mode == "Custom":
                value = self.subtitle_custom.get().strip()
                if not value:
                    raise ValueError("Enter a yt-dlp subtitle-language expression, or choose None.")
                return value, True
            return presets.get(mode, ("all,-live_chat", False))

        def _update_mode(self) -> None:
            create = self.mode.get() == "create"
            # URL is also used to preserve original internal addresses during repair.
            self.url_entry.configure(state="normal")
            self.binary_entry.configure(state="normal")
            self.binary_button.configure(state="normal")
            self.siteone_extra_entry.configure(state="normal")
            self.start_button.configure(text="Create mirror" if create else "Repair media and link archives")

        def _refresh_dependencies(self) -> None:
            states = []
            states.append("yt-dlp ✓" if shutil.which("yt-dlp") else "yt-dlp missing")
            states.append("FFmpeg ✓" if shutil.which("ffmpeg") and shutil.which("ffprobe") else "FFmpeg missing")
            siteone = self.siteone_binary.get().strip()
            states.append("SiteOne ✓" if (siteone and command_exists(siteone)) else "SiteOne not selected")
            states.append("Current SiteOne ✓" if find_modern_siteone_binary(quiet=True) else "Current SiteOne missing")
            states.append("Browsertrix optional ✓" if find_browsertrix_runtime() else "Browsertrix optional")
            states.append("Chromium ✓" if find_chromium_binary() else "Chromium missing")
            self.dependency_text.set("   •   ".join(states))

        def _validate(self) -> tuple[CreateConfig | None, PatchConfig]:
            output_text = self.output_dir.get().strip()
            if not output_text: raise ValueError("Choose a mirror folder.")
            output = Path(output_text).expanduser()
            if not shutil.which("yt-dlp"): raise ValueError("yt-dlp is missing. Install it with: sudo pacman -S --needed yt-dlp")
            if not shutil.which("ffmpeg") or not shutil.which("ffprobe"): raise ValueError("FFmpeg is missing. Install it with: sudo pacman -S --needed ffmpeg")
            cookies = self.cookies_browser.get()
            subtitle_langs, auto_subtitles = self._subtitle_selection()
            patch = PatchConfig(
                root=output,
                max_height=int(self.max_height.get()),
                sub_langs=subtitle_langs,
                auto_subtitles=auto_subtitles,
                cookies_from_browser=None if cookies == "None" else cookies,
                recode_mp4=self.recode_mp4.get(),
                backup=self.backup.get(),
                yt_dlp_args=shlex.split(self.ytdlp_extra.get()) if self.ytdlp_extra.get().strip() else [],
                existing_only=False,
            )
            url = self.url.get().strip()
            if not re.match(r"(?i)^https?://", url):
                raise ValueError("Enter the original website URL beginning with http:// or https://.")
            binary = self.siteone_binary.get().strip()
            external_enabled = self.external_depth.get() == "One linked page"
            if self.mode.get() == "create":
                if not binary or not command_exists(binary):
                    raise ValueError("Select a working SiteOne CLI or AppImage.")
            if external_enabled:
                if not find_modern_siteone_binary(quiet=True):
                    raise ValueError("The current SiteOne Crawler is missing. Re-run SiteVault install.sh or sitevault-install-siteone-current.")
                if self.use_browser.get() and not find_chromium_binary():
                    raise ValueError("Chrome/Chromium is missing. Install Chromium or set SITEVAULT_BROWSER.")
            if self.mode.get() != "create" and not resolve_siteone_export_root(output).is_dir():
                raise ValueError("The selected mirror folder does not exist.")
            create_cfg = CreateConfig(
                url=url, output=output, siteone_binary=binary, use_browser=self.use_browser.get(),
                preserve_url_structure=self.preserve_structure.get(), ignore_robots=self.ignore_robots.get(),
                siteone_args=shlex.split(self.siteone_extra.get()) if self.siteone_extra.get().strip() else [], patch=patch,
            )
            create_cfg.external_depth = 1 if external_enabled else 0
            try:
                external_limit = int(self.external_limit.get())
            except ValueError as exc:
                raise ValueError("Maximum external links must be a whole number; use 0 for all.") from exc
            if external_limit < 0:
                raise ValueError("Maximum external links cannot be negative; use 0 for all.")
            create_cfg.external_limit = external_limit
            try:
                external_workers = int(self.external_workers.get())
            except ValueError as exc:
                raise ValueError("Parallel external page jobs must be a whole number.") from exc
            if external_workers < 1 or external_workers > 4:
                raise ValueError("Parallel external page jobs must be between 1 and 4.")
            create_cfg.external_workers = external_workers
            create_cfg.terminal_external_pages = bool(self.terminal_external_pages.get())
            create_cfg.clean_external_rebuild = bool(self.clean_external_rebuild.get() and self.mode.get() != "create")
            recovery_modes = {
                "Live browser + public web archive": "live-history",
                "Live browser only": "live",
                "SiteOne only": "off",
            }
            create_cfg.external_recovery = recovery_modes.get(self.external_recovery.get(), "live-history")
            create_cfg.retry_external_failures_only = bool(
                self.retry_external_failures_only.get() and self.mode.get() != "create"
            )
            if create_cfg.retry_external_failures_only:
                create_cfg.clean_external_rebuild = False
            link_modes = {
                "Prefer offline copies": "local",
                "Ask each time": "ask",
                "Prefer original online": "online",
            }
            create_cfg.link_preference = link_modes.get(self.link_preference.get(), "local")
            setattr(create_cfg, "_repair_only", self.mode.get() != "create")
            return create_cfg, patch

        def _append_log(self, text: str) -> None:
            self.log_box.configure(state="normal")
            self.log_box.insert("end", text + "\n")
            self.log_box.see("end")
            self.log_box.configure(state="disabled")

        def _log(self, text: str) -> None: self.events.put(("log", text))
        def _progress(self, current: int, total: int, message: object) -> None: self.events.put(("progress", (current, total, message)))

        def _start(self) -> None:
            if self.worker and self.worker.is_alive(): return
            try:
                create_cfg, patch = self._validate()
            except Exception as exc:
                messagebox.showerror(APP_NAME, str(exc)); return
            output = Path(self.output_dir.get()).expanduser()
            if create_cfg and getattr(create_cfg, "_repair_only", False) and int(getattr(create_cfg, "external_depth", 0) or 0) != 1:
                existing_manifest = _old_external_manifest(resolve_siteone_export_root(output))
                existing_strategy = str(existing_manifest.get("strategy", ""))
                if existing_strategy and existing_strategy != SITEONE_HYBRID_STRATEGY:
                    proceed = messagebox.askyesno(
                        APP_NAME,
                        "External linked pages are set to Off, but this mirror contains an older external archive. "
                        "Continuing will NOT rebuild Ape Canyon, Rock N Rescue, Rock N Arbor, product pages, or cards.\n\n"
                        "Continue with external repair disabled?",
                    )
                    if not proceed:
                        self.external_depth.set("One linked page")
                        return
            if create_cfg and getattr(create_cfg, "_repair_only", False) and bool(getattr(create_cfg, "clean_external_rebuild", False)):
                proceed = messagebox.askyesno(
                    APP_NAME,
                    "Clean rebuild will preserve the primary mirrored website and offline_media videos. "
                    "It will build and validate a replacement external archive in staging, then delete only old generated "
                    "external archives/backups/staging data/cards and the external manifest before committing the replacement.\n\n"
                    "Continue with the clean external rebuild?",
                )
                if not proceed:
                    return
            if create_cfg and not getattr(create_cfg, "_repair_only", False) and output.exists() and any(output.iterdir()):
                if not messagebox.askyesno(APP_NAME, "The destination is not empty. For a clean rebuild, delete or choose an empty folder. Continue anyway?"):
                    return
            self.log_box.configure(state="normal"); self.log_box.delete("1.0", "end"); self.log_box.configure(state="disabled")
            self.progressbar.stop(); self.progressbar.configure(mode="determinate", value=0)
            self.percent_text.set("0%"); self.eta_text.set(""); self.status.set("Starting"); self.detail.set("Running preflight checks")
            self.start_button.configure(state="disabled"); self.cancel_button.configure(state="normal")
            self.preview_button.configure(state="disabled"); self.folder_button.configure(state="disabled")
            self.controller = ProcessController(); self.progress_samples.clear(); self.progress_started = time.monotonic()

            def work() -> None:
                try:
                    if create_cfg and getattr(create_cfg, "_repair_only", False):
                        code = repair_existing_export(create_cfg, patch, self._log, self._progress, self.controller)
                        root = resolve_siteone_export_root(create_cfg.output)
                    elif create_cfg:
                        code = create_siteone_export(create_cfg, self._log, self._progress, self.controller)
                        root = resolve_siteone_export_root(create_cfg.output)
                    else:
                        code = patch_siteone_export(patch, self._log, self._progress, self.controller)
                        root = resolve_siteone_export_root(patch.root)
                    self.events.put(("done", (code, root)))
                except Exception as exc:
                    details = traceback.format_exc()
                    self.events.put(("log", details.rstrip()))
                    self.events.put(("error", f"{type(exc).__name__}: {exc}"))
            self.worker = threading.Thread(target=work, daemon=True); self.worker.start()

        def _cancel(self) -> None:
            if self.controller:
                self.status.set("Cancelling"); self.controller.cancel()

        def _update_progress(self, current: int, total: int, message: object) -> None:
            pct = max(0.0, min(100.0, current * 100.0 / total if total else 0.0))
            info = message if isinstance(message, dict) else {"phase": str(message), "detail": ""}
            indeterminate = bool(info.get("indeterminate"))
            if indeterminate:
                if str(self.progressbar["mode"]) != "indeterminate":
                    self.progressbar.configure(mode="indeterminate"); self.progressbar.start(12)
                self.percent_text.set("Estimating…")
            else:
                if str(self.progressbar["mode"]) != "determinate":
                    self.progressbar.stop(); self.progressbar.configure(mode="determinate")
                self.progressbar["value"] = pct; self.percent_text.set(f"{pct:.0f}%")
            self.status.set(str(info.get("phase", "Working")))
            self.detail.set(str(info.get("detail", "")))
            eta = info.get("eta")
            phase = str(info.get("phase", ""))
            if isinstance(eta, (int, float)) and eta > 0:
                self.eta_text.set(f"About {format_seconds(eta)} remaining")
            elif phase == "Localizing videos":
                self.eta_text.set("Calibrating stable download ETA…")
            elif indeterminate:
                self.eta_text.set("ETA appears after the first measurable output")
            else:
                now = time.monotonic(); self.progress_samples.append((now, pct))
                samples = [s for s in self.progress_samples if now - s[0] <= 60]
                if len(samples) >= 3 and samples[-1][1] > samples[0][1] + 0.8:
                    rate = (samples[-1][1] - samples[0][1]) / (samples[-1][0] - samples[0][0])
                    estimate = (100 - pct) / rate if rate > 0 else None
                    self.eta_text.set(f"About {format_seconds(estimate)} remaining" if estimate else "")
                elif pct >= 100:
                    self.eta_text.set("Finished")

        def _poll(self) -> None:
            try:
                while True:
                    kind, payload = self.events.get_nowait()
                    if kind == "log": self._append_log(str(payload))
                    elif kind == "progress": self._update_progress(*payload)  # type: ignore[arg-type]
                    elif kind == "done":
                        code, root = payload  # type: ignore[misc]
                        self.progressbar.stop(); self.progressbar.configure(mode="determinate")
                        self.start_button.configure(state="normal"); self.cancel_button.configure(state="disabled")
                        self.last_export_root = root
                        if root.is_dir(): self.preview_button.configure(state="normal"); self.folder_button.configure(state="normal")
                        if code == 0:
                            self.progressbar["value"] = 100; self.percent_text.set("100%"); self.status.set("Mirror ready"); self.detail.set("The website and local video players passed verification.")
                            messagebox.showinfo(APP_NAME, "The offline mirror is ready and passed its local-media audit.")
                        elif code == 2:
                            self.status.set("Completed with warnings")
                            summary = "The mirror completed with warnings."
                            try:
                                ext_manifest = _old_external_manifest(root)
                                ok_count = int(ext_manifest.get("successful", 0) or 0)
                                failed_count = int(ext_manifest.get("failed", 0) or 0)
                                if ok_count or failed_count:
                                    summary += f"\n\nExternal pages: {ok_count} local; {failed_count} online-only or rejected."
                            except Exception:
                                pass
                            summary += "\n\nReview the Activity log and sitevault-external-manifest.json."
                            messagebox.showwarning(APP_NAME, summary)
                        elif code == 130: self.status.set("Cancelled")
                        else: self.status.set(f"Stopped with error {code}")
                    elif kind == "error":
                        self.progressbar.stop(); self.start_button.configure(state="normal"); self.cancel_button.configure(state="disabled")
                        self.status.set("Error"); self._append_log(str(payload)); messagebox.showerror(APP_NAME, str(payload))
            except queue.Empty: pass
            self.root.after(100, self._poll)

        def _preview(self) -> None:
            root = self.last_export_root or resolve_siteone_export_root(Path(self.output_dir.get()).expanduser())
            if not root.is_dir(): messagebox.showerror(APP_NAME, "The mirror folder does not exist."); return
            if self.preview_server is None:
                port = find_free_port()
                app = self
                class Handler(RangeHTTPRequestHandler):
                    def __init__(self, *args: object, **kwargs: object) -> None: super().__init__(*args, directory=str(root), **kwargs)
                    def log_message(self, fmt: str, *args: object) -> None:
                        message = fmt % args
                        if " 404 " in message or " 500 " in message: app.events.put(("log", "Preview: " + message))
                self.preview_server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
                self.preview_thread = threading.Thread(target=self.preview_server.serve_forever, daemon=True); self.preview_thread.start()
                self.preview_url = f"http://127.0.0.1:{port}/"; self._append_log(f"Preview server: {self.preview_url}")
            webbrowser.open(self.preview_url)

        def _open_folder(self) -> None:
            root = self.last_export_root or resolve_siteone_export_root(Path(self.output_dir.get()).expanduser())
            if not root.is_dir(): messagebox.showerror(APP_NAME, "The mirror folder does not exist."); return
            if shutil.which("xdg-open"): subprocess.Popen(["xdg-open", str(root)])

        def _close(self) -> None:
            if self.controller: self.controller.cancel()
            if self.preview_server: self.preview_server.shutdown(); self.preview_server.server_close()
            self.root.destroy()

    root = tk.Tk(); SiteVaultApp(root); root.mainloop(); return 0


def add_patch_options(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--media-dir", default=DEFAULT_MEDIA_DIR)
    parser.add_argument("--max-height", type=int, default=1080)
    parser.add_argument("--sub-langs", default="all,-live_chat")
    parser.add_argument("--auto-subtitles", action="store_true", help="Also request automatically generated/translated captions")
    parser.add_argument("--no-subtitles", action="store_true")
    parser.add_argument("--cookies-from-browser")
    parser.add_argument("--recode-mp4", action="store_true")
    parser.add_argument("--no-backup", action="store_true")
    parser.add_argument("--yt-dlp-arg", action="append", default=[])


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=APP_NAME)
    parser.add_argument("--version", action="version", version=APP_VERSION)
    subs = parser.add_subparsers(dest="command")
    subs.add_parser("gui")
    patch = subs.add_parser("patch"); patch.add_argument("root"); add_patch_options(patch)
    create = subs.add_parser("create"); create.add_argument("url"); create.add_argument("output")
    create.add_argument("--siteone-binary", default=find_siteone_binary()); create.add_argument("--no-browser", action="store_true")
    create.add_argument("--preserve-url-structure", action="store_true"); create.add_argument("--ignore-robots", action="store_true")
    create.add_argument("--external-depth", type=int, choices=(0, 1), default=0)
    create.add_argument("--external-limit", type=int, default=0, help="Maximum direct external links; 0 archives all")
    create.add_argument("--external-workers", type=int, default=3, help="Parallel isolated external page jobs (1-4)")
    create.add_argument("--allow-deeper-external-clicks", action="store_true", help="Do not disable left-click navigation inside archived external snapshots")
    create.add_argument("--clean-external-rebuild", action="store_true", help="Stage a fresh isolated external archive and remove old generated external data only after validation")
    create.add_argument("--external-recovery", choices=("off", "live", "live-history"), default="live-history",
                        help="Fallback for pages SiteOne cannot archive")
    create.add_argument("--retry-external-failures-only", action="store_true",
                        help="Reuse the existing external archive and retry only online-only pages")
    create.add_argument("--link-mode", choices=("local", "ask", "online"), default="local")
    create.add_argument("--siteone-arg", action="append", default=[])
    add_patch_options(create)
    recover = subs.add_parser("recover-external", help="Retry only unresolved external pages in an existing mirror")
    recover.add_argument("root")
    recover.add_argument("--url", required=True, help="Original primary website URL")
    recover.add_argument("--workers", type=int, default=3, choices=(1, 2, 3, 4))
    recover.add_argument(
        "--recovery", choices=("live", "live-history", "history-upgrade", "viewer-upgrade"),
        default="live-history",
        help="Recovery ladder; viewer-upgrade replaces obsolete blank WACZ viewers",
    )
    recover.add_argument("--link-mode", choices=("local", "ask", "online"), default="local")
    serve = subs.add_parser("serve"); serve.add_argument("root"); serve.add_argument("--bind", default="127.0.0.1"); serve.add_argument("--port", type=int, default=DEFAULT_PORT)
    return parser


def patch_config_from_args(args: argparse.Namespace, root: Path) -> PatchConfig:
    return PatchConfig(root=root, media_dir=args.media_dir, max_height=args.max_height,
                       sub_langs=None if args.no_subtitles else args.sub_langs,
                       auto_subtitles=bool(getattr(args, "auto_subtitles", False)),
                       cookies_from_browser=args.cookies_from_browser, recode_mp4=args.recode_mp4,
                       backup=not args.no_backup, yt_dlp_args=args.yt_dlp_arg or [], existing_only=False)


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.command in (None, "gui"): return launch_gui()
    try:
        if args.command == "patch": return patch_siteone_export(patch_config_from_args(args, Path(args.root)))
        if args.command == "create":
            patch = patch_config_from_args(args, Path(args.output))
            cfg = CreateConfig(url=args.url, output=Path(args.output), siteone_binary=args.siteone_binary,
                               use_browser=not args.no_browser, preserve_url_structure=args.preserve_url_structure,
                               ignore_robots=args.ignore_robots, siteone_args=args.siteone_arg or [], patch=patch)
            cfg.external_depth = args.external_depth
            cfg.external_limit = max(0, int(args.external_limit))
            cfg.external_workers = max(1, min(4, int(args.external_workers)))
            cfg.terminal_external_pages = not args.allow_deeper_external_clicks
            cfg.clean_external_rebuild = bool(args.clean_external_rebuild)
            cfg.external_recovery = str(args.external_recovery)
            cfg.retry_external_failures_only = bool(args.retry_external_failures_only)
            cfg.link_preference = args.link_mode
            return create_siteone_export(cfg)
        if args.command == "recover-external":
            root = Path(args.root).expanduser().resolve()
            cfg = CreateConfig(url=args.url, output=root, siteone_binary="")
            cfg.external_depth = 1
            cfg.external_workers = args.workers
            cfg.external_recovery = args.recovery
            cfg.retry_external_failures_only = True
            cfg.link_preference = args.link_mode
            recover_online_only_external_pages(cfg, console_log, console_progress, None)
            root = resolve_siteone_export_root(root)
            mapping = load_external_mapping(root)
            refresh_external_product_cards(root, cfg.url, mapping, console_log)
            decorate_external_embeds(root, cfg.url, mapping, True, console_log)
            decorate_site_links(root, cfg.url, mapping, cfg.link_preference, True, console_log)
            targets = audit_external_local_targets(root, console_log)
            contract = audit_primary_link_contract(root, cfg.url, mapping, console_log)
            write_project_manifest(root, cfg)
            return 2 if targets or contract else 0
        if args.command == "serve": return serve_directory(Path(args.root), args.bind, args.port)
    except RuntimeError as exc:
        print(f"Error: {exc}", file=sys.stderr); return 1
    return 2


# ---------------------------------------------------------------------------
# SiteVault 4.0.3 external visual-fallback layer
# ---------------------------------------------------------------------------
# SingleFile can faithfully serialize many pages, but some stores display an
# image in Chromium while refusing SingleFile's later resource fetch. Other
# pages return a small anti-bot shell to a clean headless profile. Version
# 4.0.3 keeps strict HTML validation, then performs a separate screenshot-based
# capture for rejected pages. The fallback is still one page deep and fully
# local; it is deliberately labeled as a visual snapshot rather than silently
# claiming that an interactive page was preserved.

_archive_external_pages_v402 = archive_external_pages
_validate_singlefile_snapshot_v402 = validate_singlefile_snapshot

_SITEVAULT_NORMAL_UA = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/150.0.0.0 Safari/537.36"
)


def validate_singlefile_snapshot(path: Path, requested_url: str) -> dict[str, object]:
    """Validate captures while reporting challenge pages before size failures."""
    result: dict[str, object] = {
        "ok": False, "reason": "missing output", "size": 0, "visible_text": 0,
        "images": 0, "embedded_images": 0, "remote_active_resources": 0,
    }
    if not path.is_file():
        return result
    try:
        data = path.read_bytes()
    except OSError as exc:
        result["reason"] = f"read error: {exc}"
        return result
    result["size"] = len(data)
    text = data.decode("utf-8", errors="replace")
    visible = _html_visible_text(text)
    result["visible_text"] = len(visible)
    lower = (visible + " " + text[:300000]).lower()
    marker = next((item for item in SINGLEFILE_FAILURE_MARKERS if item in lower), None)
    if marker:
        result["reason"] = f"browser challenge/error page detected ({marker})"
        return result
    if len(data) < 1800:
        result["reason"] = f"capture is only {len(data)} bytes"
        return result
    is_embed = bool(re.search(r"(?i)/embed/?$", urlsplit(requested_url).path or ""))
    min_text = 18 if is_embed else 100
    if len(visible) < min_text:
        result["reason"] = f"too little rendered text ({len(visible)} characters)"
        return result
    image_tags = len(re.findall(r"(?is)<img\b", text))
    embedded_images = len(re.findall(r"(?i)data:image/", text))
    result["images"] = image_tags
    result["embedded_images"] = embedded_images
    remote_resources = _active_remote_resource_urls(text)
    result["remote_active_resources"] = len(remote_resources)
    result["remote_resource_examples"] = remote_resources[:8]
    if remote_resources:
        result["reason"] = f"{len(remote_resources)} active image/style/script/frame resource(s) still require internet"
        return result
    path_lower = (urlsplit(requested_url).path or "").lower()
    expects_product_image = "/product/" in path_lower or "/products/" in path_lower or is_embed
    if expects_product_image and embedded_images == 0:
        result["reason"] = "product/card capture contains no embedded image"
        return result
    if image_tags and embedded_images == 0:
        result["reason"] = "page contains image elements but no embedded image data"
        return result
    result["ok"] = True
    result["reason"] = "self-contained capture passed"
    return result


def _sitevault_cookie_jar(config: CreateConfig, directory: Path, log: LogFn) -> Path | None:
    """Export the user-selected browser cookies to a temporary Netscape jar."""
    patch = getattr(config, "patch", None)
    browser_spec = getattr(patch, "cookies_from_browser", None) if patch else None
    if not browser_spec:
        return None
    ytdlp = shutil.which("yt-dlp")
    if not ytdlp:
        return None
    jar = directory / ".sitevault-external-cookies.txt"
    command = [
        ytdlp, "--cookies-from-browser", str(browser_spec), "--cookies", str(jar),
        "--skip-download", "--ignore-errors", "--no-warnings",
        "https://www.youtube.com/watch?v=BaW_jenozKc",
    ]
    try:
        completed = subprocess.run(command, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=90)
        if jar.is_file() and jar.stat().st_size > 30:
            try:
                jar.chmod(0o600)
            except OSError:
                pass
            log(f"Using a temporary {browser_spec} cookie jar for difficult external pages; it will be deleted after this run.")
            return jar
        if completed.returncode:
            log("External-page cookie export was unavailable; continuing with an isolated browser profile.")
    except (OSError, subprocess.SubprocessError):
        log("External-page cookie export was unavailable; continuing with an isolated browser profile.")
    return None


def _sitevault_visual_options(browser: str, url: str, cookie_file: Path | None, error_file: Path) -> list[str]:
    options = [
        f"--browser-executable-path={browser}",
        "--browser-headless=true",
        "--browser-width=1440", "--browser-height=1200",
        "--browser-load-max-time=120000", "--browser-capture-max-time=180000",
        "--browser-wait-until=networkIdle", "--browser-wait-until-delay=2500",
        "--browser-wait-until-fallback=true", "--browser-wait-delay=4500",
        f"--user-agent={_SITEVAULT_NORMAL_UA}",
        "--browser-arg=--disable-blink-features=AutomationControlled",
        "--browser-arg=--no-first-run", "--browser-arg=--no-default-browser-check",
        f"--http-header=Referer:{url}",
        "--load-deferred-images=true",
        "--load-deferred-images-dispatch-scroll-event=true",
        "--load-deferred-images-max-idle-time=10000",
        "--load-deferred-images-before-frames=true",
        "--block-images=false", "--block-alternative-images=false",
        "--block-fonts=false", "--block-stylesheets=false", "--block-scripts=false",
        "--block-videos=true", "--block-audios=true",
        "--remove-hidden-elements=false", "--remove-unused-styles=false",
        "--remove-unused-fonts=false", "--remove-alternative-images=false",
        "--remove-alternative-fonts=false", "--remove-alternative-medias=false",
        "--group-duplicate-images=false",
        "--self-extracting-archive=true", "--compress-content=false",
        "--embed-screenshot=true",
        '--embed-screenshot-options={"captureBeyondViewport":true,"fromSurface":true}',
        "--insert-text-body=true", "--save-original-URLs=true",
        "--resolve-links=true", "--dump-content=false",
        f"--errors-file={error_file}", "--filename-conflict-action=overwrite",
    ]
    if cookie_file and cookie_file.is_file():
        options.append(f"--browser-cookies-file={cookie_file}")
    return options


def _sitevault_png_dimensions(data: bytes) -> tuple[int, int] | None:
    if len(data) < 24 or not data.startswith(b"\x89PNG\r\n\x1a\n") or data[12:16] != b"IHDR":
        return None
    return struct.unpack(">II", data[16:24])


def _sitevault_extract_png(archive: Path) -> bytes | None:
    """Extract the largest screenshot from a SingleFile self-extracting archive."""
    candidates: list[bytes] = []
    try:
        with zipfile.ZipFile(archive) as zf:
            for info in zf.infolist():
                if info.file_size < 8000 or not info.filename.lower().endswith(".png"):
                    continue
                try:
                    data = zf.read(info)
                except (OSError, KeyError, RuntimeError, zipfile.BadZipFile):
                    continue
                if _sitevault_png_dimensions(data):
                    candidates.append(data)
    except (OSError, zipfile.BadZipFile):
        pass
    if candidates:
        return max(candidates, key=len)
    try:
        raw = archive.read_bytes()
    except OSError:
        return None
    signature = b"\x89PNG\r\n\x1a\n"
    start = 0
    while True:
        start = raw.find(signature, start)
        if start < 0:
            break
        pos = start + 8
        try:
            while pos + 12 <= len(raw):
                length = struct.unpack(">I", raw[pos:pos + 4])[0]
                chunk_type = raw[pos + 4:pos + 8]
                pos += 12 + length
                if pos > len(raw):
                    break
                if chunk_type == b"IEND":
                    data = raw[start:pos]
                    dims = _sitevault_png_dimensions(data)
                    if dims and len(data) > 8000:
                        candidates.append(data)
                    break
        except (ValueError, struct.error):
            pass
        start += 8
    return max(candidates, key=len) if candidates else None


def _sitevault_visual_html(url: str, png: bytes, source_reason: str) -> str:
    dims = _sitevault_png_dimensions(png) or (0, 0)
    encoded = base64.b64encode(png).decode("ascii")
    safe_url = html.escape(url, quote=True)
    safe_reason = html.escape(source_reason)
    return f'''<!doctype html><html><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Offline visual snapshot - {safe_url}</title><style>
html,body{{margin:0;background:#17191d;color:#fff;font-family:system-ui,sans-serif}}*{{box-sizing:border-box}}
.banner{{position:sticky;top:0;z-index:4;padding:10px 14px;background:#162033;color:#fff;box-shadow:0 2px 10px #0007;font-size:13px}}
.banner a{{color:#9fc2ff;font-weight:700}}.note{{opacity:.78;margin-left:.7rem}}main{{display:flex;justify-content:center;padding:0;background:#25282d}}
img{{display:block;width:min(100%,1440px);height:auto;background:white}}details{{max-width:70rem;margin:12px auto;padding:0 14px;color:#c8ccd3;font-size:12px}}
</style></head><body><div id="sitevault-snapshot-banner" class="banner">SiteVault offline visual snapshot - <a href="{safe_url}" target="_blank" rel="noopener">Open original online</a><span class="note">Further navigation is disabled.</span></div>
<main><img src="data:image/png;base64,{encoded}" width="{dims[0]}" height="{dims[1]}" alt="Rendered offline snapshot of {safe_url}"></main>
<details><summary>Capture information</summary><p>The interactive self-contained capture did not pass validation, so SiteVault preserved the fully rendered page as a local visual snapshot. Original issue: {safe_reason}</p></details></body></html>'''


def _sitevault_visual_fallback(
    singlefile: list[str], browser: str, url: str, entry: Path, cookie_file: Path | None,
    log: LogFn, progress: ProgressFn, controller: ProcessController | None,
    source_reason: str,
) -> dict[str, object]:
    temp_archive = entry.with_name(entry.stem + ".sitevault-visual-capture.html")
    error_file = entry.with_name(entry.stem + ".sitevault-visual-errors.log")
    try:
        temp_archive.unlink(missing_ok=True)
    except OSError:
        pass
    command = singlefile + [url, str(temp_archive)] + _sitevault_visual_options(browser, url, cookie_file, error_file)
    result = _run_singlefile_batch(
        command, [temp_archive], log, progress, controller,
        base=0.42, span=0.015, labels=[url], workers=1, error_file=error_file,
    )
    if result == 130 or (controller and controller.cancel_event.is_set()):
        return {"ok": False, "reason": "cancelled"}
    try:
        raw_head = temp_archive.read_bytes()[:500000].decode("utf-8", errors="ignore").lower()
    except OSError:
        raw_head = ""
    marker = next((item for item in SINGLEFILE_FAILURE_MARKERS if item in raw_head), None)
    png = _sitevault_extract_png(temp_archive)
    if marker:
        quality = {"ok": False, "reason": f"visual fallback captured a browser challenge/error page ({marker})"}
    elif not png:
        quality = {"ok": False, "reason": "visual fallback did not contain a usable screenshot"}
    else:
        dims = _sitevault_png_dimensions(png) or (0, 0)
        if dims[0] < 400 or dims[1] < 250:
            quality = {"ok": False, "reason": f"visual fallback screenshot is too small ({dims[0]}x{dims[1]})"}
        else:
            entry.write_text(_sitevault_visual_html(url, png, source_reason), encoding="utf-8")
            quality = validate_singlefile_snapshot(entry, url)
            if quality.get("ok"):
                quality["reason"] = "local visual screenshot fallback passed"
                quality["visual_fallback"] = True
                quality["screenshot_width"] = dims[0]
                quality["screenshot_height"] = dims[1]
    for path in (temp_archive, error_file):
        try:
            path.unlink(missing_ok=True)
        except OSError:
            pass
    return quality


def archive_external_pages(
    config: CreateConfig,
    log: LogFn,
    progress: ProgressFn,
    controller: ProcessController | None,
) -> dict[str, object]:
    """Run strict capture, then preserve rejected pages as local visual snapshots."""
    manifest = _archive_external_pages_v402(config, log, progress, controller)
    if controller and controller.cancel_event.is_set():
        return manifest
    pages = manifest.get("pages", {}) if isinstance(manifest, dict) else {}
    if not isinstance(pages, dict):
        return manifest
    failed_urls = [
        url for url, info in pages.items()
        if isinstance(url, str) and isinstance(info, dict) and info.get("status") != "ok"
        and re.match(r"(?i)^https?://", url)
        and canonical_host(urlsplit(url).hostname) not in {"", "none", "n/a"}
    ]
    if not failed_urls:
        return manifest
    root = resolve_siteone_export_root(config.output)
    final_dir = root / SINGLEFILE_ARCHIVE_DIR
    final_dir.mkdir(parents=True, exist_ok=True)
    singlefile = resolve_singlefile_command(log)
    browser = find_chromium_binary()
    if not browser:
        return manifest
    cookie_file = _sitevault_cookie_jar(config, final_dir, log)
    log(
        f"Visual fallback pass: {len(failed_urls)} rejected external page(s) will be rendered one at a time. "
        "Successful fallbacks are local screenshots; challenge/error pages remain online-only."
    )
    recovered = 0
    visual_workers = min(4, max(1, int(getattr(config, "external_workers", 3) or 3)), len(failed_urls))
    log(f"Visual fallback concurrency: {visual_workers} independent Chromium process(es). Each process handles only one page and releases its heap when finished.")

    def recover_one(url: str) -> tuple[str, dict[str, object], str, Path]:
        entry = final_dir / singlefile_filename(url)
        previous_info = pages.get(url)
        previous_reason = "not archived"
        if isinstance(previous_info, dict) and isinstance(previous_info.get("quality"), dict):
            previous_reason = str(previous_info["quality"].get("reason") or previous_reason)
        quality = _sitevault_visual_fallback(
            singlefile, browser, url, entry, cookie_file, log, lambda *_args, **_kwargs: None, controller, previous_reason
        )
        return url, quality, previous_reason, entry

    checked = 0
    with concurrent.futures.ThreadPoolExecutor(max_workers=visual_workers) as pool:
        futures = {pool.submit(recover_one, url): url for url in failed_urls}
        for future in concurrent.futures.as_completed(futures):
            url = futures[future]
            if controller and controller.cancel_event.is_set():
                break
            checked += 1
            previous_info = pages.get(url)
            try:
                url, quality, previous_reason, entry = future.result()
            except Exception as exc:
                quality = {"ok": False, "reason": f"visual fallback error: {exc}"}
                previous_reason = "not archived"
                entry = final_dir / singlefile_filename(url)
            if quality.get("ok"):
                pages[url] = {
                    "status": "ok", "requested_url": url, "resolved_url": url,
                    "output": str(final_dir.relative_to(root)), "entry": str(entry.relative_to(root)),
                    "reused": False, "archiver": "SiteVault visual snapshot",
                    "quality": quality, "interactive_capture_failure": previous_reason,
                }
                recovered += 1
                log(f"Recovered as a fully local visual snapshot: {url}")
            else:
                if isinstance(previous_info, dict):
                    previous_info["visual_fallback"] = quality
                log(f"External page remains online-only after visual fallback: {url} - {quality.get('reason')}")
            emit_progress(
                progress, 0.44 + 0.08 * (checked / max(1, len(failed_urls))),
                "Recovering difficult external pages",
                f"{checked} of {len(failed_urls)} visual fallbacks checked; {recovered} recovered",
            )
    if cookie_file:
        try:
            cookie_file.unlink(missing_ok=True)
        except OSError:
            pass

    mapping: dict[str, Path] = {}
    for url, info in pages.items():
        if not isinstance(url, str) or not isinstance(info, dict) or info.get("status") != "ok":
            continue
        value = info.get("entry")
        candidate = root / str(value) if isinstance(value, str) else None
        if candidate and candidate.is_file():
            for alias in external_url_aliases(url, config.url):
                mapping[alias] = candidate
    cards = 0
    for embed_url, info in list(pages.items()):
        if not isinstance(embed_url, str) or external_product_url_for_embed(embed_url) is None:
            continue
        if isinstance(info, dict) and info.get("status") == "ok":
            continue
        product_url = external_product_url_for_embed(embed_url)
        product_entry = external_mapping_lookup(mapping, product_url or "", config.url)
        if not product_entry:
            continue
        card_entry = final_dir / singlefile_filename(embed_url)
        quality = generate_static_embed_card(embed_url, product_url or embed_url, product_entry, card_entry)
        if quality:
            pages[embed_url] = {
                "status": "ok", "requested_url": embed_url, "resolved_url": embed_url,
                "output": str(final_dir.relative_to(root)), "entry": str(card_entry.relative_to(root)),
                "reused": False, "archiver": "SiteVault static card", "quality": quality,
            }
            cards += 1
    if cards:
        log(f"Generated {cards} additional local shop card(s) from recovered product snapshots.")

    successful = sum(1 for info in pages.values() if isinstance(info, dict) and info.get("status") == "ok")
    failed = sum(1 for info in pages.values() if isinstance(info, dict) and info.get("status") != "ok")
    manifest["version"] = APP_VERSION
    manifest["pages"] = pages
    manifest["successful"] = successful
    manifest["failed"] = failed
    manifest["visual_fallback_recovered"] = recovered
    (root / EXTERNAL_MANIFEST).write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    log(f"External archive after visual fallback: {successful} local page(s); {failed} online-only fallback(s).")
    return manifest

# ---------------------------------------------------------------------------
# SiteVault 5 fast external archive engine
# ---------------------------------------------------------------------------
SITEONE_HYBRID_STRATEGY = "siteone-hybrid-v5"
SITEONE_CURRENT_VENDOR_REL = Path("vendor") / "siteone-current" / "siteone-crawler"
SITEONE_V5_STAGING_PREFIX = ".sitevault-external-v5-staging-"
BROWSERTRIX_IMAGE = os.environ.get("SITEVAULT_BROWSERTRIX_IMAGE", "docker.io/webrecorder/browsertrix-crawler:1.12.4")
REPLAYWEB_VERSION = "2.4.6"


def _command_help(path: str | Path, timeout: int = 20) -> str:
    try:
        completed = subprocess.run(
            [str(path), "--help"], stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            text=True, errors="replace", timeout=timeout, check=False,
        )
        return completed.stdout or ""
    except (OSError, subprocess.TimeoutExpired):
        return ""


def _is_modern_siteone(path: str | Path) -> bool:
    help_text = _command_help(path)
    required = ("--url-list", "--single-page", "--offline-export-dir", "--browser-workers")
    return all(item in help_text for item in required)


def find_modern_siteone_binary(quiet: bool = False) -> str | None:
    configured = os.environ.get("SITEVAULT_SITEONE_CURRENT", "").strip()
    candidates: list[str | Path] = []
    if configured:
        candidates.append(configured)
    candidates.extend([
        Path.home() / ".local" / "share" / "sitevault" / SITEONE_CURRENT_VENDOR_REL,
        Path.home() / ".local" / "bin" / "siteone-crawler-current",
        "siteone-crawler", "siteone-crawler-static",
    ])
    seen: set[str] = set()
    for candidate in candidates:
        resolved: str | None = None
        if isinstance(candidate, str) and os.sep not in candidate:
            resolved = shutil.which(candidate)
        else:
            path = Path(candidate).expanduser()
            if path.is_file() and os.access(path, os.X_OK):
                resolved = str(path.resolve())
        if not resolved or resolved in seen:
            continue
        seen.add(resolved)
        if _is_modern_siteone(resolved):
            return resolved
    if not quiet:
        console_log("Current SiteOne Crawler was not found; run sitevault-install-siteone-current.")
    return None


def find_browsertrix_runtime() -> str | None:
    configured = os.environ.get("SITEVAULT_CONTAINER_RUNTIME", "").strip()
    for name in (configured, "podman", "docker"):
        if not name:
            continue
        resolved = shutil.which(name)
        if resolved:
            return resolved
    return None


def _replay_assets_available() -> bool:
    base = Path.home() / ".local" / "share" / "sitevault" / "vendor" / "replaywebpage"
    return (base / "ui.js").is_file() and (base / "sw.js").is_file()


def _external_skip_reason(url: str) -> str | None:
    try:
        parsed = urlsplit(url)
    except ValueError:
        return "invalid URL"
    host = canonical_host(parsed.hostname)
    path = (parsed.path or "/").lower()
    query = parsed.query.lower()
    if not host or host in {"none", "n", "n/a", "localhost", "localhost.localdomain"} or host.endswith(".local"):
        return "invalid or placeholder destination"
    if any(token in url.lower() for token in ("http://i%20don&", "tnr69-00.top")):
        return "invalid or suspicious destination"
    social = {
        "facebook.com", "instagram.com", "x.com", "twitter.com", "linkedin.com",
        "pinterest.com", "tiktok.com", "threads.net", "patreon.com",
    }
    if host in social or any(host.endswith("." + item) for item in social):
        return "social/profile page is intentionally online-only"
    if host in {"google.com", "google.co.jp"} and (path.startswith("/search") or "tbm=" in query or "udm=" in query):
        return "search-result page is intentionally online-only"
    if host in {"amzn.to", "amazon.com"} or host.endswith(".amazon.com"):
        return "retail affiliate/search destination is intentionally online-only"
    if any(segment in path for segment in ("/cart", "/checkout", "/login", "/signin", "/account", "/wp-admin")):
        return "cart, account, or login page is intentionally online-only"
    path_segments = [segment for segment in path.split("/") if segment]
    if any(re.fullmatch(r"(?:404|error|not-found)(?:\.[a-z0-9]+)?", segment) for segment in path_segments):
        return "error page is intentionally online-only"
    if len(url) > 1800:
        return "URL is too long for a stable offline destination"
    return None


def _is_direct_document(url: str) -> bool:
    suffix = Path(unquote(urlsplit(url).path)).suffix.lower()
    return suffix in {".pdf", ".doc", ".docx", ".xls", ".xlsx", ".ppt", ".pptx", ".zip"}


def _host_folder_name(host: str) -> str:
    return re.sub(r"[^A-Za-z0-9._-]+", "_", canonical_host(host)).strip("._-") or "external"


def _url_path_candidates(export_dir: Path, url: str) -> list[Path]:
    parsed = urlsplit(url)
    raw_path = unquote(parsed.path or "/")
    rel = raw_path.lstrip("/")
    candidates: list[Path] = []
    roots = [export_dir]
    # Some SiteOne builds place the export into one immediate child directory.
    try:
        roots.extend(child for child in export_dir.iterdir() if child.is_dir())
    except OSError:
        pass
    for root in roots:
        if not rel:
            candidates.extend([root / "index.html", root / "index.htm"])
            continue
        direct = root / rel
        suffix = Path(rel).suffix.lower()
        if raw_path.endswith("/"):
            candidates.extend([direct / "index.html", direct / "index.htm"])
        elif suffix in HTML_EXTENSIONS:
            candidates.extend([direct, direct.with_suffix(".html")])
        elif suffix:
            candidates.append(direct)
        else:
            candidates.extend([
                direct / "index.html", direct / "index.htm", direct.with_suffix(".html"), direct,
            ])
        if parsed.query:
            parent = direct.parent
            stem = direct.name or "index"
            try:
                candidates.extend(sorted(parent.glob(stem + "*")))
            except OSError:
                pass
    return list(dict.fromkeys(candidates))


def _extract_link_href(text: str, rel_name: str) -> str | None:
    for match in re.finditer(r"(?is)<link\b[^>]*>", text):
        tag = match.group(0)
        rel = get_attribute(tag, "rel")
        href = get_attribute(tag, "href")
        if rel and href and rel_name.lower() in rel[0].lower().split():
            return html.unescape(href[0]).strip()
    return None


def _index_export_html(export_dir: Path) -> dict[str, Path]:
    index: dict[str, Path] = {}
    for path in iter_html_documents(export_dir):
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        values = [
            _extract_meta_content(text, "og:url"),
            _extract_link_href(text, "canonical"),
        ]
        for value in values:
            if not value or not re.match(r"(?i)^https?://", value):
                continue
            for alias in external_url_aliases(value, value):
                index[alias] = path
    return index


def _meta_refresh_target(text: str) -> str | None:
    """Extract a redirect target from a small exported HTML wrapper."""
    for match in re.finditer(r"(?is)<meta\b[^>]*>", text):
        tag = match.group(0)
        equiv = get_attribute(tag, "http-equiv")
        content = get_attribute(tag, "content")
        if not equiv or not content or equiv[0].strip().lower() != "refresh":
            continue
        value = html.unescape(content[0]).strip()
        target = re.search(r"(?is)(?:^|;)\s*url\s*=\s*(['\"]?)(.*?)\1\s*$", value)
        if target and target.group(2).strip():
            return target.group(2).strip()
    return None


def _redirect_candidate_path(entry: Path, export_dir: Path, target: str) -> Path | None:
    """Resolve a SiteOne local meta-refresh target without escaping the host archive."""
    value = html.unescape(target or "").strip()
    if not value or value.startswith(("javascript:", "data:", "#")):
        return None
    parsed = urlsplit(value)
    if parsed.scheme in {"http", "https"}:
        return None
    rel = unquote(parsed.path).replace("\\", "/")
    if not rel:
        return None
    candidate = (export_dir / rel.lstrip("/")) if rel.startswith("/") else (entry.parent / rel)
    possible = [candidate]
    if candidate.suffix.lower() not in HTML_EXTENSIONS:
        possible.extend([candidate / "index.html", candidate.with_suffix(".html")])
    try:
        root_resolved = export_dir.resolve()
    except OSError:
        return None
    for item in possible:
        try:
            resolved = item.resolve()
            resolved.relative_to(root_resolved)
        except (OSError, ValueError):
            continue
        if resolved.is_file() and file_looks_like_html(resolved):
            return ensure_external_entry_html(resolved) or resolved
    return None


def _follow_siteone_redirect_wrapper(entry: Path | None, export_dir: Path, requested_url: str,
                                     html_index: dict[str, Path] | None = None) -> Path | None:
    """Follow SiteOne's tiny redirect wrappers to the substantial exported page.

    SiteOne intentionally writes a small meta-refresh file for HTTP redirects.  The
    previous SiteVault validator treated that wrapper as the page and rejected it,
    even when SiteOne had already downloaded the final destination into the same
    shared host archive.
    """
    if entry is None or not entry.is_file():
        return entry
    current = (ensure_external_entry_html(entry) or entry) if file_looks_like_html(entry) else entry
    visited: set[Path] = set()
    online_base = requested_url
    for _ in range(8):
        try:
            resolved_current = current.resolve()
        except OSError:
            break
        if resolved_current in visited or not current.is_file() or not file_looks_like_html(current):
            break
        visited.add(resolved_current)
        try:
            # Real pages can contain refresh tags for application behavior; only
            # treat small or text-empty exports as redirect wrappers.
            text = current.read_text(encoding="utf-8", errors="replace")
            if current.stat().st_size > 16384 and len(_html_visible_text(text)) >= 100:
                break
        except OSError:
            break
        target = _meta_refresh_target(text)
        if not target:
            break
        local_target = _redirect_candidate_path(current, export_dir, target)
        absolute_target = canonical_external_url(target, online_base)
        indexed_target = None
        if absolute_target and html_index:
            for alias in external_url_aliases(absolute_target, online_base):
                candidate = html_index.get(alias)
                if candidate and candidate.is_file():
                    indexed_target = ensure_external_entry_html(candidate) or candidate
                    break
        next_entry = local_target or indexed_target
        if next_entry is None and absolute_target:
            for candidate in _url_path_candidates(export_dir, absolute_target):
                if candidate.is_file() and file_looks_like_html(candidate):
                    next_entry = ensure_external_entry_html(candidate) or candidate
                    break
        if next_entry is None:
            break
        current = next_entry
        if absolute_target:
            online_base = absolute_target
    return current


def _entry_resolved_url(entry: Path | None, requested_url: str) -> str:
    """Return the final online identity represented by a captured HTML file."""
    if entry is None or not entry.is_file() or not file_looks_like_html(entry):
        return requested_url
    try:
        text = entry.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return requested_url
    for value in (_extract_meta_content(text, "og:url"), _extract_link_href(text, "canonical")):
        if value:
            canonical = canonical_external_url(value, requested_url)
            if canonical:
                return canonical
    target = _meta_refresh_target(text)
    if target:
        canonical = canonical_external_url(target, requested_url)
        if canonical:
            return canonical
    return requested_url


def _find_siteone_entry(export_dir: Path, url: str, html_index: dict[str, Path] | None = None) -> Path | None:
    tiny_fallback: Path | None = None
    for candidate in _url_path_candidates(export_dir, url):
        if not candidate.is_file():
            continue
        if candidate.suffix.lower() in HTML_EXTENSIONS or file_looks_like_html(candidate) or _is_direct_document(url):
            normalized = (ensure_external_entry_html(candidate) or candidate) if file_looks_like_html(candidate) else candidate
            if file_looks_like_html(normalized):
                followed = _follow_siteone_redirect_wrapper(normalized, export_dir, url, html_index)
                if followed != normalized:
                    return followed
                try:
                    if followed.stat().st_size >= 1500 or len(_html_visible_text(followed.read_text(encoding="utf-8", errors="replace"))) >= 100:
                        return followed
                except OSError:
                    pass
                tiny_fallback = tiny_fallback or followed
            else:
                return normalized
    if html_index:
        for alias in external_url_aliases(url, url):
            candidate = html_index.get(alias)
            if candidate and candidate.is_file():
                normalized = ensure_external_entry_html(candidate) or candidate
                return _follow_siteone_redirect_wrapper(normalized, export_dir, url, html_index)
    # Last resort: compare URL path components to exported paths. Prefer a
    # substantial destination over a tiny redirect wrapper.
    wanted = [part.lower() for part in unquote(urlsplit(url).path).split("/") if part]
    if wanted:
        scored: list[tuple[int, int, Path]] = []
        for candidate in iter_html_documents(export_dir):
            parts = [part.lower() for part in candidate.relative_to(export_dir).parts]
            score = sum(1 for part in wanted if any(part in item for item in parts))
            if score:
                try:
                    size = candidate.stat().st_size
                except OSError:
                    size = 0
                scored.append((score, size, candidate))
        if scored:
            scored.sort(reverse=True)
            if scored[0][0] >= max(1, len(wanted) - 1):
                normalized = ensure_external_entry_html(scored[0][2]) or scored[0][2]
                return _follow_siteone_redirect_wrapper(normalized, export_dir, url, html_index)
    return tiny_fallback


def _local_asset_path_candidates(entry: Path, export_root: Path, raw: str) -> list[Path]:
    value = html.unescape(raw or "").strip().split("#", 1)[0].split("?", 1)[0]
    if not value or value.startswith(("data:", "blob:", "javascript:")):
        return []
    if re.match(r"(?i)^https?://", value) or value.startswith("//"):
        return []
    decoded = unquote(value.lstrip("/")) if value.startswith("/") else unquote(value)
    candidates: list[Path] = []
    if value.startswith("/"):
        # Isolated SiteOne exports commonly add one host directory beneath the
        # job root. Root-relative CSS/images must resolve against that host
        # directory, not blindly against the job root.
        try:
            rel = entry.resolve().relative_to(export_root.resolve())
            if len(rel.parts) > 1:
                candidates.append(export_root / rel.parts[0] / decoded)
        except (OSError, ValueError):
            pass
        candidates.append(export_root / decoded)
    else:
        candidates.append(entry.parent / decoded)
        # SiteOne occasionally calculates a relative path for the sibling
        # redirect file and then stores the real page one directory deeper as
        # index.html. Also try the URL path with leading ../ segments removed
        # from the isolated job root.
        safe_parts = [part for part in Path(decoded).parts if part not in {"", ".", ".."}]
        if safe_parts:
            candidates.append(export_root.joinpath(*safe_parts))
    try:
        root_resolved = export_root.resolve()
    except OSError:
        return []
    resolved_candidates: list[Path] = []
    for candidate in candidates:
        try:
            resolved = candidate.resolve()
            resolved.relative_to(root_resolved)
        except (OSError, ValueError):
            continue
        resolved_candidates.append(resolved)
    return list(dict.fromkeys(resolved_candidates))


def _resolve_local_asset(entry: Path, export_root: Path, raw: str) -> Path | None:
    for resolved in _local_asset_path_candidates(entry, export_root, raw):
        if resolved.is_file():
            return resolved
        # SiteOne 2.5 can rewrite a query-bearing resource to
        # name.<query-hash>.css while storing the fetched body as name.css.
        # Recognize that exact sibling so validation reflects usable content.
        plain_name = re.sub(r"(?i)\.[0-9a-f]{8,64}(?=\.[a-z0-9]{1,8}$)", "", resolved.name)
        plain = resolved.with_name(plain_name)
        if plain.is_file():
            return plain
    return None


def _is_primary_mirror_file(export_root: Path, path: Path) -> bool:
    """Return true only for files belonging to the primary mirrored site."""
    try:
        relative = path.relative_to(export_root)
    except ValueError:
        return False
    if not relative.parts:
        return False
    first = relative.parts[0].lower()
    if (
        first in {"offline_external", "offline_media", "browsertrix"}
        or first.startswith("offline_external_pre_")
        or first.startswith(".sitevault-external-")
    ):
        return False
    return not path.name.endswith(
        (".bak", ".pre-sitevault.bak", ".pre-sitevault-links.bak", ".pre-local-video.bak")
    )


SITEONE_ASSET_HASH_RE = re.compile(r"(?i)\.[0-9a-f]{8,64}(?=\.[a-z0-9]{1,12}$)")
SITEONE_IMAGE_EXTENSIONS = {
    ".avif", ".bmp", ".gif", ".heic", ".heif", ".jpeg", ".jpg",
    ".png", ".svg", ".tif", ".tiff", ".webp",
}


def _siteone_asset_name_key(name: str) -> str:
    """Return a case-insensitive name with SiteOne's query hash removed."""
    return SITEONE_ASSET_HASH_RE.sub("", unquote(name)).casefold()


def _siteone_asset_stem_key(name: str) -> str:
    """Return a case-insensitive stem after removing SiteOne's query hash."""
    return Path(SITEONE_ASSET_HASH_RE.sub("", unquote(name))).stem.casefold()


def _embedded_media_payload(path: Path) -> bytes | None:
    """Recover image bytes from a SiteOne ``index.html`` media container.

    Extensionless image URLs are sometimes exported as ``.../index.html``.
    Older SiteVault builds then surrounded that binary body with terminal-page
    markup.  Sniff and extract the original bounded image payload so existing
    projects can be repaired without downloading the asset again.
    """
    try:
        data = path.read_bytes()
    except OSError:
        return None

    jpeg_start = data.find(b"\xff\xd8\xff")
    if jpeg_start >= 0:
        jpeg_end = data.find(b"\xff\xd9", jpeg_start + 3)
        if jpeg_end >= 0:
            return data[jpeg_start:jpeg_end + 2]

    png_signature = b"\x89PNG\r\n\x1a\n"
    png_start = data.find(png_signature)
    if png_start >= 0:
        iend = data.find(b"IEND", png_start + len(png_signature))
        if iend >= 0 and iend + 8 <= len(data):
            return data[png_start:iend + 8]

    riff_start = data.find(b"RIFF")
    if riff_start >= 0 and riff_start + 12 <= len(data) and data[riff_start + 8:riff_start + 12] == b"WEBP":
        payload_size = int.from_bytes(data[riff_start + 4:riff_start + 8], "little") + 8
        if 12 <= payload_size <= len(data) - riff_start:
            return data[riff_start:riff_start + payload_size]
    return None


def _siteone_asset_source(candidate: Path) -> tuple[Path | None, bytes | None]:
    """Find the stored body corresponding to a rewritten local asset path."""
    if candidate.is_file():
        return candidate, None

    plain_name = SITEONE_ASSET_HASH_RE.sub("", candidate.name)
    plain = candidate.with_name(plain_name)
    if plain.is_file():
        return plain, None

    # SiteOne's output names preserve origin casing inconsistently and may add
    # a query-derived hash.  Match those variants only within the expected
    # directory; requiring a unique match avoids choosing an unrelated asset.
    wanted_key = _siteone_asset_name_key(candidate.name)
    try:
        sibling_matches = [
            item for item in candidate.parent.iterdir()
            if item.is_file() and _siteone_asset_name_key(item.name) == wanted_key
        ]
    except OSError:
        sibling_matches = []
    if len(sibling_matches) == 1:
        return sibling_matches[0], None

    # A server can advertise an image as JPEG while returning PNG/WebP bytes.
    # SiteOne names the stored file from the response type, but the saved DOM
    # can retain the advertised suffix (for example 823_CS.jpg versus
    # 823_cs.<query-hash>.png).  Match a unique image with the same logical
    # stem so the browser-visible asset is not left broken.
    wanted_suffix = candidate.suffix.casefold()
    if wanted_suffix in SITEONE_IMAGE_EXTENSIONS:
        wanted_stem = _siteone_asset_stem_key(candidate.name)
        try:
            image_matches = [
                item for item in candidate.parent.iterdir()
                if (
                    item.is_file()
                    and item.suffix.casefold() in SITEONE_IMAGE_EXTENSIONS
                    and _siteone_asset_stem_key(item.name) == wanted_stem
                )
            ]
        except OSError:
            image_matches = []
        if len(image_matches) == 1:
            return image_matches[0], None

    # An extensionless URL such as /avatar/HASH may be stored in
    # /avatar/HASH/index.html although the referring page expects HASH.jpg.
    nested = candidate.parent / Path(plain_name).stem / "index.html"
    if nested.is_file():
        payload = _embedded_media_payload(nested)
        if payload:
            return nested, payload
    return None, None


def _materialize_siteone_asset_aliases(export_root: Path, *, primary_only: bool = False) -> int:
    """Create aliases for SiteOne path, casing, and query-hash mismatches."""
    created = 0
    text_files = [
        path for path in export_root.rglob("*")
        if (
            path.is_file()
            and path.suffix.lower() in (HTML_EXTENSIONS | {".css"})
            and (not primary_only or _is_primary_mirror_file(export_root, path))
        )
    ]
    for document in text_files:
        try:
            if document.stat().st_size > 8 * 1024 * 1024:
                continue
            text = document.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        values: list[str] = []
        if document.suffix.lower() in HTML_EXTENSIONS:
            for match in re.finditer(r"(?is)<(?:img|source|link|script|video|audio)\b[^>]*>", text):
                tag = match.group(0)
                for attr in ("src", "href", "poster", "data-src", "data-lazy-src", "srcset", "data-srcset"):
                    found = get_attribute(tag, attr)
                    if not found:
                        continue
                    if "srcset" in attr:
                        values.extend(piece.strip().split()[0] for piece in found[0].split(",") if piece.strip())
                    else:
                        values.append(found[0])
        values.extend(
            html.unescape(match.group(2)).strip()
            for match in re.finditer(r"(?is)\burl\(\s*(['\"]?)(.*?)\1\s*\)", text)
        )
        for value in values:
            candidates = _local_asset_path_candidates(document, export_root, value)
            source: Path | None = None
            recovered_payload: bytes | None = None
            for candidate in candidates:
                source, recovered_payload = _siteone_asset_source(candidate)
                if source is not None:
                    break
            if source is None:
                continue
            for expected in candidates:
                if expected.exists():
                    continue
                try:
                    expected.parent.mkdir(parents=True, exist_ok=True)
                    if recovered_payload is not None:
                        expected.write_bytes(recovered_payload)
                    else:
                        os.link(source, expected)
                except OSError:
                    try:
                        if recovered_payload is not None:
                            expected.write_bytes(recovered_payload)
                        else:
                            shutil.copy2(source, expected)
                    except OSError:
                        continue
                created += 1
    return created


def repair_external_archive_asset_aliases(root: Path, log: LogFn = console_log) -> int:
    """Repair browser-visible asset aliases in every isolated external job.

    Running this during normal create/repair also upgrades archives produced
    by an older SiteVault version without recrawling or rewriting their HTML.
    Each job is handled independently so similarly named files from another
    captured page can never be selected as an alias source.
    """
    archive = root / EXTERNAL_ARCHIVE_DIR
    if not archive.is_dir():
        return 0
    created = 0
    jobs = 0
    for host_dir in archive.iterdir():
        if not host_dir.is_dir() or host_dir.name.startswith((".", "_")):
            continue
        job_dirs = [path for path in host_dir.iterdir() if path.is_dir() and not path.name.startswith(".")]
        if not job_dirs:
            job_dirs = [host_dir]
        for job_dir in job_dirs:
            jobs += 1
            created += _materialize_siteone_asset_aliases(job_dir)
    if created:
        log(f"External asset repair: created {created} missing local image/style alias(es) across {jobs} archived page job(s).")
    return created


def repair_primary_module_assets(
    root: Path,
    source_url: str,
    backup: bool,
    log: LogFn = console_log,
) -> tuple[int, int]:
    """Make same-site JavaScript import maps and SiteOne hash aliases offline-safe.

    WordPress emits an absolute same-origin import-map URL and a query-hashed
    module-preload filename.  Older SiteOne exports can retain the absolute URL
    while storing only the unhashed module.  Repoint the import map at that
    stored file and materialize the filename expected by the preload element.
    """
    root = root.expanduser().resolve()
    source_host = canonical_host(urlsplit(source_url).hostname)
    changed_files = 0
    script_re = re.compile(r"(?is)(<script\b[^>]*>)(.*?)(</script\s*>)")

    for path in iter_files(root, HTML_EXTENSIONS):
        if not _is_primary_mirror_file(root, path):
            continue
        try:
            text, encoding, _original = read_html_document(path)
        except OSError:
            continue
        changed = False

        def replace_script(match: re.Match[str]) -> str:
            nonlocal changed
            opening, body, closing = match.groups()
            script_type = get_attribute(opening, "type")
            if not script_type or script_type[0].strip().lower() != "importmap":
                return match.group(0)
            stripped = body.strip()
            try:
                data = json.loads(stripped)
            except (json.JSONDecodeError, TypeError):
                try:
                    data = json.loads(html.unescape(stripped))
                except (json.JSONDecodeError, TypeError):
                    return match.group(0)
            imports = data.get("imports") if isinstance(data, dict) else None
            if not isinstance(imports, dict):
                return match.group(0)
            map_changed = False
            for name, raw_value in list(imports.items()):
                if not isinstance(raw_value, str):
                    continue
                parsed = urlsplit(html.unescape(raw_value))
                if parsed.scheme not in {"http", "https"} or canonical_host(parsed.hostname) != source_host:
                    continue
                candidate = root / unquote(parsed.path).lstrip("/")
                try:
                    candidate = candidate.resolve()
                    candidate.relative_to(root)
                except (OSError, ValueError):
                    continue
                if not candidate.is_file():
                    continue
                relative = os.path.relpath(candidate, path.parent).replace(os.sep, "/")
                if not relative.startswith(("./", "../", "/")):
                    relative = "./" + relative
                imports[name] = quote(relative, safe="/:@-._~") + (f"#{parsed.fragment}" if parsed.fragment else "")
                map_changed = True
            if not map_changed:
                return match.group(0)
            changed = True
            leading = body[: len(body) - len(body.lstrip())]
            trailing = body[len(body.rstrip()):]
            encoded = json.dumps(data, ensure_ascii=False, separators=(",", ":"))
            return opening + leading + encoded + trailing + closing

        patched = script_re.sub(replace_script, text)
        if changed and patched != text:
            if backup:
                backup_path = path.with_name(path.name + ".pre-sitevault-links.bak")
                if not backup_path.exists():
                    try:
                        shutil.copy2(path, backup_path)
                    except OSError:
                        pass
            try:
                write_html_document(path, patched, encoding)
            except OSError:
                continue
            changed_files += 1

    aliases = _materialize_siteone_asset_aliases(root, primary_only=True)
    if changed_files or aliases:
        log(
            f"Primary module repair: localized import maps in {changed_files} HTML file(s) "
            f"and created {aliases} missing SiteOne asset alias(es)."
        )
    return changed_files, aliases


def _html_image_candidates(entry: Path, export_root: Path, text: str) -> tuple[int, list[Path], int]:
    tags = list(re.finditer(r"(?is)<(?:img|source)\b[^>]*>", text))
    local: list[Path] = []
    remote = 0
    for match in tags:
        tag = match.group(0)
        values: list[str] = []
        for attr in (
            "src", "data-src", "data-lazy-src", "data-original", "data-bg",
            "data-background", "data-lazy-background", "data-zoom-image",
        ):
            found = get_attribute(tag, attr)
            if found:
                values.append(found[0])
        srcset = get_attribute(tag, "srcset") or get_attribute(tag, "data-srcset")
        if srcset:
            values.extend(piece.strip().split()[0] for piece in srcset[0].split(",") if piece.strip())
        found_local = False
        for value in values:
            if value.startswith("data:image/"):
                found_local = True
                break
            path = _resolve_local_asset(entry, export_root, value)
            if path:
                local.append(path)
                found_local = True
                break
        # A SiteOne-rewritten relative URL can be just as broken as a retained
        # remote URL. Count every non-placeholder image tag whose active
        # candidates are absent so image-rich shells cannot pass validation.
        if not found_local and values and not all(
            value.startswith(("data:", "blob:", "#", "javascript:")) for value in values
        ):
            remote += 1
    # Product galleries frequently put the only useful image in Open Graph
    # metadata or an inline background-image rather than an <img> element.
    extra_values: list[str] = []
    for match in re.finditer(r"(?is)<meta\b[^>]*>", text):
        tag = match.group(0)
        key = (get_attribute(tag, "property") or get_attribute(tag, "name") or ("", None))[0].lower()
        content = get_attribute(tag, "content")
        if content and key in {"og:image", "og:image:url", "twitter:image", "twitter:image:src"}:
            extra_values.append(content[0])
    extra_values.extend(
        html.unescape(match.group(2)).strip()
        for match in re.finditer(r"(?is)\bbackground(?:-image)?\s*:\s*url\(\s*(['\"]?)(.*?)\1\s*\)", text)
    )
    for value in extra_values:
        path = _resolve_local_asset(entry, export_root, value)
        if path:
            local.append(path)
        elif re.match(r"(?i)^(?:https?:)?//", value):
            remote += 1
    return len(tags), list(dict.fromkeys(local)), remote


def _challenge_page_marker(text: str, visible: str) -> str | None:
    """Identify an actual challenge/error document without source-code false positives."""
    visible_lower = re.sub(r"\s+", " ", visible).strip().lower()
    source_lower = text[:300000].lower()
    strong_visible = (
        "checking your browser before accessing", "verify you are human",
        "enable javascript and cookies to continue", "this site can't be reached",
        "cloudflare ray id", "attention required! | cloudflare",
        "access denied |", "unusual traffic from your computer network",
    )
    for marker in strong_visible:
        if marker in visible_lower:
            return marker
    if len(visible_lower) < 2500:
        if "cf-chl-" in source_lower or "challenge-platform" in source_lower:
            return "cloudflare challenge"
        if re.search(r"\b(?:complete|solve|enter) (?:the )?captcha\b", visible_lower):
            return "captcha"
        if re.search(r"\baccess denied\b", visible_lower) and len(visible_lower) < 800:
            return "access denied"
    return None


def validate_siteone_snapshot(entry: Path | None, requested_url: str, export_root: Path) -> dict[str, object]:
    result: dict[str, object] = {
        "ok": False, "reason": "missing output", "size": 0, "visible_text": 0,
        "images": 0, "local_images": 0, "remote_visible_images": 0,
    }
    if entry is None or not entry.is_file():
        return result
    if _external_entry_is_resource_artifact(entry, requested_url):
        result["reason"] = "captured output is a script/resource artifact, not the requested page"
        try:
            result["size"] = entry.stat().st_size
        except OSError:
            pass
        return result
    try:
        result["size"] = entry.stat().st_size
    except OSError:
        return result
    if not file_looks_like_html(entry):
        if entry.stat().st_size >= 1024:
            result["ok"] = True
            result["reason"] = "direct document downloaded"
        else:
            result["reason"] = f"downloaded document is only {entry.stat().st_size} bytes"
        return result
    try:
        text = entry.read_text(encoding="utf-8", errors="replace")
    except OSError as exc:
        result["reason"] = f"read error: {exc}"
        return result
    visible = _html_visible_text(text)
    result["visible_text"] = len(visible)
    marker = _challenge_page_marker(text, visible)
    if marker:
        result["reason"] = f"browser challenge/error page detected ({marker})"
        return result
    size = entry.stat().st_size
    if size < 500:
        result["reason"] = f"capture is only {size} bytes"
        return result
    is_embed = bool(re.search(r"(?i)/embed/?$", urlsplit(requested_url).path or ""))
    min_text = 20 if is_embed else 100
    if len(visible) < min_text:
        result["reason"] = f"too little visible text ({len(visible)} characters)"
        return result
    if size < 1500 and len(visible) < (80 if is_embed else 300):
        result["reason"] = f"compact capture has only {size} bytes and {len(visible)} visible characters"
        return result
    image_count, local_images, remote_images = _html_image_candidates(entry, export_root, text)
    result["images"] = image_count
    result["local_images"] = len(local_images)
    result["remote_visible_images"] = remote_images
    path_lower = (urlsplit(requested_url).path or "").lower()
    expects_product_image = "/product/" in path_lower or "/products/" in path_lower or is_embed
    if expects_product_image and not local_images and "data:image/" not in text.lower():
        result["reason"] = "product/card page has no locally stored visible image"
        return result
    if image_count >= 4 and remote_images > image_count // 2:
        result["reason"] = (
            f"most visible images are missing locally "
            f"({min(remote_images, image_count)} of {image_count} image elements)"
        )
        return result
    # A page is useful offline when its visible content and primary images are local.
    # Disabled analytics URLs and ordinary navigation links are intentionally ignored.
    stylesheet_tags = 0
    missing_styles = 0
    for match in re.finditer(r"(?is)<link\b[^>]*>", text):
        tag = match.group(0)
        rel = (get_attribute(tag, "rel") or ("", None))[0].lower()
        href = get_attribute(tag, "href")
        if "stylesheet" not in rel or not href:
            continue
        stylesheet_tags += 1
        value = href[0]
        if not re.match(r"(?i)^(?:https?:)?//|data:", value) and not _resolve_local_asset(entry, export_root, value):
            missing_styles += 1
    result["stylesheets"] = stylesheet_tags
    result["missing_stylesheets"] = missing_styles
    if stylesheet_tags >= 3 and missing_styles > stylesheet_tags // 2:
        result["reason"] = f"most local stylesheets are missing ({missing_styles} of {stylesheet_tags})"
        return result
    result["ok"] = True
    result["reason"] = "visible page content and primary assets passed"
    return result


def _modern_siteone_base_command(binary: str, url_file: Path, export_dir: Path, cache_dir: Path,
                                 workers: int, browser: bool, browser_workers: int,
                                 browser_path: str | None, report_file: Path) -> list[str]:
    command = [
        binary,
        f"--url-list={url_file}", "--single-page",
        f"--offline-export-dir={export_dir}",
        "--offline-export-preserve-url-structure",
        "--allowed-domain-for-external-files=*",
        "--force-relative-urls", "--ignore-store-file-error",
        "--remove-all-anchor-listeners",
        f"--workers={workers}", f"--max-reqs-per-sec={max(12, workers * 2)}",
        "--memory-limit=4096M", "--result-storage=file",
        f"--result-storage-dir={export_dir / '.sitevault-result-storage'}",
        f"--http-cache-dir={cache_dir}", "--http-cache-ttl=7d",
        "--analyzer-filter-regex=#(?!)#",
        "--output-html-report=", f"--output-json-file={report_file}", "--output-text-file=",
        "--hide-progress-bar", "--no-color", "--console-width=160",
    ]
    if browser:
        command.extend([
            "--browser", f"--browser-workers={browser_workers}",
            "--browser-wait=domcontentloaded", "--browser-wait-extra=1500",
            "--browser-timeout=22",
        ])
        if browser_path:
            command.append(f"--browser-path={browser_path}")
    return command


def _run_host_siteone(host: str, urls: list[str], export_dir: Path, binary: str,
                      cache_dir: Path, workers: int, browser: bool, browser_workers: int,
                      browser_path: str | None, log: LogFn, controller: ProcessController | None) -> int:
    export_dir.mkdir(parents=True, exist_ok=True)
    mode = "browser" if browser else "fast HTTP"
    url_file = export_dir / (".sitevault-browser.urls.txt" if browser else ".sitevault-static.urls.txt")
    url_file.write_text("\n".join(urls) + "\n", encoding="utf-8")
    report_file = export_dir / (".sitevault-browser-report.json" if browser else ".sitevault-static-report.json")
    command = _modern_siteone_base_command(
        binary, url_file, export_dir, cache_dir, workers, browser, browser_workers, browser_path, report_file
    )
    log(f"[{host}] SiteOne {mode} pass: {len(urls)} page(s), {workers} HTTP worker(s)"
        + (f", {browser_workers} Chromium worker(s)" if browser else ""))
    log("$ " + " ".join(shlex.quote(part) for part in command))
    return run_siteone_process(
        command, lambda line: log(f"[{host}] {line}"), lambda *_args, **_kwargs: None,
        controller, progress_base=0.0, progress_span=0.0, phase=f"External {host}",
    )


def _copy_replay_assets(target: Path) -> bool:
    source = Path.home() / ".local" / "share" / "sitevault" / "vendor" / "replaywebpage"
    if not (source / "ui.js").is_file() or not (source / "sw.js").is_file():
        return False
    target.mkdir(parents=True, exist_ok=True)
    shutil.copy2(source / "ui.js", target / "ui.js")
    shutil.copy2(source / "sw.js", target / "sw.js")
    return True


def _browsertrix_wrapper(url: str, source_rel: str, *, display_url: str | None = None,
                         historical_timestamp: str | None = None) -> str:
    safe_url = html.escape(url, quote=True)
    safe_display = html.escape(display_url or url, quote=True)
    safe_source = html.escape(source_rel, quote=True)
    historical = (
        f"Historical snapshot {html.escape(historical_timestamp or '', quote=True)}"
        if historical_timestamp else "Live browser capture"
    )
    return f'''<!doctype html><html><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Archived page — {safe_display}</title><script src="../replay/ui.js"></script><style>
html,body{{width:100%;height:100%;margin:0;overflow:hidden;background:#fff;color:#172033;font:14px system-ui,sans-serif}}
.svbar{{height:42px;box-sizing:border-box;display:flex;gap:12px;align-items:center;padding:7px 12px;background:#eef2f7;border-bottom:1px solid #c9d2df}}
.svbar strong{{white-space:nowrap}}.svbar span{{overflow:hidden;text-overflow:ellipsis;white-space:nowrap;flex:1}}.svbar a{{color:#174ea6;font-weight:600}}
replay-web-page{{display:block;width:100%;height:calc(100% - 42px)}}
</style></head><body><div class="svbar"><strong>{historical}</strong><span>{safe_display}</span><a href="{safe_display}" target="_blank" rel="noopener">Open original online</a></div>
<replay-web-page source="{safe_source}" url="{safe_url}" embed="replayonly" replayBase="../replay/" useAdblock></replay-web-page></body></html>'''


def _browsertrix_visual_wrapper(
    url: str, image_rel: str, *, title: str = "", extracted_text: str = "",
) -> str:
    """Return a guaranteed-visible terminal page from Browsertrix's rendered screenshot."""
    safe_url = html.escape(url, quote=True)
    safe_image = html.escape(image_rel, quote=True)
    safe_title = html.escape(title or url)
    safe_text = html.escape(extracted_text.strip())
    return f'''<!doctype html><html><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Archived page — {safe_title}</title><style>
html,body{{margin:0;background:#e7ebf0;color:#172033;font:14px system-ui,sans-serif}}*{{box-sizing:border-box}}
.svbar{{position:sticky;top:0;z-index:2;min-height:42px;display:flex;gap:12px;align-items:center;padding:7px 12px;background:#eef2f7;border-bottom:1px solid #c9d2df}}
.svbar strong{{white-space:nowrap}}.svbar span{{overflow:hidden;text-overflow:ellipsis;white-space:nowrap;flex:1}}.svbar a{{color:#174ea6;font-weight:650}}
.capture{{display:block;width:100%;height:auto;background:#fff}}details{{margin:12px;padding:12px;background:#fff;border:1px solid #c9d2df;border-radius:8px}}
pre{{white-space:pre-wrap;font:13px/1.45 system-ui,sans-serif}}
</style></head><body><div class="svbar"><strong>Live browser snapshot</strong><span>{safe_url}</span><a href="{safe_url}" target="_blank" rel="noopener">Open original online</a></div>
<img class="capture" src="{safe_image}" alt="Rendered offline view of {safe_title}">
<details><summary>Searchable text transcript</summary><pre>{safe_text}</pre></details></body></html>'''


def _browsertrix_fullpage_screenshots(work: Path) -> dict[str, bytes]:
    """Extract ``urn:fullPage:`` PNG resources from Browsertrix screenshot WARCs."""
    screenshots: dict[str, bytes] = {}
    for warc in work.rglob("*screenshots*.warc.gz"):
        try:
            with gzip.open(warc, "rb") as stream:
                while True:
                    line = stream.readline()
                    if not line:
                        break
                    if not line.startswith(b"WARC/"):
                        continue
                    headers: dict[str, str] = {}
                    while True:
                        line = stream.readline()
                        if not line or line in {b"\r\n", b"\n"}:
                            break
                        key, separator, value = line.decode("utf-8", errors="replace").partition(":")
                        if separator:
                            headers[key.strip().lower()] = value.strip()
                    try:
                        length = int(headers.get("content-length", "0"))
                    except ValueError:
                        length = 0
                    payload = stream.read(max(0, length))
                    target = headers.get("warc-target-uri", "")
                    if target.startswith("urn:fullPage:") and payload.startswith(b"\x89PNG\r\n\x1a\n"):
                        screenshots[target[len("urn:fullPage:"):]] = payload
        except (OSError, EOFError):
            continue
    return screenshots


def _run_browsertrix_fallback(urls: list[str], capture_root: Path, workers: int, log: LogFn,
                              controller: ProcessController | None) -> dict[str, Path]:
    runtime = find_browsertrix_runtime()
    if not runtime or not urls or not _replay_assets_available():
        return {}
    work = capture_root / "browsertrix"
    if work.exists():
        shutil.rmtree(work, ignore_errors=True)
    work.mkdir(parents=True)
    seeds = work / "seeds.txt"
    seeds.write_text("\n".join(urls) + "\n", encoding="utf-8")
    collection = "sitevault-v5"
    command = [
        runtime, "run", "--rm",
        "-v", f"{work.resolve()}:/crawls",
        BROWSERTRIX_IMAGE, "crawl",
        "--seedFile", "/crawls/seeds.txt", "--scopeType", "page",
        "--workers", str(max(1, min(4, workers))),
        "--waitUntil", "domcontentloaded", "--pageLoadTimeout", "35",
        "--behaviorTimeout", "12", "--netIdleWait", "1", "--maxPageRetries", "1",
        "--blockAds", "--generateWACZ", "--text", "to-pages",
        "--screenshot", "fullPage",
        "--collection", collection, "--overwrite", "--headless",
    ]
    log(f"Browsertrix fallback: {len(urls)} difficult page(s), {max(1, min(4, workers))} browser worker(s).")
    log("$ " + " ".join(shlex.quote(part) for part in command))
    process = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, errors="replace")
    if controller:
        controller.register(process)
    try:
        assert process.stdout is not None
        for line in process.stdout:
            log("[Browsertrix] " + line.rstrip())
            if controller and controller.cancel_event.is_set() and process.poll() is None:
                process.terminate()
        code = process.wait()
    finally:
        if controller:
            controller.unregister(process)
    if code != 0:
        log(f"Browsertrix exited with status {code}; its pages remain online-only.")
        return {}
    wacz_files = list(work.rglob("*.wacz"))
    if not wacz_files:
        log("Browsertrix completed but produced no WACZ file.")
        return {}
    wacz = max(wacz_files, key=lambda path: path.stat().st_size)
    final_wacz = work / "sitevault-external.wacz"
    if wacz.resolve() != final_wacz.resolve():
        shutil.copy2(wacz, final_wacz)
    pages_dir = work / "pages"
    replay_dir = work / "replay"
    pages_dir.mkdir(exist_ok=True)
    if not _copy_replay_assets(replay_dir):
        return {}
    successful_urls: set[str] = set()
    for pages_file in work.rglob("pages.jsonl"):
        try:
            for line in pages_file.read_text(encoding="utf-8", errors="replace").splitlines():
                try:
                    item = json.loads(line)
                except json.JSONDecodeError:
                    continue
                url = item.get("url") or item.get("seed")
                status = item.get("status")
                if isinstance(url, str) and (status is None or (isinstance(status, int) and status < 400)):
                    successful_urls.add(url)
        except OSError:
            continue
    # Browsertrix can omit pages.jsonl on some configurations; in that case create wrappers for all seeds.
    if not successful_urls:
        successful_urls.update(urls)
    mapping: dict[str, Path] = {}
    for url in urls:
        aliases = external_url_aliases(url, url)
        if not any(alias in successful_urls for alias in aliases) and url not in successful_urls:
            continue
        name = hashlib.sha256(url.encode("utf-8")).hexdigest()[:20] + ".html"
        wrapper = pages_dir / name
        wrapper.write_text(_browsertrix_wrapper(url, "../sitevault-external.wacz"), encoding="utf-8")
        mapping[url] = wrapper
    return mapping


def _json_ld_product_images(text: str) -> list[str]:
    values: list[str] = []

    def walk(value: object, in_product: bool = False) -> None:
        if isinstance(value, list):
            for item in value:
                walk(item, in_product)
            return
        if not isinstance(value, dict):
            return
        kind = value.get("@type")
        kinds = {str(item).lower() for item in kind} if isinstance(kind, list) else {str(kind).lower()}
        product = in_product or "product" in kinds
        image_value = value.get("image")
        if product:
            if isinstance(image_value, str):
                values.append(image_value)
            elif isinstance(image_value, list):
                values.extend(item for item in image_value if isinstance(item, str))
            elif isinstance(image_value, dict):
                url_value = image_value.get("url") or image_value.get("contentUrl")
                if isinstance(url_value, str):
                    values.append(url_value)
        for child in value.values():
            if isinstance(child, (dict, list)):
                walk(child, product)

    for match in re.finditer(
        r"(?is)<script\b[^>]*\btype\s*=\s*['\"]application/ld\+json['\"][^>]*>(.*?)</script\s*>",
        text,
    ):
        try:
            walk(json.loads(html.unescape(match.group(1))))
        except (json.JSONDecodeError, TypeError):
            continue
    return values


def _preferred_local_product_image(
    product_entry: Path,
    export_root: Path,
    text: str,
    title: str,
) -> Path | None:
    """Choose the actual local product photo, never an arbitrary promo image."""
    scored: dict[Path, int] = {}

    def add(value: str, score: int) -> None:
        if not value or value.lower().startswith("data:"):
            return
        local_value = value
        if re.match(r"(?i)^https?://", value) or value.startswith("//"):
            absolute = value if not value.startswith("//") else "https:" + value
            parsed = urlsplit(absolute)
            local_value = parsed.path or "/"
        path = _resolve_local_asset(product_entry, export_root, local_value)
        if not path or path.suffix.lower() not in {".jpg", ".jpeg", ".png", ".webp", ".gif", ".svg"}:
            return
        try:
            if not path.is_file() or path.stat().st_size <= 0:
                return
        except OSError:
            return
        scored[path] = max(scored.get(path, -10000), score)

    for key, score in (
        ("og:image", 1200), ("og:image:url", 1190),
        ("twitter:image", 1100), ("twitter:image:src", 1090),
    ):
        value = _extract_meta_content(text, key)
        if value:
            add(value, score)
    for value in _json_ld_product_images(text):
        add(value, 1050)

    title_tokens = {
        token for token in re.findall(r"[a-z0-9]+", title.lower())
        if len(token) >= 3 and token not in {"the", "and", "for", "with", "product"}
    }
    for match in re.finditer(r"(?is)<img\b[^>]*>", text):
        tag = match.group(0)
        classes = (get_attribute(tag, "class") or ("", None))[0].lower()
        alt = html.unescape((get_attribute(tag, "alt") or ("", None))[0]).lower()
        context = f"{classes} {alt}"
        score = 250
        if any(marker in context for marker in (
            "wp-post-image", "woocommerce-product-gallery", "product-image",
            "product_image", "product-main", "featured-image", "img-responsive",
        )):
            score += 350
        alt_tokens = set(re.findall(r"[a-z0-9]+", alt))
        score += 45 * len(title_tokens.intersection(alt_tokens))
        if any(marker in context for marker in (
            "logo", "icon", "avatar", "spinner", "payment", "badge", "related",
            "recommended", "upsell", "cross-sell", "placeholder", "banner",
        )):
            score -= 700
        for attr in ("src", "data-src", "data-lazy-src", "data-original"):
            found = get_attribute(tag, attr)
            if found:
                add(found[0], score)
        srcset = get_attribute(tag, "srcset") or get_attribute(tag, "data-srcset")
        if srcset:
            for item in srcset[0].split(","):
                add(item.strip().split()[0] if item.strip() else "", score - 10)

    if not scored:
        return None
    return max(
        scored,
        key=lambda path: (scored[path], path.stat().st_size if path.exists() else 0),
    )


def generate_static_embed_card(embed_url: str, product_url: str, product_entry: Path,
                               card_entry: Path) -> dict[str, object] | None:
    try:
        product_text = product_entry.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    export_root = product_entry
    for parent in product_entry.parents:
        if parent.name == _host_folder_name(urlsplit(product_url).hostname or ""):
            try:
                relative = product_entry.relative_to(parent)
                first = relative.parts[0]
                isolated_job = parent / first
                export_root = isolated_job if isolated_job.is_dir() else parent
            except (ValueError, IndexError):
                export_root = parent
            break
    if export_root == product_entry:
        export_root = product_entry.parents[min(3, len(product_entry.parents) - 1)]
    title = _extract_meta_content(product_text, "og:title")
    if not title:
        match = re.search(r"(?is)<title\b[^>]*>(.*?)</title\s*>", product_text)
        title = re.sub(r"\s+", " ", html.unescape(match.group(1))).strip() if match else "Archived product"
    title = re.sub(r"\s+[|–—-]\s+[^|–—]{2,80}$", "", title).strip() or "Archived product"
    image_path = _preferred_local_product_image(product_entry, export_root, product_text, title)
    if not image_path:
        return None
    try:
        image_bytes = image_path.read_bytes()
    except OSError:
        return None
    if image_bytes.startswith(b"\xff\xd8\xff"):
        image_mime = "image/jpeg"
    elif image_bytes.startswith(b"\x89PNG\r\n\x1a\n"):
        image_mime = "image/png"
    elif image_bytes.startswith((b"GIF87a", b"GIF89a")):
        image_mime = "image/gif"
    elif image_bytes.startswith(b"RIFF") and image_bytes[8:12] == b"WEBP":
        image_mime = "image/webp"
    elif image_bytes.lstrip().startswith(b"<svg"):
        image_mime = "image/svg+xml"
    else:
        image_mime = mimetypes.guess_type(image_path.name)[0] or "application/octet-stream"
    # Native cards are deliberately self-contained. Besides surviving moves,
    # this avoids Chromium's file:// origin restrictions when a sandboxed
    # card iframe refers to an image in a sibling product-job directory.
    image_data_uri = f"data:{image_mime};base64,{base64.b64encode(image_bytes).decode('ascii')}"
    visible = _html_visible_text(product_text)
    price_match = re.search(r"(?<!\w)(?:US\s*)?\$\s?\d{1,5}(?:[,.]\d{2})?", visible)
    price = price_match.group(0) if price_match else ""
    host = canonical_host(urlsplit(product_url).hostname) or "external shop"
    local_href = os.path.relpath(product_entry, card_entry.parent).replace(os.sep, "/")
    safe_local = html.escape(quote(local_href, safe="/._-~"), quote=True)
    safe_image = html.escape(image_data_uri, quote=True)
    safe_online = html.escape(product_url, quote=True)
    safe_title = html.escape(title)
    safe_host = html.escape(host)
    safe_price = html.escape(price)
    card = f'''<!doctype html><html><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>{safe_title}</title><style>
html,body{{margin:0;min-height:100%;font-family:system-ui,-apple-system,sans-serif;background:#fff;color:#18202a}}*{{box-sizing:border-box}}.card{{display:grid;grid-template-columns:minmax(130px,34%) 1fr;gap:16px;padding:16px;border:1px solid #d9dee7;border-radius:12px;background:#fff;min-height:180px}}.image{{display:flex;align-items:center;justify-content:center;min-height:145px;background:#f4f6f8;border-radius:9px;overflow:hidden}}.image img{{width:100%;height:100%;max-height:220px;object-fit:contain}}.info{{display:flex;min-width:0;flex-direction:column;justify-content:center}}h1{{font-size:18px;line-height:1.25;margin:0 0 7px}}.host{{font-size:13px;color:#667085;margin-bottom:8px}}.price{{font-size:17px;font-weight:700;margin-bottom:12px}}.actions{{display:flex;flex-wrap:wrap;gap:8px}}a{{display:inline-block;padding:8px 11px;border-radius:8px;text-decoration:none;font-size:13px;font-weight:650}}.local{{background:#245fdb;color:#fff}}.online{{border:1px solid #aeb7c4;color:#27313d}}@media(max-width:520px){{.card{{grid-template-columns:1fr}}.image{{min-height:160px}}}}
</style></head><body><article class="card"><div class="image"><img src="{safe_image}" alt="{safe_title}"></div><div class="info"><h1>{safe_title}</h1><div class="host">{safe_host}</div><div class="price">{safe_price}</div><div class="actions"><a class="local" href="{safe_local}" target="_top">Open archived product</a><a class="online" href="{safe_online}" target="_blank" rel="noopener">Open original online</a></div></div></article></body></html>'''
    card_entry.parent.mkdir(parents=True, exist_ok=True)
    try:
        card_entry.write_text(card, encoding="utf-8")
    except OSError:
        return None
    return {
        "ok": True, "reason": "generated self-contained local card from the archived product image",
        "size": card_entry.stat().st_size, "visible_text": len(title), "images": 1,
        "local_images": 1, "remote_visible_images": 0,
    }


def refresh_external_product_cards(
    root: Path,
    source_url: str,
    mapping: dict[str, Path],
    log: LogFn,
) -> int:
    """Regenerate native cards from verified product pages without recrawling."""
    manifest_path = root / EXTERNAL_MANIFEST
    try:
        data = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return 0
    pages = data.get("pages") if isinstance(data, dict) else None
    if not isinstance(pages, dict):
        return 0
    refreshed = 0
    manifest_changed = False
    for embed_url, record in pages.items():
        if not isinstance(embed_url, str) or not isinstance(record, dict):
            continue
        if record.get("archiver") != "SiteVault native product card" or record.get("status") != "ok":
            continue
        product_url = external_product_url_for_embed(embed_url)
        entry_value = record.get("entry")
        if not product_url or not isinstance(entry_value, str):
            continue
        product_entry = external_mapping_lookup(mapping, product_url, source_url)
        card_entry = root / entry_value
        if (
            not product_entry or not product_entry.is_file()
            or _external_entry_is_resource_artifact(product_entry, product_url)
            or not _path_inside(card_entry, root)
        ):
            continue
        try:
            old_bytes = card_entry.read_bytes() if card_entry.is_file() else b""
        except OSError:
            old_bytes = b""
        quality = generate_static_embed_card(embed_url, product_url, product_entry, card_entry)
        if not quality:
            continue
        try:
            new_bytes = card_entry.read_bytes()
        except OSError:
            continue
        if new_bytes != old_bytes:
            backup = card_entry.with_name(card_entry.name + ".pre-5.2.4.bak")
            if old_bytes and not backup.exists():
                try:
                    backup.write_bytes(old_bytes)
                except OSError:
                    pass
            refreshed += 1
            manifest_changed = True
        if record.get("quality") != quality:
            record["quality"] = quality
            manifest_changed = True
    if manifest_changed:
        try:
            if isinstance(data, dict):
                data["version"] = APP_VERSION
            manifest_path.write_text(json.dumps(data, indent=2), encoding="utf-8")
        except OSError as exc:
            log(f"Warning: could not update refreshed product-card records: {exc}")
    if refreshed:
        log(
            f"Refreshed {refreshed} archived product card(s) from their verified local product photos; "
            "no external pages or videos were downloaded."
        )
    return refreshed


def archive_external_pages(config: CreateConfig, log: LogFn, progress: ProgressFn,
                           controller: ProcessController | None) -> dict[str, object]:
    root = resolve_siteone_export_root(config.output)
    limit = max(0, int(getattr(config, "external_limit", 0) or 0))
    requested_parallel = max(1, min(12, int(getattr(config, "external_workers", 4) or 4)))
    host_parallel = min(4, requested_parallel)
    modern = find_modern_siteone_binary(quiet=True)
    if not modern:
        raise RuntimeError(
            "The current SiteOne Crawler is required for fast external archiving. "
            "Re-run install.sh or run sitevault-install-siteone-current."
        )
    discovered = discover_external_page_links(root, config.url, limit, log)
    if not discovered:
        log("No direct external pages were found to archive.")
        return {"strategy": SITEONE_HYBRID_STRATEGY, "pages": {}, "changed_html": []}

    old_manifest = _old_external_manifest(root)
    old_strategy = str(old_manifest.get("strategy", ""))
    old_pages = old_manifest.get("pages", {}) if isinstance(old_manifest.get("pages"), dict) else {}
    if getattr(config, "_repair_only", False) and len(old_pages) >= 25:
        safety_limit = max(1000, len(old_pages) * 4)
        if len(discovered) > safety_limit:
            raise RuntimeError(
                "Safety stop: external-link discovery expanded from "
                f"{len(old_pages)} prior manifest entries to {len(discovered)} candidates. "
                "This usually means a generated external archive or backup was scanned as source content. "
                "No external crawl was started."
            )
    final_dir = root / EXTERNAL_ARCHIVE_DIR
    migration = old_strategy != SITEONE_HYBRID_STRATEGY
    if migration:
        capture_dir = root / f"{SITEONE_V5_STAGING_PREFIX}{os.getpid()}-{int(time.time())}"
        if capture_dir.exists():
            shutil.rmtree(capture_dir, ignore_errors=True)
        capture_dir.mkdir(parents=True)
        log("Migrating external pages to SiteVault 5's shared-resource SiteOne hybrid archive.")
    else:
        capture_dir = final_dir
        capture_dir.mkdir(parents=True, exist_ok=True)

    pages: dict[str, dict[str, object]] = {}
    card_urls: list[str] = []
    capture_urls: list[str] = []
    seen: set[str] = set()
    for url in discovered:
        skip = _external_skip_reason(url)
        if skip:
            pages[url] = {"status": "online-only", "requested_url": url, "resolved_url": url,
                          "quality": {"ok": False, "reason": skip}}
            continue
        product = external_product_url_for_embed(url)
        if product:
            card_urls.append(url)
            identity = external_url_identity(product)
            if identity not in seen:
                seen.add(identity)
                capture_urls.append(product)
            continue
        identity = external_url_identity(url)
        if identity not in seen:
            seen.add(identity)
            capture_urls.append(url)

    # Treat each meaningful external host's main URL as a first-class snapshot.
    # This makes store homepages such as rocknrescue.com available even when the
    # source site only linked directly to product pages.
    homepage_seeds: list[str] = []
    for existing in list(capture_urls):
        if _is_direct_document(existing):
            continue
        parsed = urlsplit(existing)
        if not parsed.hostname:
            continue
        homepage = f"{parsed.scheme or 'https'}://{parsed.netloc}/"
        identity = external_url_identity(homepage)
        if identity and identity not in seen:
            seen.add(identity)
            homepage_seeds.append(homepage)
    capture_urls.extend(homepage_seeds)
    if homepage_seeds:
        log(f"Added {len(homepage_seeds)} external host homepage seed(s), including main store URLs.")

    # Reuse already verified v5 pages without recapturing them.
    pending: list[str] = []
    reused = 0
    if not migration:
        reuse_indexes: dict[str, dict[str, Path]] = {}
        for url in capture_urls:
            info = old_pages.get(url)
            host_root = final_dir / _host_folder_name(urlsplit(url).hostname or "")
            host_key = str(host_root)
            if host_key not in reuse_indexes:
                reuse_indexes[host_key] = _index_export_html(host_root) if host_root.is_dir() else {}
            html_index = reuse_indexes[host_key]
            entry_value = info.get("entry") if isinstance(info, dict) else None
            entry = root / entry_value if isinstance(entry_value, str) else None
            if not entry or not entry.is_file():
                # A previous 5.0.x run may have rejected only the tiny redirect
                # wrapper even though the final destination was already captured.
                entry = _find_siteone_entry(host_root, url, html_index) if host_root.is_dir() else None
            elif file_looks_like_html(entry):
                entry = _follow_siteone_redirect_wrapper(entry, host_root, url, html_index)
            quality = validate_siteone_snapshot(entry, url, host_root)
            if quality.get("ok") and entry:
                old_archiver = info.get("archiver") if isinstance(info, dict) else None
                pages[url] = {
                    "status": "ok", "requested_url": url,
                    "resolved_url": _entry_resolved_url(entry, url),
                    "output": str(host_root.relative_to(root)),
                    "entry": str(entry.relative_to(root)), "reused": True,
                    "archiver": old_archiver or "SiteOne redirect-alias repair",
                    "quality": quality,
                }
                reused += 1
                if not isinstance(info, dict) or info.get("status") != "ok" or entry_value != str(entry.relative_to(root)):
                    log(f"Recovered existing redirected external page: {url} -> {pages[url]['resolved_url']}")
                continue
            pending.append(url)
    else:
        pending = list(capture_urls)
    if reused:
        log(f"Reusing {reused} verified SiteVault 5 external page(s).")

    groups: dict[str, list[str]] = {}
    for url in pending:
        host = canonical_host(urlsplit(url).hostname)
        if host:
            groups.setdefault(host, []).append(url)
    log(
        f"Fast external plan: {len(capture_urls)} meaningful page/document URL(s) across {len(groups)} host group(s); "
        f"{len(card_urls)} embedded card(s); {sum(1 for value in pages.values() if value.get('status') != 'ok')} filtered online-only destination(s)."
    )
    log(
        f"SiteOne host-group concurrency: {host_parallel}. Common assets are shared within each host archive; "
        "Chromium is reserved for pages that fail the fast pass."
    )
    browser = find_chromium_binary()
    cache_dir = Path.home() / ".cache" / "sitevault" / "siteone-v5"
    cache_dir.mkdir(parents=True, exist_ok=True)
    http_workers = max(4, min(12, requested_parallel * 2))
    browser_workers = min(4, requested_parallel)

    def run_group(item: tuple[str, list[str]], browser_mode: bool = False) -> tuple[str, int]:
        host, urls = item
        host_dir = capture_dir / _host_folder_name(host)
        code = _run_host_siteone(
            host, urls, host_dir, modern, cache_dir, http_workers,
            browser_mode, browser_workers, browser, log, controller,
        )
        return host, code

    completed_groups = 0
    if groups:
        with concurrent.futures.ThreadPoolExecutor(max_workers=host_parallel) as pool:
            future_map = {pool.submit(run_group, item, False): item[0] for item in groups.items()}
            for future in concurrent.futures.as_completed(future_map):
                host = future_map[future]
                if controller and controller.cancel_event.is_set():
                    break
                try:
                    _host, code = future.result()
                except Exception as exc:
                    code = 1
                    log(f"[{host}] SiteOne fast pass failed: {exc}")
                completed_groups += 1
                if code not in {0, 3}:
                    log(f"[{host}] SiteOne fast pass exited with status {code}; exported files will still be checked.")
                emit_progress(progress, 0.30 + 0.10 * completed_groups / max(1, len(groups)),
                              "Archiving external pages", f"Fast pass: {completed_groups} of {len(groups)} host groups")
    if controller and controller.cancel_event.is_set():
        return {"strategy": SITEONE_HYBRID_STRATEGY, "pages": pages, "cancelled": True}

    failed_by_host: dict[str, list[str]] = {}
    for host, urls in groups.items():
        host_dir = capture_dir / _host_folder_name(host)
        html_index = _index_export_html(host_dir)
        for url in urls:
            entry = _find_siteone_entry(host_dir, url, html_index)
            quality = validate_siteone_snapshot(entry, url, host_dir)
            if quality.get("ok") and entry:
                pages[url] = {
                    "status": "ok", "requested_url": url, "resolved_url": _entry_resolved_url(entry, url),
                    "output": str(host_dir.relative_to(root)), "entry": str(entry.relative_to(root)),
                    "reused": False, "archiver": "SiteOne fast HTTP", "quality": quality,
                }
                log(f"Captured external page (fast): {url}")
            else:
                log(f"Fast pass validation failed: {url} — {quality.get('reason')}")
                failed_by_host.setdefault(host, []).append(url)
                pages[url] = {
                    "status": "pending-browser", "requested_url": url, "resolved_url": url,
                    "quality": quality,
                }

    failed_total = sum(len(urls) for urls in failed_by_host.values())
    if failed_total and browser:
        log(f"SiteOne browser fallback: {failed_total} page(s) failed the fast pass across {len(failed_by_host)} host group(s).")
        completed = 0
        with concurrent.futures.ThreadPoolExecutor(max_workers=min(host_parallel, len(failed_by_host))) as pool:
            future_map = {pool.submit(run_group, item, True): item[0] for item in failed_by_host.items()}
            for future in concurrent.futures.as_completed(future_map):
                host = future_map[future]
                try:
                    _host, code = future.result()
                except Exception as exc:
                    code = 1
                    log(f"[{host}] SiteOne browser pass failed: {exc}")
                completed += 1
                if code not in {0, 3}:
                    log(f"[{host}] SiteOne browser pass exited with status {code}; output will still be checked.")
                emit_progress(progress, 0.40 + 0.07 * completed / max(1, len(failed_by_host)),
                              "Rendering difficult external pages", f"Browser pass: {completed} of {len(failed_by_host)} host groups")
        for host, urls in failed_by_host.items():
            host_dir = capture_dir / _host_folder_name(host)
            html_index = _index_export_html(host_dir)
            for url in urls:
                entry = _find_siteone_entry(host_dir, url, html_index)
                quality = validate_siteone_snapshot(entry, url, host_dir)
                if quality.get("ok") and entry:
                    pages[url] = {
                        "status": "ok", "requested_url": url, "resolved_url": _entry_resolved_url(entry, url),
                        "output": str(host_dir.relative_to(root)), "entry": str(entry.relative_to(root)),
                        "reused": False, "archiver": "SiteOne Chromium", "quality": quality,
                    }
                    log(f"Captured external page (browser): {url}")
                else:
                    log(f"Browser pass validation failed: {url} — {quality.get('reason')}")
                    pages[url] = {"status": "online-only", "requested_url": url, "resolved_url": url,
                                  "quality": quality}
    elif failed_total:
        log("Chromium was unavailable, so pages that failed the fast SiteOne pass remain online-only.")
        for urls in failed_by_host.values():
            for url in urls:
                pages[url]["status"] = "online-only"

    remaining = [url for url in capture_urls if not isinstance(pages.get(url), dict) or pages[url].get("status") != "ok"]
    browsertrix_mapping: dict[str, Path] = {}
    if remaining and find_browsertrix_runtime() and _replay_assets_available():
        browsertrix_mapping, _browsertrix_quality = _run_browsertrix_fallback(
            remaining, capture_dir, requested_parallel, log, controller
        )
        for url, entry in browsertrix_mapping.items():
            pages[url] = {
                "status": "ok", "requested_url": url, "resolved_url": url,
                "output": str(entry.parent.relative_to(root)), "entry": str(entry.relative_to(root)),
                "reused": False, "archiver": "Browsertrix visual snapshot",
                "quality": {"ok": True, "reason": "validated Browsertrix visual snapshot"},
            }
            log(f"Captured external page (Browsertrix replay): {url}")
    elif remaining:
        reason = "container runtime unavailable" if not find_browsertrix_runtime() else "ReplayWeb.page assets unavailable"
        log(f"Browsertrix fallback skipped for {len(remaining)} page(s): {reason}.")

    # Build a mapping from product URLs to verified local pages, then generate native cards.
    local_map: dict[str, Path] = {}
    for url, info in pages.items():
        if not isinstance(info, dict) or info.get("status") != "ok":
            continue
        value = info.get("entry")
        entry = root / str(value) if not migration and isinstance(value, str) else None
        if migration and isinstance(value, str):
            # Manifest paths currently point into the staging directory. They are rewritten after migration.
            try:
                entry = root / value
            except TypeError:
                entry = None
        if entry and entry.is_file():
            for alias in external_url_aliases(url, config.url):
                local_map[alias] = entry
    # During migration, entries are inside capture_dir but relative-to-root, so the same lookup works.
    cards = 0
    card_dir = capture_dir / "_sitevault_cards"
    for embed_url in card_urls:
        product_url = external_product_url_for_embed(embed_url)
        product_entry = external_mapping_lookup(local_map, product_url or "", config.url)
        if not product_entry:
            pages[embed_url] = {
                "status": "online-only", "requested_url": embed_url, "resolved_url": embed_url,
                "quality": {"ok": False, "reason": "product page was not archived; card stays online"},
            }
            continue
        card_entry = card_dir / singlefile_filename(embed_url)
        quality = generate_static_embed_card(embed_url, product_url or embed_url, product_entry, card_entry)
        if quality:
            pages[embed_url] = {
                "status": "ok", "requested_url": embed_url, "resolved_url": embed_url,
                "output": str(card_entry.parent.relative_to(root)), "entry": str(card_entry.relative_to(root)),
                "reused": False, "archiver": "SiteVault native product card", "quality": quality,
            }
            cards += 1
        else:
            pages[embed_url] = {
                "status": "online-only", "requested_url": embed_url, "resolved_url": embed_url,
                "quality": {"ok": False, "reason": "local product image metadata was unavailable"},
            }
    if cards:
        log(f"Generated {cards} native local product card(s) from SiteOne pages and local images.")

    if bool(getattr(config, "terminal_external_pages", True)):
        # Browsertrix wrappers are already one-page scoped; normal SiteOne HTML is terminalized here.
        for host_dir in [path for path in capture_dir.iterdir() if path.is_dir() and path.name not in {"browsertrix", "_sitevault_cards"}]:
            make_external_snapshot_terminal(host_dir, f"https://{host_dir.name}/", log)

    success_count = sum(1 for info in pages.values() if isinstance(info, dict) and info.get("status") == "ok")
    failed_count = sum(1 for info in pages.values() if isinstance(info, dict) and info.get("status") != "ok")
    if migration:
        if success_count == 0:
            shutil.rmtree(capture_dir, ignore_errors=True)
            raise RuntimeError("The SiteOne hybrid engine produced no verified external pages; the existing external archive was left untouched.")
        if final_dir.exists():
            backup = root / f"offline_external_pre_v5_{dt.datetime.now().strftime('%Y%m%d-%H%M%S')}"
            final_dir.rename(backup)
            log(f"Preserved the previous external archive at: {backup}")
        capture_dir.rename(final_dir)
        # Rewrite staging paths to their final offline_external paths.
        old_prefix = capture_dir.name + "/"
        for info in pages.values():
            if not isinstance(info, dict):
                continue
            for key in ("entry", "output"):
                value = info.get(key)
                if isinstance(value, str) and value.startswith(old_prefix):
                    info[key] = EXTERNAL_ARCHIVE_DIR + "/" + value[len(old_prefix):]

    manifest = {
        "application": APP_NAME, "version": APP_VERSION,
        "generated_at": dt.datetime.now(dt.timezone.utc).isoformat(),
        "strategy": SITEONE_HYBRID_STRATEGY, "external_limit": limit,
        "host_parallelism": host_parallel, "siteone_http_workers": http_workers,
        "browser_workers": browser_workers,
        "terminal_external_pages": bool(getattr(config, "terminal_external_pages", True)),
        "pages": pages, "successful": success_count, "failed": failed_count,
        "native_cards": cards, "browsertrix_pages": len(browsertrix_mapping), "changed_html": [],
    }
    (root / EXTERNAL_MANIFEST).write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    log(
        f"SiteOne hybrid external archive: {success_count} verified local destination(s); "
        f"{failed_count} intentionally online-only or failed destination(s)."
    )
    return manifest


def audit_external_snapshot_quality(root: Path, log: LogFn) -> list[str]:
    manifest = _old_external_manifest(root)
    pages = manifest.get("pages", {}) if isinstance(manifest.get("pages"), dict) else {}
    failures: list[str] = []
    verified = 0
    for url, info in pages.items():
        if not isinstance(url, str) or not isinstance(info, dict):
            continue
        if info.get("status") != "ok":
            quality = info.get("quality") if isinstance(info.get("quality"), dict) else {}
            failures.append(f"{url}: {quality.get('reason', 'not archived')}")
            continue
        entry_value = info.get("entry")
        entry = root / entry_value if isinstance(entry_value, str) else None
        if not entry or not entry.is_file():
            failures.append(f"{url}: mapped local entry is missing")
            continue
        if info.get("archiver") in {
            "Browsertrix WACZ", "Browsertrix visual snapshot",
            "Browsertrix historical WACZ", "Historical self-contained HTML",
            "SiteVault native product card",
        }:
            verified += 1
            continue
        host_root = root / EXTERNAL_ARCHIVE_DIR / _host_folder_name(urlsplit(url).hostname or "")
        quality = validate_siteone_snapshot(entry, url, host_root)
        if quality.get("ok"):
            verified += 1
        else:
            failures.append(f"{url}: {quality.get('reason')}")
    if failures:
        log(f"External quality audit: {verified} verified local destination(s); {len(failures)} remain online-only or failed.")
        for item in failures[:12]:
            log("  " + item)
        if len(failures) > 12:
            log(f"  … and {len(failures) - 12} more")
    else:
        log(f"External quality audit: OK ({verified} local destination(s) verified).")
    return failures


# ---------------------------------------------------------------------------
# SiteVault 5.2 isolated and bounded external rebuild engine
# ---------------------------------------------------------------------------

SITEONE_ISOLATED_STRATEGY = "siteone-isolated-v6"
SITEONE_ISOLATED_STAGING_PREFIX = ".sitevault-external-v6-staging-"
EXTERNAL_FAST_TIMEOUT = 150
EXTERNAL_BROWSER_TIMEOUT = 135
EXTERNAL_MAX_FILES = 1200
EXTERNAL_MAX_BYTES = 500 * 1024 * 1024
EXTERNAL_MAX_VISITED = 500
EXTERNAL_HOMEPAGE_LIMIT = 25

_TRACKING_QUERY_KEYS = {
    "fbclid", "gclid", "dclid", "msclkid", "mc_cid", "mc_eid", "_ga", "_gl",
    "igshid", "vero_id", "wickedid", "yclid", "ref_src", "spm",
}
_EXTERNAL_ASSET_SUFFIXES = {
    ".js", ".mjs", ".css", ".map", ".jpg", ".jpeg", ".png", ".gif", ".webp",
    ".avif", ".svg", ".ico", ".woff", ".woff2", ".ttf", ".otf", ".eot",
    ".mp3", ".mp4", ".webm", ".m4a", ".mov", ".avi",
}
_EXTERNAL_IGNORE_REGEX = (
    r"#(?:&quot;|%26quot%3b|&#(?:34|x22);|assets\.pinterest\.com|"
    r"googletagmanager\.com|google-analytics\.com|doubleclick\.net|"
    r"connect\.facebook\.net|static\.hotjar\.com|clarity\.ms|"
    r"/pinit(?:_main)?\.js(?:\?|$)|/collect(?:\?|$)|/analytics(?:\.min)?\.js(?:\?|$))#i"
)


def _clean_external_seed_url(raw: str, base_url: str) -> str | None:
    canonical = canonical_external_url(raw, base_url)
    if not canonical:
        return None
    lowered = canonical.lower()
    if any(token in lowered for token in ("&quot;", "%26quot%3b", "&#34;", "&#x22;")):
        return None
    try:
        parsed = urlsplit(canonical)
    except ValueError:
        return None
    host = canonical_host(parsed.hostname)
    if not host or host in {"localhost", "localhost.localdomain", "none", "n", "n/a"} or host.endswith(".local"):
        return None
    try:
        address = ipaddress.ip_address(host.strip("[]"))
    except ValueError:
        address = None
    if address and not address.is_global:
        return None
    if any(ch in (parsed.path or "") for ch in ('"', "'", "<", ">", "\\")):
        return None
    query_items = []
    for key, value in parse_qsl(parsed.query, keep_blank_values=True):
        low = key.lower()
        if low.startswith("utm_") or low in _TRACKING_QUERY_KEYS:
            continue
        query_items.append((key, value))
    query = urlencode(query_items, doseq=True)
    return urlunsplit((parsed.scheme, parsed.netloc, parsed.path or "/", query, ""))


def _external_seed_is_content_page(url: str) -> bool:
    path = unquote(urlsplit(url).path or "/")
    suffix = Path(path).suffix.lower()
    if suffix in _EXTERNAL_ASSET_SUFFIXES:
        return False
    return True


def discover_external_page_links(root: Path, source_url: str, limit: int, log: LogFn) -> list[str]:
    """Discover external destinations only from the primary mirror.

    Generated external archives, dated backups, staging trees, media, SiteVault
    backup files, malformed HTML-entity URLs, and direct static assets never
    become seeds. Stored online attributes are preferred so a clean rebuild can
    recover the original destination even when href/src currently points local.
    """
    source_host = canonical_host(urlsplit(source_url).hostname)
    excluded_hosts = {"youtube.com", "youtu.be", "youtube-nocookie.com"}
    primary: dict[str, tuple[int, int]] = {}
    embeds: dict[str, int] = {}
    primary_ids: set[str] = set()
    embed_ids: set[str] = set()
    order = 0
    skipped_generated = 0
    skipped_malformed = 0

    def acceptable(raw: str | None) -> str | None:
        nonlocal skipped_malformed
        if not raw:
            return None
        url = _clean_external_seed_url(raw, source_url)
        if not url:
            skipped_malformed += 1
            return None
        url = _normalize_discovered_external_url(url)
        host = canonical_host(urlsplit(url).hostname)
        if not host or host == source_host or host in excluded_hosts or host.endswith(".youtube.com"):
            return None
        if not _external_seed_is_content_page(url) and not _is_direct_document(url):
            return None
        return url

    for path in iter_files(root, HTML_EXTENSIONS):
        if (
            _is_sitevault_managed_archive_path(root, path)
            or any(part.startswith((SINGLEFILE_STAGING_PREFIX, SITEONE_V5_STAGING_PREFIX, SITEONE_ISOLATED_STAGING_PREFIX)) for part in path.parts)
            or "offline_media" in path.parts
            or path.name.endswith((".bak", ".pre-sitevault.bak", ".pre-sitevault-links.bak", ".pre-local-video.bak"))
        ):
            skipped_generated += 1
            continue
        try:
            text = path.read_text(encoding="latin-1")
        except OSError:
            continue
        for match in A_OPEN_RE.finditer(text):
            tag = match.group(0)
            found = get_attribute(tag, "data-sitevault-online") or get_attribute(tag, "href")
            url = acceptable(found[0] if found else None)
            if not url:
                continue
            identity = external_url_identity(url)
            if identity not in primary_ids:
                primary_ids.add(identity)
                primary[url] = (external_candidate_priority(url), order)
                order += 1
        for match in IFRAME_RE.finditer(text):
            element = match.group(0)
            opening = element[: element.find(">") + 1] if ">" in element else element
            classes = (get_attribute(opening, "class") or ("", None))[0].lower()
            stored = get_attribute(opening, "data-sitevault-online-src")
            raw = stored[0] if stored else None
            url = acceptable(raw) if raw else acceptable(iframe_external_url(element, source_url))
            if not url:
                continue
            path_lower = (urlsplit(url).path or "").lower()
            if "wp-embedded-content" in classes or "/embed/" in path_lower:
                identity = external_url_identity(url)
                if identity not in embed_ids:
                    embed_ids.add(identity)
                    embeds[url] = order
                    order += 1

    if skipped_generated:
        log(f"External discovery ignored {skipped_generated} generated archive/backup/media HTML file(s).")
    if skipped_malformed:
        log(f"External discovery rejected {skipped_malformed} malformed or unsafe URL candidate(s).")
    ordered = sorted(primary, key=lambda item: (primary[item][0], primary[item][1]))
    if len(ordered) > 750 and limit == 0:
        raise RuntimeError(
            f"Safety stop: the primary mirror produced {len(ordered)} direct external destinations. "
            "This is far above the expected one-hop set and no external crawl was started. "
            "Set a deliberate Maximum external links value after reviewing the source pages."
        )
    if limit > 0:
        selected = ordered[:limit]
        if len(ordered) > len(selected):
            log(f"External-link archive limit reached ({limit}); {len(ordered) - len(selected)} lower-priority links stay online-only.")
    else:
        selected = ordered
    embed_urls = [url for url in sorted(embeds, key=embeds.get) if url not in selected]
    if embed_urls:
        selected.extend(embed_urls)
        log(f"Added {len(embed_urls)} external embedded-card endpoint(s) for offline iframe playback.")
    log(f"Primary-mirror discovery selected {len(ordered)} direct external destination(s).")
    return selected


def _homepage_seed_candidates(urls: list[str]) -> list[str]:
    by_host: dict[str, list[tuple[int, str]]] = {}
    for order, url in enumerate(urls):
        if _is_direct_document(url):
            continue
        parsed = urlsplit(url)
        host = canonical_host(parsed.hostname)
        if not host:
            continue
        by_host.setdefault(host, []).append((order, url))
    ranked: list[tuple[int, int, str]] = []
    product_markers = ("/product/", "/products/", "/product-category/", "/collections/", "/shop/", "/store/")
    for host, items in by_host.items():
        product_count = sum(any(marker in (urlsplit(url).path or "").lower() for marker in product_markers) for _order, url in items)
        if product_count == 0 and len(items) < 2:
            continue
        first_order, first_url = min(items)
        parsed = urlsplit(first_url)
        homepage = urlunsplit((parsed.scheme or "https", parsed.netloc, "/", "", ""))
        ranked.append((-product_count, first_order, homepage))
    ranked.sort()
    return [homepage for _product_rank, _order, homepage in ranked[:EXTERNAL_HOMEPAGE_LIMIT]]


def _external_job_dir(capture_root: Path, url: str) -> Path:
    parsed = urlsplit(url)
    host = _host_folder_name(parsed.hostname or "external")
    slug = re.sub(r"[^A-Za-z0-9._-]+", "-", (parsed.path.strip("/") or "home"))[:64].strip("-") or "home"
    digest = hashlib.sha256(url.encode("utf-8")).hexdigest()[:14]
    return capture_root / host / f"{slug}-{digest}"



def _tiny_redirect_url(path: Path, requested_url: str) -> str | None:
    try:
        if not path.is_file() or path.stat().st_size > 32768:
            return None
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    def acceptable(target: str | None) -> str | None:
        if not target:
            return None
        candidate = _clean_external_seed_url(target, requested_url)
        if not candidate:
            return None
        parsed = urlsplit(candidate)
        path_value = unquote(parsed.path or "/")
        first_segment = next((part for part in path_value.split("/") if part), "")
        # SiteOne sometimes writes a local export artifact into a meta refresh,
        # such as /_example.com/page.html. It is not an online destination.
        if first_segment.startswith("_") and "." in first_segment:
            return None
        if not _external_seed_is_content_page(candidate) and not _is_direct_document(candidate):
            return None
        if re.search(r"(?i)(?:^|/)(?:404|error|not-found)(?:[./?_-]|$)", path_value):
            return None
        if _external_skip_reason(candidate):
            return None
        if external_url_identity(candidate) == external_url_identity(requested_url):
            return None
        return candidate

    target = acceptable(_meta_refresh_target(text))
    if target:
        return target
    match = re.search(r"(?im)^\s*location\s*:\s*(https?://\S+)", text)
    if match:
        return acceptable(match.group(1).strip())
    return None


def _find_siteone_entry(export_dir: Path, url: str, html_index: dict[str, Path] | None = None) -> Path | None:
    """Select the substantive captured page, never a tiny redirect artifact.

    Isolated v5.1 jobs contain only one requested destination, so when SiteOne
    stores the original URL as a tiny redirect wrapper and the final cross-domain
    page elsewhere in the job, the unique substantial HTML document is safe to use.
    """
    html_index = html_index or _index_export_html(export_dir)
    tiny_candidates: list[Path] = []
    direct_document = _is_direct_document(url)
    for candidate in _url_path_candidates(export_dir, url):
        if not candidate.is_file():
            continue
        if _external_entry_is_resource_artifact(candidate, url):
            continue
        if file_looks_like_html(candidate):
            normalized = ensure_external_entry_html(candidate) or candidate
            followed = _follow_siteone_redirect_wrapper(normalized, export_dir, url, html_index)
            try:
                visible = len(_html_visible_text(followed.read_text(encoding="utf-8", errors="replace"))) if file_looks_like_html(followed) else 0
                size = followed.stat().st_size
            except OSError:
                visible, size = 0, 0
            if size >= 1500 or visible >= 100:
                return followed
            tiny_candidates.append(followed)
            continue
        try:
            size = candidate.stat().st_size
        except OSError:
            size = 0
        if direct_document and size >= 1024:
            return candidate
        tiny_candidates.append(candidate)

    # Canonical/og:url identity is stronger than the requested path.
    for alias in external_url_aliases(url, url):
        candidate = html_index.get(alias)
        if candidate and candidate.is_file() and not _external_entry_is_resource_artifact(candidate, url):
            normalized = ensure_external_entry_html(candidate) or candidate
            return _follow_siteone_redirect_wrapper(normalized, export_dir, url, html_index)

    # Resolve explicit destinations embedded in tiny SiteOne redirect artifacts.
    redirect_urls: list[str] = []
    for wrapper in tiny_candidates:
        target = _tiny_redirect_url(wrapper, url)
        if target:
            redirect_urls.append(target)
            for alias in external_url_aliases(target, url):
                candidate = html_index.get(alias)
                if candidate and candidate.is_file() and not _external_entry_is_resource_artifact(candidate, target):
                    normalized = ensure_external_entry_html(candidate) or candidate
                    return _follow_siteone_redirect_wrapper(normalized, export_dir, target, html_index)

    substantial: list[tuple[int, int, int, Path]] = []
    wanted_urls = [url, *redirect_urls]
    wanted_parts = [part.lower() for wanted in wanted_urls for part in unquote(urlsplit(wanted).path).split("/") if part]
    for candidate in iter_html_documents(export_dir):
        if _external_entry_is_resource_artifact(candidate, url):
            continue
        try:
            text = candidate.read_text(encoding="utf-8", errors="replace")
            visible = len(_html_visible_text(text))
            size = candidate.stat().st_size
        except OSError:
            continue
        if size < 1500 and visible < 100:
            continue
        rel_parts = [part.lower() for part in candidate.relative_to(export_dir).parts]
        path_score = sum(1 for part in wanted_parts if any(part in rel for rel in rel_parts))
        identity_score = 0
        represented = _entry_resolved_url(candidate, url)
        represented_aliases = set(external_url_aliases(represented, url))
        for wanted in wanted_urls:
            if represented_aliases.intersection(external_url_aliases(wanted, url)):
                identity_score = 3
                break
        substantial.append((identity_score, path_score, size, candidate))
    if substantial:
        substantial.sort(key=lambda item: (item[0], item[1], item[2]), reverse=True)
        best = substantial[0]
        # In an isolated job, a unique substantial document is the redirect destination
        # even when the tiny wrapper omitted parseable metadata.
        isolated = (export_dir / ".sitevault-url.txt").is_file() or any(
            part.startswith(SITEONE_ISOLATED_STAGING_PREFIX) for part in export_dir.parts
        )
        if best[0] > 0 or best[1] > 0 or (isolated and len(substantial) == 1):
            normalized = ensure_external_entry_html(best[3]) or best[3]
            return _follow_siteone_redirect_wrapper(normalized, export_dir, _entry_resolved_url(normalized, url), html_index)
    return tiny_candidates[0] if tiny_candidates else None


def _directory_metrics(root: Path) -> tuple[int, int]:
    files = 0
    total = 0
    if not root.exists():
        return files, total
    for path in root.rglob("*"):
        try:
            if path.is_file():
                files += 1
                total += path.stat().st_size
        except OSError:
            continue
    return files, total


def _terminate_process_tree(process: subprocess.Popen[str]) -> None:
    if process.poll() is not None:
        return
    try:
        if os.name == "posix":
            os.killpg(os.getpgid(process.pid), signal.SIGTERM)
        else:
            process.terminate()
    except (OSError, ProcessLookupError):
        try:
            process.terminate()
        except OSError:
            return
    deadline = time.monotonic() + 4
    while process.poll() is None and time.monotonic() < deadline:
        time.sleep(0.1)
    if process.poll() is None:
        try:
            if os.name == "posix":
                os.killpg(os.getpgid(process.pid), signal.SIGKILL)
            else:
                process.kill()
        except (OSError, ProcessLookupError):
            pass


def _guarded_external_process(command: list[str], job_dir: Path, label: str, timeout: int,
                              log: LogFn, controller: ProcessController | None, *,
                              max_files: int | None = None,
                              max_bytes: int | None = None) -> tuple[int, str | None, dict[str, int]]:
    """Run one SiteOne page job without flooding the GUI or allowing runaway output."""
    max_files = EXTERNAL_MAX_FILES if max_files is None else max_files
    max_bytes = EXTERNAL_MAX_BYTES if max_bytes is None else max_bytes
    job_dir.mkdir(parents=True, exist_ok=True)
    raw_log = job_dir / ".sitevault-job.log"
    process = subprocess.Popen(
        command, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
        errors="replace", bufsize=1, start_new_session=(os.name == "posix"),
    )
    if controller:
        controller.register(process)
    line_queue: queue.Queue[str | None] = queue.Queue()

    def reader() -> None:
        assert process.stdout is not None
        try:
            for line in process.stdout:
                line_queue.put(line)
        finally:
            line_queue.put(None)

    threading.Thread(target=reader, daemon=True).start()
    started = time.monotonic()
    last_heartbeat = started
    last_guard_check = started
    recent_errors: deque[str] = deque(maxlen=8)
    line_count = 0
    guard_reason: str | None = None
    reader_done = False
    with raw_log.open("w", encoding="utf-8", errors="replace") as handle:
        while True:
            try:
                item = line_queue.get(timeout=0.25)
            except queue.Empty:
                item = ""
            if item is None:
                reader_done = True
            elif item:
                handle.write(item)
                line_count += 1
                plain = strip_ansi(item).strip()
                if re.search(r"(?i)(error|fatal|exception|timed out|denied|captcha|too many)", plain):
                    recent_errors.append(plain[:500])
            now = time.monotonic()
            if controller and controller.cancel_event.is_set():
                guard_reason = "cancelled"
            elif now - started > timeout:
                guard_reason = f"time limit exceeded ({timeout}s)"
            if guard_reason is None and now - last_guard_check >= 1:
                file_count, total_bytes = _directory_metrics(job_dir)
                if file_count > max_files:
                    guard_reason = f"file limit exceeded ({file_count} > {max_files})"
                elif total_bytes > max_bytes:
                    guard_reason = f"disk limit exceeded ({total_bytes / (1024 * 1024):.1f} MiB)"
                if now - last_heartbeat >= 5:
                    log(f"{label}: {file_count} files, {total_bytes / (1024 * 1024):.1f} MiB staged, {int(now - started)}s elapsed")
                    last_heartbeat = now
                last_guard_check = now
            if guard_reason and process.poll() is None:
                _terminate_process_tree(process)
            if process.poll() is not None and (reader_done or line_queue.empty()):
                break
        code = int(process.wait())
    if controller:
        controller.unregister(process)
    files, total = _directory_metrics(job_dir)
    if guard_reason and guard_reason != "cancelled":
        log(f"{label}: stopped by safety guard — {guard_reason}.")
    if code not in {0, 3, 130} and recent_errors:
        for item in recent_errors:
            log(f"{label} detail: {item}")
    return code, guard_reason, {"files": files, "bytes": total, "lines": line_count}


def _append_supported(command: list[str], help_text: str, option: str) -> None:
    if siteone_option_supported(help_text, option):
        command.append(option)


def _isolated_siteone_command(binary: str, help_text: str, url: str, url_file: Path,
                              job_dir: Path, cache_dir: Path, browser: bool,
                              browser_path: str | None) -> list[str]:
    command = [binary, f"--url-list={url_file}"]
    for option in (
        "--single-page",
        f"--offline-export-dir={job_dir}",
        "--offline-export-preserve-url-structure",
        "--allowed-domain-for-external-files=*",
        "--force-relative-urls",
        "--ignore-store-file-error",
        "--remove-all-anchor-listeners",
        "--offline-export-remove-unwanted-code=1",
        "--ignore-html-comments",
        "--remove-query-params",
        f"--ignore-regex={_EXTERNAL_IGNORE_REGEX}",
        "--workers=4",
        "--max-reqs-per-sec=6",
        "--timeout=12",
        "--memory-limit=1536M",
        "--max-queue-length=700",
        f"--max-visited-urls={EXTERNAL_MAX_VISITED if not browser else EXTERNAL_MAX_VISITED + 150}",
        "--max-skipped-urls=1500",
        "--max-url-length=1200",
        "--max-non200-responses-per-basename=3",
        "--result-storage=file",
        f"--result-storage-dir={job_dir / '.sitevault-result-storage'}",
        f"--http-cache-dir={cache_dir}",
        "--http-cache-ttl=2h",
        "--http-cache-compression",
        "--analyzer-filter-regex=#(?!)#",
        "--output-html-report=",
        f"--output-json-file={job_dir / '.sitevault-report.json'}",
        "--output-text-file=",
        "--hide-progress-bar",
        "--no-color",
        "--console-width=160",
    ):
        _append_supported(command, help_text, option)
    if not browser:
        _append_supported(command, help_text, "--disable-javascript")
    else:
        _append_supported(command, help_text, "--browser")
        _append_supported(command, help_text, "--browser-workers=1")
        _append_supported(command, help_text, "--browser-wait=domcontentloaded")
        _append_supported(command, help_text, "--browser-wait-extra=1200")
        _append_supported(command, help_text, "--browser-timeout=30")
        if browser_path:
            _append_supported(command, help_text, f"--browser-path={browser_path}")
    return command


def _capture_isolated_page(binary: str, help_text: str, url: str, capture_root: Path,
                           cache_dir: Path, browser: bool, browser_path: str | None,
                           log: LogFn, controller: ProcessController | None,
                           ordinal: int, total: int) -> tuple[Path | None, dict[str, object], Path, str | None]:
    job_dir = _external_job_dir(capture_root, url)
    if job_dir.exists():
        shutil.rmtree(job_dir, ignore_errors=True)
    job_dir.mkdir(parents=True)
    url_file = job_dir / ".sitevault-url.txt"
    url_file.write_text(url + "\n", encoding="utf-8")
    mode = "Chromium retry" if browser else "fast capture"
    host = canonical_host(urlsplit(url).hostname) or "external"
    label = f"[{ordinal}/{total}] {host} {mode}"
    log(f"{label}: {url}")
    command = _isolated_siteone_command(binary, help_text, url, url_file, job_dir, cache_dir, browser, browser_path)
    code, guard, metrics = _guarded_external_process(
        command, job_dir, label,
        EXTERNAL_BROWSER_TIMEOUT if browser else EXTERNAL_FAST_TIMEOUT,
        log, controller,
    )
    if guard == "cancelled":
        return None, {"ok": False, "reason": "cancelled", **metrics}, job_dir, guard
    alias_count = _materialize_siteone_asset_aliases(job_dir)
    if alias_count:
        log(f"{label}: repaired {alias_count} SiteOne query-hash asset filename mismatch(es).")
    html_index = _index_export_html(job_dir)
    entry = _find_siteone_entry(job_dir, url, html_index)
    quality = validate_siteone_snapshot(entry, url, job_dir)
    quality.update({f"job_{key}": value for key, value in metrics.items()})
    if guard and not quality.get("ok"):
        quality["reason"] = f"{quality.get('reason', 'capture failed')}; safety guard: {guard}"
    if code not in {0, 3} and not quality.get("ok"):
        quality["process_exit"] = code
    return entry, quality, job_dir, guard



def _browsertrix_record_quality(item: dict[str, object]) -> dict[str, object]:
    status = item.get("status")
    load_state = item.get("loadState")
    title = str(item.get("title") or "").strip()
    text_value = item.get("text")
    visible_text = len(text_value.strip()) if isinstance(text_value, str) else 0
    reason = "Browsertrix page record passed"
    ok = True
    if not isinstance(status, int) or not 200 <= status < 400:
        ok = False
        reason = f"Browsertrix returned HTTP {status if status is not None else 'no response'}"
    elif not isinstance(load_state, int) or load_state < 2:
        ok = False
        reason = "Browsertrix did not finish loading the page"
    elif re.search(r"(?i)\b(?:404|not found|access denied|captcha|just a moment|service unavailable)\b", title):
        ok = False
        reason = f"Browsertrix captured an error/challenge page: {title}"
    elif visible_text < 160:
        ok = False
        reason = f"Browsertrix capture has too little visible text ({visible_text} characters)"
    return {
        "ok": ok, "reason": reason, "status": status, "load_state": load_state,
        "title": title, "visible_text": visible_text,
    }


def _run_browsertrix_fallback(urls: list[str], capture_root: Path, workers: int, log: LogFn,
                              controller: ProcessController | None, *, namespace: str = "live",
                              display_urls: dict[str, str] | None = None,
                              historical_timestamps: dict[str, str] | None = None
                              ) -> tuple[dict[str, Path], dict[str, dict[str, object]]]:
    runtime = find_browsertrix_runtime()
    if not runtime or not urls or not _replay_assets_available():
        return {}, {}
    selected = urls[:60]
    if len(urls) > len(selected):
        log(f"Browsertrix safety cap: {len(selected)} of {len(urls)} difficult pages will be attempted; the rest remain online-only.")
    safe_namespace = re.sub(r"[^a-z0-9_-]+", "-", namespace.lower()).strip("-") or "live"
    work = capture_root / "browsertrix" / safe_namespace
    if work.exists():
        shutil.rmtree(work, ignore_errors=True)
    work.mkdir(parents=True)
    seeds = work / "seeds.txt"
    seeds.write_text("\n".join(selected) + "\n", encoding="utf-8")
    collection = f"sitevault-{safe_namespace}"
    command = [
        runtime, "run", "--rm", "-v", f"{work.resolve()}:/crawls",
        BROWSERTRIX_IMAGE, "crawl", "--seedFile", "/crawls/seeds.txt",
        "--scopeType", "page", "--workers", str(max(1, min(4, workers))),
        "--pageLimit", str(max(1, len(selected) * 2)), "--addRedirectedSeeds",
        "--waitUntil", "domcontentloaded", "--pageLoadTimeout", "45",
        "--behaviorTimeout", "18", "--netIdleWait", "1", "--maxPageRetries", "2",
        "--blockAds", "--generateWACZ", "--text", "to-pages",
        "--screenshot", "fullPage",
        "--collection", collection, "--overwrite", "--headless",
    ]
    log(f"Browsertrix {safe_namespace} fallback: {len(selected)} exact one-page seed(s), {max(1, min(4, workers))} browser worker(s).")
    code, guard, _metrics = _guarded_external_process(
        command, work, "Browsertrix fallback", 1800, log, controller,
        max_files=6000, max_bytes=4 * 1024 * 1024 * 1024,
    )
    if guard == "cancelled":
        return {}, {}
    if guard or code != 0:
        log(f"Browsertrix did not complete successfully (exit {code}{'; ' + guard if guard else ''}); its pages remain online-only.")
        return {}, {}
    wacz_files = list(work.rglob("*.wacz"))
    if not wacz_files:
        log("Browsertrix completed but produced no WACZ file.")
        return {}, {}
    wacz = max(wacz_files, key=lambda path: path.stat().st_size)
    final_wacz = work / "sitevault-external.wacz"
    if wacz.resolve() != final_wacz.resolve():
        shutil.copy2(wacz, final_wacz)
    pages_dir = work / "pages"
    replay_dir = work / "replay"
    pages_dir.mkdir(exist_ok=True)
    if not _copy_replay_assets(replay_dir):
        return {}, {}
    records: list[dict[str, object]] = []
    for pages_file in work.rglob("pages.jsonl"):
        try:
            for line in pages_file.read_text(encoding="utf-8", errors="replace").splitlines():
                try:
                    item = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if isinstance(item, dict) and isinstance(item.get("url"), str):
                    records.append(item)
        except OSError:
            continue
    mapping: dict[str, Path] = {}
    qualities: dict[str, dict[str, object]] = {}
    screenshots = _browsertrix_fullpage_screenshots(work)
    screenshots_dir = work / "screenshots"
    screenshots_dir.mkdir(exist_ok=True)
    for url in selected:
        aliases = set(external_url_aliases(url, url))
        matching = [
            item for item in records
            if any(alias in aliases for alias in external_url_aliases(str(item.get("url") or ""), url))
        ]
        quality = next((_browsertrix_record_quality(item) for item in matching
                        if _browsertrix_record_quality(item).get("ok")), None)
        if quality is None:
            quality = _browsertrix_record_quality(matching[-1]) if matching else {
                "ok": False, "reason": "Browsertrix produced no page record for this seed",
                "status": None, "load_state": 0, "title": "", "visible_text": 0,
            }
        qualities[url] = quality
        if not quality.get("ok"):
            log(f"Browsertrix rejected {url}: {quality.get('reason')}")
            continue
        screenshot_match = next(
            (
                (captured_url, image)
                for captured_url, image in screenshots.items()
                if any(
                    alias in aliases
                    for alias in external_url_aliases(captured_url, url)
                )
            ),
            None,
        )
        if not screenshot_match:
            quality = dict(quality)
            quality.update({"ok": False, "reason": "Browsertrix produced no full-page visual snapshot"})
            qualities[url] = quality
            log(f"Browsertrix rejected {url}: {quality.get('reason')}")
            continue
        _captured_url, screenshot = screenshot_match
        matching_record = next(
            (item for item in matching if _browsertrix_record_quality(item).get("ok")),
            matching[-1] if matching else {},
        )
        image_name = hashlib.sha256(url.encode("utf-8")).hexdigest()[:20] + ".png"
        image_path = screenshots_dir / image_name
        image_path.write_bytes(screenshot)
        name = hashlib.sha256(url.encode("utf-8")).hexdigest()[:20] + ".html"
        wrapper = pages_dir / name
        wrapper.write_text(
            _browsertrix_visual_wrapper(
                (display_urls or {}).get(url) or url,
                f"../screenshots/{image_name}",
                title=str(matching_record.get("title") or ""),
                extracted_text=str(matching_record.get("text") or ""),
            ),
            encoding="utf-8",
        )
        quality = dict(quality)
        quality.update({
            "capture_format": "rendered full-page image",
            "screenshot_bytes": len(screenshot),
            "searchable_text": len(str(matching_record.get("text") or "")),
            "terminal": True,
        })
        qualities[url] = quality
        mapping[url] = wrapper
    return mapping, qualities


def _run_browsertrix_batches(
    urls: list[str], capture_root: Path, workers: int, log: LogFn,
    controller: ProcessController | None, *, namespace: str,
    display_urls: dict[str, str] | None = None,
    historical_timestamps: dict[str, str] | None = None,
) -> tuple[dict[str, Path], dict[str, dict[str, object]]]:
    """Run bounded WACZ batches so one large recovery queue cannot exhaust the browser heap."""
    combined: dict[str, Path] = {}
    qualities: dict[str, dict[str, object]] = {}
    batch_size = 25
    total_batches = (len(urls) + batch_size - 1) // batch_size
    for batch_index in range(total_batches):
        if controller and controller.cancel_event.is_set():
            break
        chunk = urls[batch_index * batch_size:(batch_index + 1) * batch_size]
        batch_namespace = f"{namespace}-{batch_index + 1:03d}"
        log(f"Browsertrix {namespace} batch {batch_index + 1} of {total_batches}: {len(chunk)} page(s).")
        mapping, batch_quality = _run_browsertrix_fallback(
            chunk, capture_root, workers, log, controller,
            namespace=batch_namespace,
            display_urls=display_urls,
            historical_timestamps=historical_timestamps,
        )
        combined.update(mapping)
        qualities.update(batch_quality)
    return combined, qualities


def _wayback_snapshot(url: str, cache_dir: Path, log: LogFn) -> dict[str, str] | None:
    """Return the newest distinct successful HTML snapshot, with polite caching/backoff."""
    cache_dir.mkdir(parents=True, exist_ok=True)
    cache_file = cache_dir / (hashlib.sha256(url.encode("utf-8")).hexdigest() + ".json")
    try:
        if cache_file.is_file():
            cached = json.loads(cache_file.read_text(encoding="utf-8"))
            return cached if isinstance(cached, dict) and cached.get("snapshot_url") else None
    except (OSError, json.JSONDecodeError):
        pass
    params = urlencode([
        ("url", url), ("output", "json"), ("filter", "statuscode:200"),
        ("filter", "mimetype:text/html"),
        ("fl", "timestamp,original,statuscode,mimetype,digest"),
        ("collapse", "digest"), ("limit", "-10"),
    ])
    endpoint = "https://web.archive.org/cdx/search/cdx?" + params
    rows: object | None = None
    for attempt, delay in enumerate((0, 3, 8, 15), start=1):
        if delay:
            time.sleep(delay)
        request = urllib.request.Request(
            endpoint,
            headers={"User-Agent": f"SiteVault/{APP_VERSION} one-page archival recovery"},
        )
        try:
            with urllib.request.urlopen(request, timeout=40) as response:
                rows = json.loads(response.read().decode("utf-8", errors="replace"))
            break
        except urllib.error.HTTPError as exc:
            if exc.code == 429 and attempt < 4:
                log(f"Public archive rate limit for {url}; retrying slowly ({attempt}/4).")
                continue
            log(f"Public archive lookup failed for {url}: HTTP {exc.code}")
            break
        except (OSError, ValueError, json.JSONDecodeError) as exc:
            if attempt < 4:
                continue
            log(f"Public archive lookup failed for {url}: {exc}")
    result: dict[str, str] | None = None
    if isinstance(rows, list) and len(rows) > 1:
        header = rows[0] if isinstance(rows[0], list) else []
        try:
            timestamp_index = header.index("timestamp")
            original_index = header.index("original")
        except ValueError:
            timestamp_index = original_index = -1
        candidates = [row for row in rows[1:] if isinstance(row, list)]
        if candidates and timestamp_index >= 0 and original_index >= 0:
            row = candidates[-1]
            if len(row) > max(timestamp_index, original_index):
                timestamp = str(row[timestamp_index])
                original = str(row[original_index])
                if re.fullmatch(r"\d{14}", timestamp) and re.match(r"(?i)^https?://", original):
                    result = {
                        "provider": "Internet Archive Wayback Machine",
                        "timestamp": timestamp,
                        "original_url": original,
                        "snapshot_url": f"https://web.archive.org/web/{timestamp}/{original}",
                    }
    try:
        cache_file.write_text(json.dumps(result or {}, indent=2), encoding="utf-8")
    except OSError:
        pass
    return result


def _historical_browsertrix_recovery(
    urls: list[str], capture_root: Path, workers: int, log: LogFn,
    controller: ProcessController | None,
) -> tuple[dict[str, Path], dict[str, dict[str, object]]]:
    """Create self-contained static pages from public historical snapshots.

    A normal Wayback playback page contains Wayback's own replay runtime.  If
    that page is recorded into WACZ and replayed again through ReplayWeb.page,
    the two URL-rewriting runtimes can recurse and leave an apparently valid
    but blank viewer.  Historical recovery therefore uses a short-lived,
    script-free SingleFile process per page.  Live difficult pages continue to
    use Browsertrix/WACZ; this special path is only for the final historical
    fallback.
    """
    cache = capture_root / ".sitevault-public-archive-cache"
    snapshot_by_original: dict[str, dict[str, str]] = {}
    log(f"Public web-archive fallback: checking {len(urls)} still-missing page(s) with cached, rate-limited requests.")
    for index, url in enumerate(urls, start=1):
        if controller and controller.cancel_event.is_set():
            break
        snapshot = _wayback_snapshot(url, cache, log)
        if snapshot:
            snapshot_by_original[url] = snapshot
            log(f"Historical snapshot found ({index}/{len(urls)}): {url} — {snapshot['timestamp']}")
    if not snapshot_by_original:
        return {}, {}
    singlefile = find_singlefile_binary()
    browser = find_chromium_binary()
    if not singlefile or not browser:
        missing = "SingleFile CLI" if not singlefile else "Chrome/Chromium"
        log(f"Historical snapshot fallback skipped: {missing} is unavailable.")
        return {}, {}

    history_root = capture_root / "browsertrix" / "history-static"
    history_root.mkdir(parents=True, exist_ok=True)

    def capture_one(original: str, snapshot: dict[str, str]) -> tuple[str, Path | None, dict[str, object]]:
        token = hashlib.sha256(original.encode("utf-8")).hexdigest()[:20]
        job = history_root / token
        job.mkdir(parents=True, exist_ok=True)
        entry = job / "index.html"
        error_file = job / ".singlefile-errors.log"
        command = [
            singlefile, snapshot["snapshot_url"], str(entry),
            "--filename-conflict-action=overwrite",
            f"--browser-executable-path={browser}", "--browser-headless=true",
            "--browser-load-max-time=45000", "--browser-capture-max-time=45000",
            "--browser-wait-until=domContentLoaded", "--browser-wait-until-delay=1500",
            "--browser-wait-until-fallback=true", "--browser-wait-delay=2000",
            "--load-deferred-images=true", "--load-deferred-images-dispatch-scroll-event=true",
            "--load-deferred-images-max-idle-time=4000", "--block-scripts=true",
            "--block-videos=true", "--block-audios=true", "--remove-frames=true",
            "--remove-hidden-elements=false", "--remove-unused-styles=true",
            "--remove-unused-fonts=true", "--remove-alternative-images=true",
            "--remove-alternative-fonts=true", "--remove-alternative-medias=true",
            "--compress-content=false", "--compress-HTML=true", "--insert-meta-CSP=true",
            "--save-original-URLs=true", "--resolve-links=true",
            "--removed-elements-selector=#wm-ipp-base,#donato",
            f"--errors-file={error_file}",
        ]
        label = f"Historical snapshot {canonical_host(urlsplit(original).hostname) or original}"
        code, guard, _metrics = _guarded_external_process(
            command, job, label, 90, log, controller,
            max_files=40, max_bytes=300 * 1024 * 1024,
        )
        if guard == "cancelled":
            return original, None, {"ok": False, "reason": "cancelled"}
        if guard or code != 0 or not entry.is_file():
            reason = guard or f"SingleFile exited with status {code}"
            return original, None, {"ok": False, "reason": reason}
        terminalize_singlefile_snapshot(
            entry, original, log, historical_timestamp=snapshot["timestamp"]
        )
        neutralized = _neutralize_historical_remote_resources(entry)
        quality = validate_singlefile_snapshot(entry, original)
        quality["neutralized_remote_resources"] = neutralized
        if quality.get("ok"):
            quality["reason"] = "self-contained historical snapshot passed"
        return original, entry if quality.get("ok") else None, quality

    captured: dict[str, Path] = {}
    qualities: dict[str, dict[str, object]] = {}
    actual_workers = min(2, max(1, workers), len(snapshot_by_original))
    with concurrent.futures.ThreadPoolExecutor(max_workers=actual_workers) as pool:
        futures = {
            pool.submit(capture_one, original, snapshot): original
            for original, snapshot in snapshot_by_original.items()
        }
        for future in concurrent.futures.as_completed(futures):
            original = futures[future]
            try:
                _original, entry, quality = future.result()
            except Exception as exc:
                entry = None
                quality = {"ok": False, "reason": f"historical capture error: {exc}"}
            qualities[original] = quality
            if entry:
                captured[original] = entry
                log(f"Recovered historical page as self-contained HTML: {original}")
            else:
                log(f"Historical snapshot rejected: {original} — {quality.get('reason')}")

    mapping: dict[str, Path] = {}
    metadata: dict[str, dict[str, object]] = {}
    for original, snapshot in snapshot_by_original.items():
        quality = dict(qualities.get(original, {"ok": False, "reason": "historical page was not captured"}))
        quality.update({
            "historical": True, "archive_provider": snapshot["provider"],
            "archive_timestamp": snapshot["timestamp"], "snapshot_url": snapshot["snapshot_url"],
            "capture_format": "self-contained HTML", "nested_replay": False,
        })
        metadata[original] = quality
        if original in captured and quality.get("ok"):
            mapping[original] = captured[original]
    return mapping, metadata


def _restore_primary_external_urls(root: Path, source_url: str, log: LogFn) -> None:
    """Legacy no-op retained for compatibility.

    Older releases rewrote the primary mirror to online URLs before staging an
    external rebuild. A cancellation or crawler failure therefore left the
    user's internal navigation in online mode. Discovery already prefers the
    preserved ``data-sitevault-online`` attributes, so pre-commit mutation is
    unnecessary and violates the atomic-rebuild contract.
    """
    log(
        "Clean rebuild preflight is read-only: preserved online attributes will "
        "supply external seeds; primary HTML will change only after commit."
    )



def _remove_stale_external_debris(root: Path, log: LogFn) -> None:
    """Free space before a clean rebuild while retaining the current archive as rollback."""
    removed = 0
    try:
        children = list(root.iterdir())
    except OSError as exc:
        raise RuntimeError(f"Could not inspect the mirror root before cleanup: {exc}") from exc
    for child in children:
        name = child.name.lower()
        is_stale_dir = child.is_dir() and (
            name.startswith("offline_external_pre_") or name.startswith(".sitevault-external-")
        )
        is_stale_manifest = child.is_file() and name.startswith("sitevault-external-manifest") and child.name != EXTERNAL_MANIFEST
        if not (is_stale_dir or is_stale_manifest):
            continue
        try:
            if child.is_dir():
                shutil.rmtree(child)
            else:
                child.unlink(missing_ok=True)
            removed += 1
        except OSError as exc:
            raise RuntimeError(f"Could not remove stale generated external data {child}: {exc}") from exc
    if removed:
        log(f"Pre-clean removed {removed} stale external backup/staging/manifest item(s); the current offline_external archive remains available until commit.")


def _generated_external_paths(root: Path, exclude: Path | None = None) -> list[Path]:
    results: list[Path] = []
    try:
        children = list(root.iterdir())
    except OSError:
        return results
    exclude_resolved = exclude.resolve() if exclude else None
    for child in children:
        try:
            if exclude_resolved and child.resolve() == exclude_resolved:
                continue
        except OSError:
            pass
        name = child.name.lower()
        if (
            name == EXTERNAL_ARCHIVE_DIR.lower()
            or name.startswith("offline_external_pre_")
            or name.startswith(".sitevault-external-")
        ):
            results.append(child)
    for child in children:
        if child.is_file() and child.name.lower().startswith("sitevault-external-manifest"):
            results.append(child)
    return list(dict.fromkeys(results))


def _remove_generated_external_paths(root: Path, exclude: Path | None, log: LogFn) -> None:
    targets = _generated_external_paths(root, exclude)
    removed = 0
    for target in targets:
        try:
            if target.is_dir():
                shutil.rmtree(target)
            else:
                target.unlink(missing_ok=True)
            removed += 1
        except OSError as exc:
            raise RuntimeError(f"Could not remove old generated external data {target}: {exc}") from exc
    log(f"Removed {removed} old generated external archive/backup/staging/manifest item(s); the primary mirror and offline_media were preserved.")


def _prune_external_staging(capture_root: Path, successful_job_dirs: set[Path]) -> None:
    cache = capture_root / ".sitevault-http-cache"
    shutil.rmtree(cache, ignore_errors=True)
    shutil.rmtree(capture_root / ".sitevault-public-archive-cache", ignore_errors=True)
    for path in list(capture_root.rglob(".sitevault-result-storage")):
        shutil.rmtree(path, ignore_errors=True)
    disposable = list(capture_root.rglob(".sitevault-url.txt")) + list(capture_root.rglob(".sitevault-report.json"))
    if os.environ.get("SITEVAULT_KEEP_EXTERNAL_LOGS", "").strip() not in {"1", "true", "yes"}:
        disposable += list(capture_root.rglob(".sitevault-job.log"))
    for path in disposable:
        try:
            path.unlink(missing_ok=True)
        except OSError:
            pass
    for host_dir in [p for p in capture_root.iterdir() if p.is_dir() and p.name not in {"browsertrix", "_sitevault_cards"}]:
        for job_dir in [p for p in host_dir.iterdir() if p.is_dir()]:
            if job_dir not in successful_job_dirs:
                shutil.rmtree(job_dir, ignore_errors=True)


def _deduplicate_external_assets(root: Path, log: LogFn) -> None:
    candidates: dict[int, list[Path]] = {}
    for path in root.rglob("*"):
        try:
            if not path.is_file() or path.suffix.lower() in HTML_EXTENSIONS or path.name.startswith(".sitevault"):
                continue
            size = path.stat().st_size
        except OSError:
            continue
        if size >= 4096:
            candidates.setdefault(size, []).append(path)
    seen: dict[tuple[int, str], Path] = {}
    linked = 0
    saved = 0
    for size, paths in candidates.items():
        if len(paths) < 2:
            continue
        for path in paths:
            try:
                digest = hashlib.sha256(path.read_bytes()).hexdigest()
            except OSError:
                continue
            key = (size, digest)
            original = seen.get(key)
            if original is None:
                seen[key] = path
                continue
            try:
                temp = path.with_name(path.name + ".sitevault-dedupe")
                path.rename(temp)
                os.link(original, path)
                temp.unlink()
                linked += 1
                saved += size
            except OSError:
                try:
                    if temp.exists() and not path.exists():
                        temp.rename(path)
                except OSError:
                    pass
    if linked:
        log(f"Deduplicated {linked} repeated external asset file(s), saving about {saved / (1024 * 1024):.1f} MiB.")


def _atomic_commit_external_archive(
    root: Path,
    staging: Path,
    manifest: dict[str, object],
    clean: bool,
    log: LogFn,
) -> None:
    """Swap a validated archive and manifest with rollback on every failure."""
    final_dir = root / EXTERNAL_ARCHIVE_DIR
    manifest_path = root / EXTERNAL_MANIFEST
    token = f"{os.getpid()}-{int(time.time())}"
    rollback_dir = root / f".sitevault-external-rollback-{token}"
    rollback_manifest = root / f".sitevault-external-manifest-rollback-{token}.json"
    pending_manifest = root / f".sitevault-external-manifest-pending-{token}.json"
    pending_manifest.write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    old_archive_moved = False
    old_manifest_moved = False
    new_archive_installed = False
    try:
        if final_dir.exists():
            final_dir.rename(rollback_dir)
            old_archive_moved = True
        if manifest_path.exists():
            manifest_path.rename(rollback_manifest)
            old_manifest_moved = True
        staging.rename(final_dir)
        new_archive_installed = True
        os.replace(pending_manifest, manifest_path)
    except Exception as exc:
        try:
            if new_archive_installed and final_dir.exists():
                shutil.rmtree(final_dir, ignore_errors=True)
            if old_archive_moved and rollback_dir.exists():
                rollback_dir.rename(final_dir)
            if old_manifest_moved and rollback_manifest.exists():
                rollback_manifest.rename(manifest_path)
            pending_manifest.unlink(missing_ok=True)
        except OSError as rollback_exc:
            raise RuntimeError(
                f"External commit failed ({exc}) and rollback also failed ({rollback_exc}). "
                f"Rollback data remains at {rollback_dir}."
            ) from exc
        raise RuntimeError(f"External commit failed and the previous archive was restored: {exc}") from exc

    if clean:
        shutil.rmtree(rollback_dir, ignore_errors=True)
        rollback_manifest.unlink(missing_ok=True)
        removed = 0
        for child in list(root.iterdir()):
            name = child.name.lower()
            if child == final_dir or child == manifest_path:
                continue
            stale = (
                child.is_dir() and (
                    name.startswith("offline_external_pre_")
                    or name.startswith(".sitevault-external-")
                )
            ) or (
                child.is_file()
                and name.startswith("sitevault-external-manifest")
                and child != manifest_path
            )
            if not stale:
                continue
            if child.is_dir():
                shutil.rmtree(child, ignore_errors=True)
            else:
                child.unlink(missing_ok=True)
            removed += 1
        log(
            f"Atomic clean commit installed the validated external archive and removed "
            f"{removed} stale generated external item(s)."
        )
    else:
        if rollback_dir.exists():
            backup = root / f"offline_external_pre_v52_{dt.datetime.now().strftime('%Y%m%d-%H%M%S')}"
            rollback_dir.rename(backup)
            log(f"Preserved the previous external archive at: {backup}")
        rollback_manifest.unlink(missing_ok=True)


def recover_online_only_external_pages(
    config: CreateConfig, log: LogFn, progress: ProgressFn,
    controller: ProcessController | None,
) -> dict[str, object]:
    """Retry only unresolved manifest pages, preserving every verified local page and video."""
    root = resolve_siteone_export_root(config.output)
    manifest_path = root / EXTERNAL_MANIFEST
    manifest = _old_external_manifest(root)
    pages = manifest.get("pages", {}) if isinstance(manifest, dict) else {}
    if not isinstance(pages, dict) or not manifest_path.is_file():
        raise RuntimeError("No existing external manifest was found; use Clean rebuild external archive first.")
    recovery_mode = str(getattr(config, "external_recovery", "live-history") or "live-history")
    if recovery_mode == "off":
        log("Difficult-page recovery is Off; unresolved external pages were not retried.")
        return manifest
    if not find_browsertrix_runtime() or not _replay_assets_available():
        raise RuntimeError(
            "Retry-only recovery requires Browsertrix and ReplayWeb.page. Run sitevault-install-browsertrix first."
        )
    candidates: list[str] = []
    historical_upgrades: set[str] = set()
    visual_upgrades: set[str] = set()
    seen: set[str] = set()
    for url, info in pages.items():
        if not isinstance(url, str) or not isinstance(info, dict):
            continue
        quality = info.get("quality") if isinstance(info.get("quality"), dict) else {}
        old_nested_history = (
            info.get("status") == "ok"
            and info.get("archiver") == "Browsertrix historical WACZ"
            and quality.get("capture_format") != "self-contained HTML"
        )
        old_live_replay = (
            info.get("status") == "ok"
            and info.get("archiver") == "Browsertrix WACZ"
            and quality.get("capture_format") != "rendered full-page image"
        )
        if info.get("status") == "ok" and not (old_nested_history or old_live_replay):
            continue
        if recovery_mode == "history-upgrade" and not old_nested_history:
            continue
        if recovery_mode == "viewer-upgrade" and not (old_nested_history or old_live_replay):
            continue
        if not re.match(r"(?i)^https?://", url) or _external_skip_reason(url):
            continue
        identity = external_url_identity(url)
        if identity not in seen:
            seen.add(identity)
            candidates.append(url)
            if old_nested_history:
                historical_upgrades.add(url)
            if old_live_replay:
                visual_upgrades.add(url)
    if not candidates:
        log("No eligible online-only external pages remain to recover.")
        return manifest
    log(
        f"Retry-only difficult-page recovery: {len(candidates)} unresolved page(s). "
        "Verified external pages, the primary mirror, and all local videos will be reused unchanged."
    )
    if historical_upgrades:
        log(
            f"Historical replay upgrade: {len(historical_upgrades)} older nested-replay page(s) "
            "will be replaced with visible self-contained snapshots."
        )
    if visual_upgrades:
        log(
            f"Live replay upgrade: {len(visual_upgrades)} older WACZ viewer page(s) "
            "will be replaced with guaranteed-visible rendered snapshots."
        )
    staging = root / f".sitevault-external-recovery-{os.getpid()}-{int(time.time())}"
    staging.mkdir(parents=True, exist_ok=False)
    recovered: dict[str, Path] = {}
    qualities: dict[str, dict[str, object]] = {}
    historical_urls: set[str] = set()
    try:
        live_candidates = [
            url for url in candidates
            if url not in historical_upgrades
            and recovery_mode != "history-upgrade"
            and (recovery_mode != "viewer-upgrade" or url in visual_upgrades)
        ]
        live_mapping: dict[str, Path] = {}
        live_quality: dict[str, dict[str, object]] = {}
        if live_candidates:
            live_mapping, live_quality = _run_browsertrix_batches(
                live_candidates, staging, min(4, max(1, int(getattr(config, "external_workers", 3) or 3))),
                log, controller, namespace="live",
            )
        recovered.update(live_mapping)
        qualities.update(live_quality)
        remaining = [url for url in candidates if url not in recovered]
        if remaining and recovery_mode in {"live-history", "history-upgrade", "viewer-upgrade"}:
            history_mapping, history_quality = _historical_browsertrix_recovery(
                remaining, staging, min(2, max(1, int(getattr(config, "external_workers", 3) or 3))),
                log, controller,
            )
            recovered.update(history_mapping)
            qualities.update(history_quality)
            historical_urls.update(history_mapping)
        if controller and controller.cancel_event.is_set():
            return manifest
        if not recovered:
            log("Difficult-page recovery finished, but no additional page passed validation.")
            return manifest

        source_dir = staging / "browsertrix"
        if not source_dir.is_dir():
            raise RuntimeError("Browsertrix recovery output disappeared before commit.")
        token = dt.datetime.now().strftime("%Y%m%d-%H%M%S")
        final_dir = root / EXTERNAL_ARCHIVE_DIR / f"browsertrix-recovery-{token}"
        final_dir.parent.mkdir(parents=True, exist_ok=True)
        if final_dir.exists():
            raise RuntimeError(f"Recovery destination already exists: {final_dir}")
        source_dir.rename(final_dir)
        for url, staged_entry in recovered.items():
            rel_inside = staged_entry.relative_to(source_dir)
            final_entry = final_dir / rel_inside
            quality = dict(qualities.get(url, {"ok": True, "reason": "validated Browsertrix replay"}))
            pages[url] = {
                "status": "ok", "requested_url": url, "resolved_url": url,
                "output": str(final_entry.parent.relative_to(root)),
                "entry": str(final_entry.relative_to(root)), "reused": False,
                "archiver": (
                    "Historical self-contained HTML" if url in historical_urls
                    else "Browsertrix visual snapshot"
                ),
                "quality": quality,
            }
        manifest["application"] = APP_NAME
        manifest["version"] = APP_VERSION
        manifest["generated_at"] = dt.datetime.now(dt.timezone.utc).isoformat()
        manifest["external_recovery"] = recovery_mode
        manifest["last_recovery"] = {
            "attempted": len(candidates), "recovered": len(recovered),
            "historical": len(historical_urls), "preserved_existing": True,
        }
        manifest["successful"] = sum(
            1 for info in pages.values() if isinstance(info, dict) and info.get("status") == "ok"
        )
        manifest["failed"] = sum(
            1 for info in pages.values() if isinstance(info, dict) and info.get("status") != "ok"
        )
        pending = root / f".{EXTERNAL_MANIFEST}.recovery-pending"
        pending.write_text(json.dumps(manifest, indent=2), encoding="utf-8")
        os.replace(pending, manifest_path)
        log(
            f"Retry-only recovery committed {len(recovered)} additional local page(s), "
            f"including {len(historical_urls)} historical snapshot(s)."
        )
        emit_progress(progress, 0.40, "Recovered difficult pages", f"Added {len(recovered)} local one-page archives")
        return manifest
    finally:
        shutil.rmtree(staging, ignore_errors=True)


def archive_external_pages(config: CreateConfig, log: LogFn, progress: ProgressFn,
                           controller: ProcessController | None) -> dict[str, object]:
    """Build a bounded isolated external archive and commit it atomically."""
    root = resolve_siteone_export_root(config.output)
    clean = bool(getattr(config, "clean_external_rebuild", False))
    if clean:
        _restore_primary_external_urls(root, config.url, log)
    limit = max(0, int(getattr(config, "external_limit", 0) or 0))
    parallel = max(1, min(4, int(getattr(config, "external_workers", 3) or 3)))
    modern = find_modern_siteone_binary(quiet=True)
    if not modern:
        raise RuntimeError("The current SiteOne Crawler is required. Re-run install.sh or sitevault-install-siteone-current.")
    help_text = probe_siteone_help([modern], log)
    required = ["--url-list", "--single-page", "--offline-export-dir", "--max-visited-urls"]
    missing = [option for option in required if not siteone_option_supported(help_text, option)]
    if missing:
        raise RuntimeError("The installed SiteOne build is missing required bounded-capture options: " + ", ".join(missing))

    discovered = discover_external_page_links(root, config.url, limit, log)
    if not discovered:
        log("No direct external pages were found to archive.")
        return {"strategy": SITEONE_ISOLATED_STRATEGY, "pages": {}, "changed_html": []}

    pages: dict[str, dict[str, object]] = {}
    card_urls: list[str] = []
    capture_urls: list[str] = []
    seen: set[str] = set()
    for url in discovered:
        skip = _external_skip_reason(url)
        if skip:
            pages[url] = {"status": "online-only", "requested_url": url, "resolved_url": url,
                          "quality": {"ok": False, "reason": skip}}
            continue
        product = external_product_url_for_embed(url)
        if product:
            card_urls.append(url)
            identity = external_url_identity(product)
            if identity not in seen:
                seen.add(identity)
                capture_urls.append(product)
            continue
        identity = external_url_identity(url)
        if identity not in seen:
            seen.add(identity)
            capture_urls.append(url)

    homepage_seeds = []
    for homepage in _homepage_seed_candidates(capture_urls):
        identity = external_url_identity(homepage)
        if identity not in seen:
            seen.add(identity)
            homepage_seeds.append(homepage)
    capture_urls.extend(homepage_seeds)
    if homepage_seeds:
        log(f"Added {len(homepage_seeds)} meaningful store/host homepage seed(s) (capped at {EXTERNAL_HOMEPAGE_LIMIT}).")

    # Resolve redirects before SiteOne sees the queue. Retired domains often
    # return a tiny HTTP-200 meta-refresh wrapper; retrying that wrapper in
    # Chromium merely produces the same 100-byte file. Capture each distinct
    # final destination once and retain every requested URL as an alias.
    requested_capture_urls = list(capture_urls)
    resolved_by_requested: dict[str, str] = {}
    skipped_after_redirect: set[str] = set()
    redirect_workers = min(8, max(1, parallel * 2), len(requested_capture_urls))
    if requested_capture_urls:
        log(f"Resolving redirects for {len(requested_capture_urls)} external destination(s) before capture.")
        with concurrent.futures.ThreadPoolExecutor(max_workers=redirect_workers) as pool:
            future_map = {
                pool.submit(resolve_external_redirect, requested, log): requested
                for requested in requested_capture_urls
            }
            for future in concurrent.futures.as_completed(future_map):
                requested = future_map[future]
                try:
                    resolved = future.result()
                except Exception as exc:
                    log(f"Redirect preflight warning for {requested}: {exc}; using the original URL.")
                    resolved = requested
                cleaned = _clean_external_seed_url(resolved, requested) or requested
                skip_reason = _external_skip_reason(cleaned)
                if skip_reason:
                    skipped_after_redirect.add(requested)
                    pages[requested] = {
                        "status": "online-only", "requested_url": requested,
                        "resolved_url": cleaned,
                        "quality": {
                            "ok": False,
                            "reason": f"redirected to a destination excluded by policy: {skip_reason}",
                        },
                    }
                    log(f"External redirect kept online-only: {requested} -> {cleaned} — {skip_reason}")
                resolved_by_requested[requested] = cleaned

    aliases_by_resolved: dict[str, list[str]] = {}
    resolved_capture_urls: list[str] = []
    representative_by_identity: dict[str, str] = {}
    for requested in requested_capture_urls:
        if requested in skipped_after_redirect:
            continue
        resolved = resolved_by_requested.get(requested, requested)
        identity = external_url_identity(resolved)
        representative = representative_by_identity.get(identity)
        if representative is None:
            representative = resolved
            representative_by_identity[identity] = representative
            resolved_capture_urls.append(representative)
        aliases_by_resolved.setdefault(representative, []).append(requested)
    capture_urls = resolved_capture_urls
    redirected_count = sum(
        external_url_identity(requested) != external_url_identity(resolved_by_requested.get(requested, requested))
        for requested in requested_capture_urls if requested not in skipped_after_redirect
    )
    if redirected_count:
        log(
            f"Redirect preflight resolved {redirected_count} original URL(s); "
            f"{len(capture_urls)} distinct final page(s) remain to capture."
        )

    staging = root / f"{SITEONE_ISOLATED_STAGING_PREFIX}{os.getpid()}-{int(time.time())}"
    if staging.exists():
        shutil.rmtree(staging, ignore_errors=True)
    staging.mkdir(parents=True)
    cache_dir = staging / ".sitevault-http-cache"
    cache_dir.mkdir()
    browser = find_chromium_binary()
    log(
        f"Isolated external plan: {len(capture_urls)} meaningful page/document URL(s), "
        f"{len(card_urls)} embedded card(s), {parallel} parallel page job(s)."
    )
    log(
        f"Safety limits per page: {EXTERNAL_FAST_TIMEOUT}s fast / {EXTERNAL_BROWSER_TIMEOUT}s Chromium, "
        f"{EXTERNAL_MAX_FILES} files, {EXTERNAL_MAX_BYTES // (1024 * 1024)} MiB, "
        f"{EXTERNAL_MAX_VISITED} visited URLs. Fast captures disable JavaScript and tracking resources."
    )

    job_dirs: dict[str, Path] = {}
    successful_job_dirs: set[Path] = set()
    failed_for_browser: list[str] = []
    fast_redirects: dict[str, str] = {}
    lock = threading.Lock()
    total = len(capture_urls)

    def fast_job(item: tuple[int, str]) -> tuple[int, str, Path | None, dict[str, object], Path, str | None]:
        ordinal, url = item
        entry, quality, job_dir, guard = _capture_isolated_page(
            modern, help_text, url, staging, cache_dir, False, browser,
            log, controller, ordinal, total,
        )
        return ordinal, url, entry, quality, job_dir, guard

    try:
        completed = 0
        with concurrent.futures.ThreadPoolExecutor(max_workers=parallel) as pool:
            futures = {pool.submit(fast_job, item): item[1] for item in enumerate(capture_urls, start=1)}
            for future in concurrent.futures.as_completed(futures):
                url = futures[future]
                if controller and controller.cancel_event.is_set():
                    break
                try:
                    _ordinal, _url, entry, quality, job_dir, guard = future.result()
                except Exception as exc:
                    entry, quality, job_dir, guard = None, {"ok": False, "reason": f"capture exception: {exc}"}, _external_job_dir(staging, url), None
                job_dirs[url] = job_dir
                if quality.get("ok") and entry:
                    successful_job_dirs.add(job_dir)
                    pages[url] = {
                        "status": "ok", "requested_url": url, "resolved_url": _entry_resolved_url(entry, url),
                        "output": str(job_dir.relative_to(root)), "entry": str(entry.relative_to(root)),
                        "reused": False, "archiver": "SiteOne isolated fast HTTP", "quality": quality,
                    }
                    log(f"Captured external page (fast): {url}")
                else:
                    redirect_target = _tiny_redirect_url(entry, url) if entry else None
                    if redirect_target and external_url_identity(redirect_target) != external_url_identity(url):
                        fast_redirects[url] = redirect_target
                        pages[url] = {
                            "status": "pending-redirect", "requested_url": url,
                            "resolved_url": redirect_target, "quality": quality,
                        }
                        log(f"Fast capture found a redirect wrapper: {url} -> {redirect_target}")
                    else:
                        failed_for_browser.append(url)
                        pages[url] = {"status": "pending-browser", "requested_url": url, "resolved_url": url, "quality": quality}
                        log(f"Fast capture needs fallback: {url} — {quality.get('reason')}")
                completed += 1
                emit_progress(progress, 0.27 + 0.15 * completed / max(1, total), "Archiving external pages", f"Fast page jobs: {completed} of {total}")
        if controller and controller.cancel_event.is_set():
            shutil.rmtree(staging, ignore_errors=True)
            return {"strategy": SITEONE_ISOLATED_STRATEGY, "pages": pages, "cancelled": True}

        # SiteOne can see a redirect destination that urllib's lightweight
        # preflight cannot (for example a CDN returns 403 to urllib but a
        # 135-byte meta refresh to SiteOne). Capture that destination as a new
        # fast job instead of wasting Chromium on the wrapper.
        if fast_redirects:
            redirect_targets: list[str] = []
            seen_targets: set[str] = set()
            for original, target in fast_redirects.items():
                identity = external_url_identity(target)
                representative = next(
                    (item for item in redirect_targets if external_url_identity(item) == identity),
                    None,
                )
                if representative is None:
                    representative = target
                    redirect_targets.append(representative)
                    seen_targets.add(identity)
                inherited = aliases_by_resolved.pop(original, [original])
                aliases_by_resolved.setdefault(representative, []).extend(inherited)
            capture_urls = list(dict.fromkeys(
                fast_redirects.get(url, url) for url in capture_urls
            ))
            log(
                f"Redirect follow-up: capturing {len(redirect_targets)} distinct destination page(s) "
                "found inside SiteOne wrappers."
            )

            def redirect_job(item: tuple[int, str]) -> tuple[str, Path | None, dict[str, object], Path, str | None]:
                ordinal, target = item
                entry, quality, job_dir, guard = _capture_isolated_page(
                    modern, help_text, target, staging, cache_dir, False, browser,
                    log, controller, ordinal, len(redirect_targets),
                )
                return target, entry, quality, job_dir, guard

            with concurrent.futures.ThreadPoolExecutor(max_workers=min(parallel, len(redirect_targets))) as pool:
                futures = [pool.submit(redirect_job, item) for item in enumerate(redirect_targets, start=1)]
                for future in concurrent.futures.as_completed(futures):
                    target, entry, quality, job_dir, guard = future.result()
                    job_dirs[target] = job_dir
                    if quality.get("ok") and entry:
                        successful_job_dirs.add(job_dir)
                        pages[target] = {
                            "status": "ok", "requested_url": target,
                            "resolved_url": _entry_resolved_url(entry, target),
                            "output": str(job_dir.relative_to(root)),
                            "entry": str(entry.relative_to(root)), "reused": False,
                            "archiver": "SiteOne isolated redirected fast HTTP", "quality": quality,
                        }
                        log(f"Captured redirected external page (fast): {target}")
                    else:
                        failed_for_browser.append(target)
                        pages[target] = {
                            "status": "pending-browser", "requested_url": target,
                            "resolved_url": target, "quality": quality,
                        }
                        log(f"Redirect destination needs Chromium fallback: {target} — {quality.get('reason')}")

        if failed_for_browser and browser:
            log(f"Guarded Chromium fallback: {len(failed_for_browser)} page(s) failed strict fast validation.")
            browser_total = len(failed_for_browser)
            completed = 0

            def browser_job(item: tuple[int, str]) -> tuple[int, str, Path | None, dict[str, object], Path, str | None]:
                ordinal, url = item
                entry, quality, job_dir, guard = _capture_isolated_page(
                    modern, help_text, url, staging, cache_dir, True, browser,
                    log, controller, ordinal, browser_total,
                )
                return ordinal, url, entry, quality, job_dir, guard

            with concurrent.futures.ThreadPoolExecutor(max_workers=min(2, parallel)) as pool:
                futures = {pool.submit(browser_job, item): item[1] for item in enumerate(failed_for_browser, start=1)}
                for future in concurrent.futures.as_completed(futures):
                    url = futures[future]
                    try:
                        _ordinal, _url, entry, quality, job_dir, guard = future.result()
                    except Exception as exc:
                        entry, quality, job_dir, guard = None, {"ok": False, "reason": f"browser exception: {exc}"}, _external_job_dir(staging, url), None
                    job_dirs[url] = job_dir
                    if quality.get("ok") and entry:
                        successful_job_dirs.add(job_dir)
                        pages[url] = {
                            "status": "ok", "requested_url": url, "resolved_url": _entry_resolved_url(entry, url),
                            "output": str(job_dir.relative_to(root)), "entry": str(entry.relative_to(root)),
                            "reused": False, "archiver": "SiteOne isolated Chromium", "quality": quality,
                        }
                        log(f"Captured external page (Chromium): {url}")
                    else:
                        pages[url] = {"status": "online-only", "requested_url": url, "resolved_url": url, "quality": quality}
                        log(f"Chromium validation failed: {url} — {quality.get('reason')}")
                    completed += 1
                    emit_progress(progress, 0.42 + 0.08 * completed / max(1, browser_total), "Rendering difficult external pages", f"Chromium page jobs: {completed} of {browser_total}")
        else:
            for url in failed_for_browser:
                pages[url]["status"] = "online-only"

        remaining = [url for url in capture_urls if not isinstance(pages.get(url), dict) or pages[url].get("status") != "ok"]
        recovery_mode = str(getattr(config, "external_recovery", "live-history") or "live-history")
        browsertrix_mapping: dict[str, Path] = {}
        browsertrix_quality: dict[str, dict[str, object]] = {}
        if remaining and recovery_mode != "off" and find_browsertrix_runtime() and _replay_assets_available():
            browsertrix_mapping, browsertrix_quality = _run_browsertrix_batches(
                remaining, staging, min(4, parallel), log, controller, namespace="live"
            )
            for url, entry in browsertrix_mapping.items():
                pages[url] = {
                    "status": "ok", "requested_url": url, "resolved_url": url,
                    "output": str(entry.parent.relative_to(root)), "entry": str(entry.relative_to(root)),
                    "reused": False, "archiver": "Browsertrix visual snapshot",
                    "quality": browsertrix_quality.get(url, {"ok": True, "reason": "validated Browsertrix visual snapshot"}),
                }
        elif remaining and recovery_mode != "off":
            reason = "container runtime unavailable" if not find_browsertrix_runtime() else "ReplayWeb.page assets unavailable"
            log(f"Browsertrix fallback skipped for {len(remaining)} page(s): {reason}.")

        historical_mapping: dict[str, Path] = {}
        historical_quality: dict[str, dict[str, object]] = {}
        remaining_after_live = [
            url for url in remaining
            if not isinstance(pages.get(url), dict) or pages[url].get("status") != "ok"
        ]
        if (
            remaining_after_live and recovery_mode == "live-history"
            and find_singlefile_binary() and find_chromium_binary()
        ):
            historical_mapping, historical_quality = _historical_browsertrix_recovery(
                remaining_after_live, staging, min(2, parallel), log, controller
            )
            for url, entry in historical_mapping.items():
                quality = historical_quality.get(url, {"ok": True, "reason": "validated historical WACZ replay"})
                pages[url] = {
                    "status": "ok", "requested_url": url, "resolved_url": url,
                    "output": str(entry.parent.relative_to(root)), "entry": str(entry.relative_to(root)),
                    "reused": False, "archiver": "Historical self-contained HTML",
                    "quality": quality,
                }

        # Expand the verified final destinations back to every preserved
        # original URL. This makes old domains (for example Ape Canyon) open
        # the local captured successor while retaining the old URL in the
        # online/original choice.
        for resolved, requested_urls in aliases_by_resolved.items():
            resolved_info = pages.get(resolved)
            if not isinstance(resolved_info, dict):
                resolved_info = {
                    "status": "online-only", "requested_url": resolved,
                    "resolved_url": resolved,
                    "quality": {"ok": False, "reason": "redirect destination was not captured"},
                }
                pages[resolved] = resolved_info
            for requested in requested_urls:
                if requested == resolved:
                    continue
                alias_info = dict(resolved_info)
                alias_info["requested_url"] = requested
                alias_info["resolved_url"] = resolved
                alias_info["redirect_alias"] = True
                pages[requested] = alias_info

        local_map: dict[str, Path] = {}
        for url, info in pages.items():
            if not isinstance(info, dict) or info.get("status") != "ok":
                continue
            value = info.get("entry")
            entry = root / str(value) if isinstance(value, str) else None
            if entry and entry.is_file():
                for alias in external_url_aliases(url, config.url):
                    local_map[alias] = entry
                resolved = info.get("resolved_url")
                if isinstance(resolved, str):
                    for alias in external_url_aliases(resolved, config.url):
                        local_map[alias] = entry

        cards = 0
        card_dir = staging / "_sitevault_cards"
        for embed_url in card_urls:
            product_url = external_product_url_for_embed(embed_url)
            product_entry = external_mapping_lookup(local_map, product_url or "", config.url)
            if not product_entry:
                pages[embed_url] = {"status": "online-only", "requested_url": embed_url, "resolved_url": embed_url,
                                    "quality": {"ok": False, "reason": "product page was not archived; card stays online"}}
                continue
            card_entry = card_dir / singlefile_filename(embed_url)
            quality = generate_static_embed_card(embed_url, product_url or embed_url, product_entry, card_entry)
            if quality:
                pages[embed_url] = {
                    "status": "ok", "requested_url": embed_url, "resolved_url": embed_url,
                    "output": str(card_entry.parent.relative_to(root)), "entry": str(card_entry.relative_to(root)),
                    "reused": False, "archiver": "SiteVault native product card", "quality": quality,
                }
                cards += 1
            else:
                pages[embed_url] = {"status": "online-only", "requested_url": embed_url, "resolved_url": embed_url,
                                    "quality": {"ok": False, "reason": "local product image metadata was unavailable"}}
        if cards:
            log(f"Generated {cards} native local product card(s).")

        if bool(getattr(config, "terminal_external_pages", True)):
            for host_dir in [p for p in staging.iterdir() if p.is_dir() and not p.name.startswith(".") and p.name not in {"browsertrix", "_sitevault_cards"}]:
                make_external_snapshot_terminal(host_dir, f"https://{host_dir.name}/", log)

        capture_success = sum(1 for url in capture_urls if isinstance(pages.get(url), dict) and pages[url].get("status") == "ok")
        capture_ratio = capture_success / max(1, len(capture_urls))
        product_requested = any("/product" in (urlsplit(url).path or "").lower() for url in capture_urls)
        product_success = any(
            isinstance(pages.get(url), dict) and pages[url].get("status") == "ok" and "/product" in (urlsplit(url).path or "").lower()
            for url in capture_urls
        )
        if capture_success == 0 or (len(capture_urls) >= 10 and capture_ratio < 0.40) or (product_requested and not product_success):
            raise RuntimeError(
                f"External staging did not meet the commit gate: {capture_success} of {len(capture_urls)} "
                f"meaningful pages passed ({capture_ratio:.0%}). The previous external archive was left untouched."
            )

        _prune_external_staging(staging, successful_job_dirs)
        _deduplicate_external_assets(staging, log)

        old_prefix = staging.name + "/"
        for info in pages.values():
            if not isinstance(info, dict):
                continue
            for key in ("entry", "output"):
                value = info.get(key)
                if isinstance(value, str) and value.startswith(old_prefix):
                    info[key] = EXTERNAL_ARCHIVE_DIR + "/" + value[len(old_prefix):]

        success_count = sum(1 for info in pages.values() if isinstance(info, dict) and info.get("status") == "ok")
        failed_count = sum(1 for info in pages.values() if isinstance(info, dict) and info.get("status") != "ok")
        manifest = {
            "application": APP_NAME, "version": APP_VERSION,
            "generated_at": dt.datetime.now(dt.timezone.utc).isoformat(),
            "strategy": SITEONE_ISOLATED_STRATEGY, "external_limit": limit,
            "parallel_page_jobs": parallel, "terminal_external_pages": bool(getattr(config, "terminal_external_pages", True)),
            "clean_rebuild": clean, "pages": pages, "successful": success_count, "failed": failed_count,
            "native_cards": cards,
            "browsertrix_pages": len(browsertrix_mapping),
            "historical_pages": len(historical_mapping),
            "external_recovery": recovery_mode,
            "changed_html": [],
            "safety": {
                "fast_timeout_seconds": EXTERNAL_FAST_TIMEOUT, "browser_timeout_seconds": EXTERNAL_BROWSER_TIMEOUT,
                "max_files_per_page": EXTERNAL_MAX_FILES, "max_bytes_per_page": EXTERNAL_MAX_BYTES,
                "max_visited_urls_per_page": EXTERNAL_MAX_VISITED,
            },
        }
        _atomic_commit_external_archive(root, staging, manifest, clean, log)
        log(f"Isolated external archive committed: {success_count} local destination(s); {failed_count} online-only or rejected.")
        return manifest
    except Exception:
        if staging.exists():
            shutil.rmtree(staging, ignore_errors=True)
        raise


if __name__ == "__main__":
    raise SystemExit(main())
