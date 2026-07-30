# From “save this website” to a guarded archival pipeline

SiteVault began with a deceptively simple request: take a website that already
mirrored well with SiteOne or HTTrack, locate its embedded YouTube videos, save
authorized local copies, and make those videos play from the offline pages. The
first useful design was a two-pass system. A crawler handled the website; a
postprocessor handled media discovery, verified downloads, local players, and
HTML rewriting.

That solved the first problem, but real websites quickly demonstrated why
offline preservation is not equivalent to “download every URL.” WordPress
oEmbed cards were hidden behind lazy-loading wrappers. SiteOne sometimes saved
an iframe URL under an image-looking filename. Relative paths behaved
differently under `file://` and localhost. A page could contain a tiny redirect
shell while the substantive destination lived on another host. An optional
subtitle request could receive a rate-limit response and prevent a perfectly
valid video from being saved. Each failure looked small in isolation; together
they required a clearer model of what “complete” actually means.

The project owner tested the program against a large, varied mirror and kept
bringing back concrete evidence: screenshots, manifests, raw HTML, and activity
logs. Those observations drove the most important architectural change. Instead
of equating file existence with success, SiteVault now validates outcomes from
the browser's perspective. Does the page contain meaningful visible text? Do
its primary visible images resolve locally? Are its stylesheets present? Is it a
real page rather than a CAPTCHA, error document, script artifact, or redirect
stub? Does every internal link still stay inside the mirror? A capture is useful
only when those contracts hold.

External-page archiving went through the largest redesign. Early attempts used
one heavy self-contained capture per URL. That duplicated shared store assets,
consumed large amounts of memory, and serialized far more application code than
an offline reference page needed. A later grouped-host approach was faster but
allowed one malformed site to poison a whole job by generating thousands of
fake asset URLs. The current design uses isolated, bounded page jobs. Each page
has hard limits for time, files, bytes, queue size, and URL count. A broken page
fails independently. Ordinary pages use a fast SiteOne pass; only rejected
pages receive Chromium or Browsertrix. The archive is committed atomically only
after validation.

Redirect handling became a first-class concern. Retired domains can return tiny
HTTP or meta-refresh wrappers that lead to a substantial successor page on a
different host. SiteVault resolves these redirects before capture, stores the
final destination, and retains the retired address as an alias. This preserves
what the link means today without pretending the redirect shell itself is an
archived page.

Media handling also became deliberately conservative. Existing videos are
checked before reuse. New downloads remain in staging until FFprobe and decode
checks pass. Subtitles are downloaded separately and treated as best-effort so
a caption rate limit cannot destroy an otherwise successful video result. The
manifest records what succeeded and what did not.

Product cards exposed a subtler lesson. A “large image” is not necessarily the
product image; it may be a banner or unrelated promotional art. Card generation
now prioritizes local Open Graph and structured product metadata, gallery
semantics, and title similarity while penalizing logos, avatars, icons, and
recommendations. The exact selected local image bytes are embedded in the card.
That last step matters because Chrome applies stricter origin rules when a
sandboxed iframe is opened from `file://`; a cross-folder local image can fail
even though the file exists. A self-contained card behaves consistently in both
preview modes and never substitutes generated imagery.

The engineering process was iterative and sometimes uncomfortable. Several
early releases fixed the visible symptom but missed the broader invariant. The
productive response was not to hide that history, but to convert every real
failure into a regression test: a binary image named `index.html`, a query hash
and case mismatch, a `.jpg` URL backed by PNG bytes, an image-rich shell with
missing local assets, a cross-domain redirect wrapper, a resource artifact
mistaken for a page, or an internal link rewritten online. The current test
suite is a record of those lessons.

SiteVault is the result of close human–AI collaboration. TheNavyDentist defined
the actual user experience, supplied demanding real-world examples, and refused
to accept misleading “complete” messages. OpenAI Codex substantially authored
and refactored the current implementation, safety model, tests, release tooling,
and documentation. Earlier ChatGPT sessions produced exploratory versions that
helped expose the problem space. The project gives that assistance explicit
credit because provenance matters in software as much as it does in archives.

The result is not a promise that every live web application can become a static
folder. Accounts, server-side search, checkout, comments, private APIs, DRM,
paywalls, and anti-bot systems remain real boundaries. SiteVault's promise is
narrower and more honest: capture what can be captured responsibly, verify it
from the offline user's perspective, isolate failures, preserve original links,
and never call a broken local shell complete.
