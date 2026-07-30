# Changelog

## 5.3.3

- Embed exact archived product-image bytes in native cards for reliable
  localhost and `file://` rendering.
- Refresh existing cards without recrawling products or redownloading videos.
- Add the sandbox capability needed for consistent local card behavior.

## 5.3.2

- Repair SiteOne image aliases across query hashes, case differences, relative
  path differences, and image response-type changes.
- Avoid treating binary media named `index.html` as an HTML document.
- Reject image-rich pages whose visible images are mostly absent locally.

## 5.3.1 and earlier

See [the engineering journey](docs/ENGINEERING_JOURNEY.md) and the release notes
under `docs/` for the evolution of the isolated external capture pipeline.
