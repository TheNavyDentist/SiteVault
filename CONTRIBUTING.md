# Contributing

Contributions are welcome when they improve faithful, authorized offline
preservation without bypassing access controls.

1. Create a focused branch.
2. Add a regression test for every bug fix.
3. Run `make check`.
4. Describe the observed offline failure and the invariant enforced by the fix.

Do not submit features intended to bypass DRM, authentication, paywalls,
CAPTCHAs, rate limits, or a site's explicit access controls. Avoid committing
mirrors, downloaded media, browser profiles, cookies, tokens, or activity logs
containing private URLs.
