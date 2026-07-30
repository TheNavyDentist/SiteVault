# Architecture

## Primary mirror

The user-selected SiteOne executable captures the primary website. SiteVault
then repairs same-site module paths, audits internal navigation, and guarantees
that internal links continue to target local pages regardless of the external
link preference.

## Video localization

SiteVault scans saved documents for individual YouTube identifiers. Existing
media is validated before reuse. Missing or invalid media is downloaded into a
staging directory, checked with FFprobe/FFmpeg, and promoted atomically. Video
and subtitle operations are separate so an optional subtitle failure cannot
invalidate a good video.

## External one-page capture

Only HTML from the primary mirror supplies external seeds. Generated archives,
backups, media, and staging directories are excluded from discovery.

Each accepted URL receives an isolated bounded job:

1. Resolve redirects and canonicalize the destination.
2. Run a fast SiteOne capture with nonessential tracking resources excluded.
3. Repair browser-resolvable local asset aliases.
4. Validate visible text, images, stylesheets, redirect state, and challenge
   markers.
5. Retry only a failed page with Chromium.
6. Optionally use page-scoped Browsertrix/WACZ replay.
7. Optionally recover a labeled historical public snapshot.

No successful page depends on another page's temporary capture directory.

## Product cards

Native cards select a locally stored product image using Open Graph metadata,
Product JSON-LD, gallery semantics, alt-text similarity, and negative signals
for logos, banners, avatars, or unrelated recommendations. The selected image's
actual bytes are embedded in the generated card, making it self-contained under
both localhost and `file://` browsing.

## Commit model

External rebuilds occur in a staging tree. SiteVault verifies a minimum useful
success ratio and product coverage before committing. The previous external
archive and manifest are retained until the new pair is installed. Cancellation
or validation failure removes staging and leaves the working project intact.

## Threat and failure boundaries

SiteVault is an archival client, not a security-control bypass. It treats login
walls, CAPTCHAs, error documents, suspicious redirects, malformed resource
explosions, and excessive output as failures. Failed pages remain online-only.
