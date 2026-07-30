# SiteVault 5.3.2

This maintenance release repairs image assets that SiteOne downloaded under a
different local name from the one retained in the saved page.

- Repairs case differences and SiteOne query hashes in image filenames.
- Repairs image response-type changes such as a page requesting `.jpg` while
  SiteOne stores the response as a hashed `.png`.
- Searches only inside the current isolated page job, preventing an unrelated
  same-named image from another archived page from being selected.
- Recovers JPEG, PNG, and WebP bytes from legacy `index.html` media containers.
- Never terminalizes binary media merely because SiteOne named it `index.html`.
- Reapplies the safe alias repair when an existing mirror is verified, so old
  projects can be upgraded without recrawling their working pages.
- Rejects image-rich captures when most visible images are absent locally;
  these pages now proceed to the browser/replay fallback instead of being
  incorrectly marked complete.

Regression coverage includes the Samson AmSteel Blue and AmSteel X filename
patterns and a binary-media container produced by older SiteVault releases.
