# SiteVault 5.3.3

This release makes generated offline product cards independent of browser
`file://` origin rules.

- Embeds the exact locally archived product-image bytes directly into each
  native card as a data URL; no generated or substitute imagery is used.
- Product-card images now work both through SiteVault's localhost preview and
  when the primary mirror is opened directly as local files.
- Adds `allow-same-origin` to the tightly scoped archived-card iframe sandbox
  for consistent local-file rendering while retaining the other sandbox
  restrictions.
- Refreshes existing native cards from already archived product pages without
  downloading the products or rebuilding the main mirror.
- Includes every image-alias and incomplete-capture safeguard from 5.3.2.
