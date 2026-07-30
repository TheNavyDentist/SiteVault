#!/usr/bin/env python3
from __future__ import annotations

import importlib.util
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock


MODULE_PATH = Path(__file__).with_name("sitevault.py")
SPEC = importlib.util.spec_from_file_location("sitevault_under_test", MODULE_PATH)
assert SPEC and SPEC.loader
sv = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = sv
SPEC.loader.exec_module(sv)


def write(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


class FakeHeaders:
    def get_content_type(self):
        return "text/html"

    def get_content_charset(self):
        return "utf-8"


class FakeResponse:
    def __init__(self, url: str, body: bytes):
        self.url = url
        self.body = body
        self.headers = FakeHeaders()

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False

    def geturl(self):
        return self.url

    def read(self, limit=-1):
        return self.body if limit < 0 else self.body[:limit]


class SiteVaultTests(unittest.TestCase):
    def test_terminal_snapshot_skips_binary_image_saved_as_index_html(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            image = root / "avatar/hash/index.html"
            image.parent.mkdir(parents=True)
            jpeg = b"\xff\xd8\xff\xe0\x00\x10JFIF\x00offline-image\xff\xd9"
            image.write_bytes(jpeg)
            page = write(root / "index.html", "<!doctype html><html><body>Article</body></html>")

            changed = sv.make_external_snapshot_terminal(root, "https://example.test/", lambda _m: None)

            self.assertEqual(changed, 1)
            self.assertEqual(image.read_bytes(), jpeg)
            self.assertIn("sitevault-terminal-external-runtime", page.read_text())

    def test_asset_alias_repairs_case_hash_and_relative_root_mismatch(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            stored = root / "images/default-source/products/872_cs.f6fe8dbc34.jpg"
            stored.parent.mkdir(parents=True)
            stored.write_bytes(b"correct-color-strip")
            write(
                root / "mooring/amsteel--blue/index.html",
                '<html><body><img src="../images/default-source/products//872_CS.jpg" '
                'alt="color-options"></body></html>',
            )

            created = sv._materialize_siteone_asset_aliases(root)

            expected = root / "mooring/images/default-source/products/872_CS.jpg"
            self.assertGreaterEqual(created, 1)
            self.assertEqual(expected.read_bytes(), b"correct-color-strip")

    def test_asset_alias_repairs_image_suffix_mismatch(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            stored = root / "images/default-source/products/823_cs.47ed8d4cce.png"
            stored.parent.mkdir(parents=True)
            stored.write_bytes(b"png-color-strip")
            write(
                root / "mooring/amsteel--x/index.html",
                '<html><body><img src="../images/default-source/products//823_CS.jpg" '
                'alt="color-options"></body></html>',
            )

            created = sv._materialize_siteone_asset_aliases(root)

            expected = root / "mooring/images/default-source/products/823_CS.jpg"
            self.assertGreaterEqual(created, 1)
            self.assertEqual(expected.read_bytes(), b"png-color-strip")

    def test_image_rich_snapshot_with_missing_relative_assets_is_rejected(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            page = write(
                root / "index.html",
                "<html><body><h1>Archived store</h1><p>Meaningful visible page content "
                + ("that is long enough for validation and describes the store products clearly. " * 30)
                + "</p>"
                + "".join(f'<img src="images/missing-{i}.jpg" alt="Product {i}">' for i in range(6))
                + "</body></html>",
            )

            quality = sv.validate_siteone_snapshot(page, "https://shop.test/", root)

            self.assertFalse(quality["ok"])
            self.assertIn("most visible images are missing locally", quality["reason"])

    def test_asset_alias_recovers_binary_media_from_polluted_index_html(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            jpeg = b"\xff\xd8\xff\xe0\x00\x10JFIF\x00avatar-photo\xff\xd9"
            stored = root / "_secure.gravatar.com/avatar/avatarhash/index.html"
            stored.parent.mkdir(parents=True)
            stored.write_bytes(b"<style>old terminal wrapper</style>" + jpeg + b"<script>old wrapper</script>")
            write(
                root / "article/index.html",
                '<html><body><img src="../_secure.gravatar.com/avatar/avatarhash.1f55bfcd98.jpg" '
                'alt="Author"></body></html>',
            )

            created = sv._materialize_siteone_asset_aliases(root)

            expected = root / "_secure.gravatar.com/avatar/avatarhash.1f55bfcd98.jpg"
            self.assertGreaterEqual(created, 1)
            self.assertEqual(expected.read_bytes(), jpeg)

    def test_terminal_snapshot_reveals_downloaded_grid_and_activates_local_lazy_media(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            write(root / "images/product.jpg", "local product photograph")
            page = write(
                root / "index.html",
                '<html><head></head><body><div class="preloader skeleton-carousel">Loading</div>'
                '<div class="portfolio-preloader-wrapper" style="opacity:0;height:0">'
                '<img class="lazyload" src="data:image/gif;base64,R0lGODlhAQABAIAAAAAAAP" '
                'data-src="images/product.jpg" loading="lazy" alt="Product"></div>'
                '<div class="preloader skeleton product-gallery-skeleton">Gallery loading</div>'
                '<div class="product-gallery" style="opacity:0;height:0"><img src="images/product.jpg"></div>'
                '</body></html>',
            )
            changed = sv.make_external_snapshot_terminal(root, "https://shop.test/", lambda _m: None)
            self.assertEqual(changed, 1)
            rendered = page.read_text()
            self.assertIn('.preloader.skeleton,.preloader.skeleton-carousel,.product-gallery-skeleton', rendered)
            self.assertIn('.portfolio-preloader-wrapper{display:grid!important;opacity:1!important', rendered)
            self.assertIn('.product-gallery{display:block!important;opacity:1!important', rendered)
            self.assertIn('src="images/product.jpg"', rendered)
            self.assertIn('loading="eager"', rendered)
            self.assertIn("setProperty('min-height',h+'px','important')", rendered)

    def test_attribute_lookup_does_not_confuse_src_with_lazy_or_provenance_attributes(self):
        tag = (
            '<img data-src="https://remote.test/lazy.jpg" '
            'data-sf-original-src="https://remote.test/original.jpg" '
            'src="data:image/png;base64,QUJD">'
        )
        self.assertEqual(sv.get_attribute(tag, "src")[0], "data:image/png;base64,QUJD")
        self.assertEqual(sv.get_attribute(tag, "data-src")[0], "https://remote.test/lazy.jpg")
        self.assertEqual(sv._active_remote_resource_urls(tag), [])

    def test_historical_snapshot_neutralizes_only_active_remote_dependencies(self):
        with tempfile.TemporaryDirectory() as temp:
            page = write(
                Path(temp) / "history.html",
                '<html><head><link rel="stylesheet" href="https://remote.test/missing.css">'
                '<style>.unused{background:url(https://remote.test/bg.jpg)}</style></head><body>'
                '<img data-sf-original-src="https://remote.test/original.jpg" '
                'src="data:image/png;base64,QUJD" srcset="https://remote.test/large.jpg 2x">'
                '<iframe src="https://tracker.test/widget"></iframe><p>'
                + ('Visible historical article text. ' * 20) + '</p></body></html>',
            )
            count = sv._neutralize_historical_remote_resources(page)
            self.assertGreaterEqual(count, 4)
            rendered = page.read_text()
            self.assertIn('data-sf-original-src="https://remote.test/original.jpg"', rendered)
            self.assertIn("data:image/png", rendered)
            self.assertEqual(sv._active_remote_resource_urls(rendered), [])

    def test_embedded_product_card_is_forced_visible_offline(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            card = write(
                root / "offline_external/_sitevault_cards/widget.html",
                "<!doctype html><html><body>Archived widget card</body></html>",
            )
            page = write(
                root / "shopping/rope/index.html",
                '<html><head></head><body><iframe class="wp-embedded-content" '
                'style="position: absolute; visibility: hidden;" '
                'src="https://shop.test/product/widget/embed/"></iframe></body></html>',
            )
            sv.decorate_external_embeds(
                root,
                "https://primary.test/",
                {"https://shop.test/product/widget/embed/": card},
                False,
                lambda _message: None,
            )
            text = page.read_text()
            self.assertIn('data-sitevault-local-src="../../offline_external/_sitevault_cards/widget.html"', text)
            self.assertIn("visibility:visible!important", text)
            self.assertNotIn("visibility: hidden", text)
            self.assertIn("allow-top-navigation-by-user-activation", text)

    def test_native_card_prefers_local_og_product_photo_over_large_embedded_promo(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            host = root / "offline_external/shop.test/product-widget-job"
            photo = write(host / "images/widget.jpg", "correct product photograph")
            product = write(
                host / "product/widget/index.html",
                '<html><head><meta property="og:title" content="Blue Widget - Shop">'
                '<meta property="og:image" content="https://shop.test/images/widget.jpg"></head>'
                '<body><img src="data:image/webp;base64,' + ("QUJD" * 1000) +
                '" alt="unrelated promotional art"><h1>Blue Widget</h1><p>$ 19.95</p></body></html>',
            )
            card = root / "offline_external/_sitevault_cards/widget.html"
            quality = sv.generate_static_embed_card(
                "https://shop.test/product/widget/embed/",
                "https://shop.test/product/widget/",
                product,
                card,
            )
            self.assertIsNotNone(quality)
            rendered = card.read_text()
            self.assertIn("data:image/jpeg;base64,", rendered)
            self.assertIn("Y29ycmVjdCBwcm9kdWN0IHBob3RvZ3JhcGg=", rendered)
            self.assertNotIn("unrelated promotional art", rendered)

    def test_native_card_embeds_real_image_bytes_for_file_url_iframes(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            job = root / "offline_external/shop.test/widget-job"
            photo = job / "images/widget.png"
            photo.parent.mkdir(parents=True)
            photo.write_bytes(b"\x89PNG\r\n\x1a\nactual-product-image")
            product = write(
                job / "product/widget/index.html",
                '<meta property="og:title" content="Widget"><meta property="og:image" '
                'content="https://shop.test/images/widget.png"><p>$ 12.00</p>',
            )
            card = root / "offline_external/_sitevault_cards/widget.html"

            quality = sv.generate_static_embed_card(
                "https://shop.test/product/widget/embed/",
                "https://shop.test/product/widget/",
                product,
                card,
            )

            self.assertIsNotNone(quality)
            rendered = card.read_text()
            self.assertIn("data:image/png;base64,", rendered)
            image_tag = rendered[rendered.index('<img '):rendered.index('>', rendered.index('<img ')) + 1]
            self.assertTrue(sv.get_attribute(image_tag, "src")[0].startswith("data:image/png;base64,"))

    def test_resource_artifact_manifest_entry_is_invalidated(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            artifact = write(
                root / "offline_external/example.test/_js.smile.io/v1/smile-lite.js.sitevault.html",
                "<html><body>function loyaltyWidget(){ return true; }</body></html>",
            )
            requested = "https://example.test/articles/rope-guide/"
            write(
                root / sv.EXTERNAL_MANIFEST,
                json.dumps({
                    "strategy": sv.SITEONE_ISOLATED_STRATEGY,
                    "pages": {
                        requested: {
                            "status": "ok", "requested_url": requested,
                            "entry": str(artifact.relative_to(root)),
                        }
                    },
                }),
            )
            self.assertEqual(sv.load_external_mapping(root), {})
            record = json.loads((root / sv.EXTERNAL_MANIFEST).read_text())["pages"][requested]
            self.assertEqual(record["status"], "online-only")
            self.assertIn("resource artifact", record["quality"]["reason"])
            quality = sv.validate_siteone_snapshot(artifact, requested, artifact.parent)
            self.assertFalse(quality["ok"])

    def test_existing_native_cards_refresh_without_downloading(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            product_url = "https://shop.test/product/widget/"
            embed_url = product_url + "embed/"
            job = root / "offline_external/shop.test/widget-job"
            photo = write(job / "images/widget.jpg", "local product photo")
            product = write(
                job / "product/widget/index.html",
                '<meta property="og:title" content="Widget"><meta property="og:image" '
                'content="https://shop.test/images/widget.jpg"><p>$ 12.00</p>',
            )
            card = write(root / "offline_external/_sitevault_cards/widget.html", "old generated card")
            write(
                root / sv.EXTERNAL_MANIFEST,
                json.dumps({
                    "pages": {
                        product_url: {"status": "ok", "entry": str(product.relative_to(root))},
                        embed_url: {
                            "status": "ok", "entry": str(card.relative_to(root)),
                            "archiver": "SiteVault native product card", "quality": {},
                        },
                    }
                }),
            )
            count = sv.refresh_external_product_cards(
                root,
                "https://primary.test/",
                {product_url: product, embed_url: card},
                lambda _message: None,
            )
            self.assertEqual(count, 1)
            self.assertIn("data:image/jpeg;base64,", card.read_text())
            self.assertTrue(card.with_name(card.name + ".pre-5.2.4.bak").is_file())
            self.assertTrue(photo.is_file())

    def test_primary_wordpress_import_map_and_hashed_module_alias_are_localized(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            module = write(
                root / "wp-includes/js/dist/script-modules/interactivity/index.min.js",
                "export const store = {};",
            )
            page = write(
                root / "guides/rope/index.html",
                '<script id="wp-importmap" type="importmap">\n'
                '{"imports":{"@wordpress/interactivity":'
                '"https://primary.test/wp-includes/js/dist/script-modules/interactivity/index.min.js?ver=abc"}}\n'
                '</script>\n'
                '<link rel="modulepreload" '
                'href="../../wp-includes/js/dist/script-modules/interactivity/index.min.132d2f4170.js">',
            )
            external = write(
                root / "offline_external/shop.test/index.html",
                '<script type="importmap">{"imports":{"shop":"https://primary.test/'
                'wp-includes/js/dist/script-modules/interactivity/index.min.js"}}</script>',
            )

            changed, aliases = sv.repair_primary_module_assets(
                root, "https://primary.test/", False, lambda _message: None
            )

            self.assertEqual(changed, 1)
            self.assertEqual(aliases, 1)
            self.assertIn(
                '"@wordpress/interactivity":"../../wp-includes/js/dist/'
                'script-modules/interactivity/index.min.js"',
                page.read_text(),
            )
            alias = module.with_name("index.min.132d2f4170.js")
            self.assertTrue(alias.is_file())
            self.assertEqual(alias.read_text(), module.read_text())
            self.assertIn("https://primary.test/", external.read_text())

    def test_internal_links_always_local_and_external_links_follow_manifest(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            write(root / "about/index.html", "<html><body>About content</body></html>")
            external = write(
                root / "offline_external/example.com/product/index.html",
                "<html><body>Archived product content</body></html>",
            )
            page = write(
                root / "index.html",
                '<html><body>'
                '<a id="inside" href="https://primary.test/about/">About</a>'
                '<a id="outside" href="https://example.com/product/" '
                'title="SiteVault: no verified offline copy is available; this opens the original online page.">Product</a>'
                '<a id="missing" href="https://missing.test/article/" '
                'title="SiteVault: offline and original versions available; right-click to choose.">Missing</a>'
                '</body></html>',
            )
            mapping = {"https://example.com/product/": external}
            sv.decorate_site_links(root, "https://primary.test/", mapping, "online", False, lambda _m: None)
            text = page.read_text()
            self.assertIn('id="inside" href="about/index.html"', text)
            self.assertIn('data-sitevault-kind="internal"', text)
            self.assertIn('id="outside" href="offline_external/example.com/product/index.html"', text)
            self.assertIn('data-sitevault-kind="external"', text)
            self.assertIn('title="SiteVault: offline and original versions available; right-click to choose."', text)
            self.assertIn('id="missing" href="https://missing.test/article/"', text)
            self.assertIn('data-sitevault-status="online-only"', text)
            self.assertIn('no verified offline copy is available', text)
            self.assertIn("dataset.sitevaultKind==='internal'?'local':mode()", text)
            failures = sv.audit_primary_link_contract(
                root, "https://primary.test/", sv.load_external_mapping(root) or mapping, lambda _m: None
            )
            self.assertEqual(failures, [])

    def test_internal_query_and_fragment_remain_on_local_navigation(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            write(root / "index.html", "<html><body>Home</body></html>")
            page = write(
                root / "contact/index.html",
                '<html><body><a href="https://primary.test/?utm_source=directory#top">Home</a></body></html>',
            )
            sv.decorate_site_links(root, "https://primary.test/", {}, "online", False, lambda _m: None)
            text = page.read_text()
            self.assertIn('href="../index.html?utm_source=directory#top"', text)
            self.assertIn('data-sitevault-kind="internal"', text)
            self.assertEqual(
                sv.audit_primary_link_contract(root, "https://primary.test/", {}, lambda _m: None),
                [],
            )

    def test_direct_external_pdf_keeps_its_document_path(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            document = write(
                root / "offline_external/files.test/guides/safety.pdf",
                "%PDF-1.7\nDirect archived document\n%%EOF\n",
            )
            page = write(
                root / "safety/index.html",
                '<html><body><a href="https://files.test/guides/safety.pdf">Safety guide</a></body></html>',
            )
            mapping = {"https://files.test/guides/safety.pdf": document}
            sv.decorate_site_links(root, "https://primary.test/", mapping, "offline", False, lambda _m: None)
            text = page.read_text()
            self.assertIn('href="../offline_external/files.test/guides/safety.pdf"', text)
            self.assertNotIn("safety.pdf.sitevault.html", text)
            self.assertEqual(
                sv.audit_primary_link_contract(root, "https://primary.test/", mapping, lambda _m: None),
                [],
            )

    def test_clean_preflight_never_mutates_primary_html(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            page = write(
                root / "index.html",
                '<html><body><a href="about/index.html" data-sitevault-local="about/index.html" '
                'data-sitevault-online="https://primary.test/about/">About</a></body></html>',
            )
            before = page.read_bytes()
            logs: list[str] = []
            sv._restore_primary_external_urls(root, "https://primary.test/", logs.append)
            self.assertEqual(page.read_bytes(), before)
            self.assertTrue(any("read-only" in line for line in logs))

    def test_http_meta_and_javascript_redirects_are_resolved_before_capture(self):
        base = "https://redirect.test"

        def open_request(request, timeout=0):
            del timeout
            url = request.full_url
            if url.endswith("/old"):
                return FakeResponse(url, b'<!doctype html><meta http-equiv="refresh" content="0; url=/final">')
            if url.endswith("/script"):
                return FakeResponse(url, b'<html><script>window.location.replace("/final")</script></html>')
            return FakeResponse(url, b'<!doctype html><title>Final</title><p>Substantial destination page.</p>')

        with mock.patch.object(sv.urllib.request, "urlopen", side_effect=open_request):
            for path in ("/old", "/script"):
                logs: list[str] = []
                resolved = sv.resolve_external_redirect(base + path, logs.append)
                self.assertEqual(resolved, base + "/final")
                self.assertTrue(any("resolved before capture" in line for line in logs))

    def test_validator_finds_host_root_assets_and_ignores_source_word_captcha(self):
        with tempfile.TemporaryDirectory() as temp:
            job = Path(temp)
            host = job / "shop.test"
            write(host / "assets/site.css", "body{color:#222}")
            write(host / "images/product.jpg", "fake image bytes")
            page = write(
                host / "product/widget/index.html",
                '<!doctype html><html><head><link rel="stylesheet" href="/assets/site.css">'
                '<script>const captchaDocumentationExample = true;</script></head><body>'
                '<h1>Useful product page</h1><p>' + ('Visible product details. ' * 20) + '</p>'
                '<picture><source srcset="/images/product.jpg 1x"></picture></body></html>',
            )
            quality = sv.validate_siteone_snapshot(page, "https://shop.test/product/widget/", job)
            self.assertTrue(quality["ok"], quality)
            self.assertEqual(quality["local_images"], 1)
            self.assertEqual(quality["missing_stylesheets"], 0)

            challenge = write(
                host / "challenge/index.html",
                '<html><head><script src="/cdn-cgi/challenge-platform/x.js"></script></head>'
                '<body>Verify you are human to continue.</body></html>',
            )
            rejected = sv.validate_siteone_snapshot(challenge, "https://shop.test/challenge/", job)
            self.assertFalse(rejected["ok"])
            self.assertIn("challenge", rejected["reason"])

    def test_terminalized_redirect_wrapper_is_still_html_and_is_rejected(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            wrapper = write(
                root / "redirect/index.html",
                '<style id="sitevault-terminal-external-style">body{color:black}</style>'
                '<meta http-equiv="refresh" content="0; url=https://successor.test/store/">'
                '<script id="sitevault-terminal-external-runtime">void 0</script>',
            )
            self.assertTrue(sv.file_looks_like_html(wrapper))
            self.assertEqual(
                sv._tiny_redirect_url(wrapper, "https://retired.test/"),
                "https://successor.test/store/",
            )
            quality = sv.validate_siteone_snapshot(wrapper, "https://retired.test/", root)
            self.assertFalse(quality["ok"], quality)

    def test_redirect_wrapper_rejects_assets_private_hosts_and_siteone_pseudo_paths(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            requested = "https://shop.test/product/widget/"
            cases = {
                "image": "https://cdn.test/images/product.png",
                "private": "http://127.0.0.1/",
                "pseudo": "https://shop.test/_shop.test/product/widget.html",
                "error": "https://shop.test/404.aspx",
            }
            for name, target in cases.items():
                wrapper = write(
                    root / name / "index.html",
                    f'<meta http-equiv="refresh" content="0; url={target}">',
                )
                self.assertIsNone(sv._tiny_redirect_url(wrapper, requested), name)

    def test_login_and_error_redirect_destinations_are_online_only(self):
        self.assertIn(
            "login",
            sv._external_skip_reason("https://accounts.test/v3/signin/identifier") or "",
        )
        self.assertIn(
            "error",
            sv._external_skip_reason("https://publisher.test/404.aspx?old=/article") or "",
        )

    def test_discovery_uses_only_primary_html(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            write(root / "index.html", '<a href="https://good.test/article/">Good</a>')
            write(root / "offline_external/bad/index.html", '<a href="https://pollution.test/one/">Bad</a>')
            write(root / "offline_external_pre_v5_old/bad.html", '<a href="https://pollution.test/two/">Bad</a>')
            write(root / "other/index.html.pre-sitevault-links.bak", '<a href="https://pollution.test/three/">Bad</a>')
            write(root / "unsafe.html", '<a href="https://good.test/&quot;Library/image.jpg">Unsafe</a>')
            urls = sv.discover_external_page_links(root, "https://primary.test/", 0, lambda _m: None)
            self.assertEqual(urls, ["https://good.test/article/"])

    def test_atomic_commit_success_and_rollback(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            write(root / "offline_media/keep.txt", "keep")
            write(root / "offline_external/old.html", "old")
            write(root / sv.EXTERNAL_MANIFEST, json.dumps({"version": "old"}))
            write(root / "offline_external_pre_v5_old/stale.html", "stale")
            staging = root / ".sitevault-external-v6-staging-test"
            write(staging / "new.html", "new")
            manifest = {"version": sv.APP_VERSION, "pages": {}}
            sv._atomic_commit_external_archive(root, staging, manifest, True, lambda _m: None)
            self.assertEqual((root / "offline_external/new.html").read_text(), "new")
            self.assertTrue((root / "offline_media/keep.txt").is_file())
            self.assertFalse((root / "offline_external_pre_v5_old").exists())
            self.assertEqual(json.loads((root / sv.EXTERNAL_MANIFEST).read_text())["version"], sv.APP_VERSION)

        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            write(root / "offline_external/old.html", "old")
            write(root / sv.EXTERNAL_MANIFEST, json.dumps({"version": "old"}))
            staging = root / ".sitevault-external-v6-staging-test"
            write(staging / "new.html", "new")
            with mock.patch.object(sv.os, "replace", side_effect=OSError("simulated commit failure")):
                with self.assertRaises(RuntimeError):
                    sv._atomic_commit_external_archive(
                        root, staging, {"version": sv.APP_VERSION, "pages": {}}, True, lambda _m: None
                    )
            self.assertEqual((root / "offline_external/old.html").read_text(), "old")
            self.assertEqual(json.loads((root / sv.EXTERNAL_MANIFEST).read_text())["version"], "old")

    def test_siteone_wrapper_redirect_is_recaptured_and_original_becomes_alias(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            write(root / "index.html", '<a href="https://retired.test/product/old/">Old store</a>')
            old = "https://retired.test/product/old/"
            successor = "https://successor.test/store/"

            def fake_capture(_binary, _help, url, capture_root, _cache, _browser, _browser_path,
                             _log, _controller, _ordinal, _total):
                job = sv._external_job_dir(capture_root, url)
                job.mkdir(parents=True, exist_ok=True)
                write(job / ".sitevault-url.txt", url + "\n")
                if url == old:
                    entry = write(
                        job / "product/old/index.html",
                        f'<meta http-equiv="refresh" content="0; url={successor}">',
                    )
                    quality = sv.validate_siteone_snapshot(entry, url, job)
                else:
                    entry = write(
                        job / "store/index.html",
                        '<!doctype html><html><body><h1>Successor store</h1><p>'
                        + ('Complete visible store content. ' * 20)
                        + '</p></body></html>',
                    )
                    quality = sv.validate_siteone_snapshot(entry, url, job)
                return entry, quality, job, None

            cfg = sv.CreateConfig(url="https://primary.test/", output=root, siteone_binary="/fake/primary-siteone")
            cfg.external_depth = 1
            cfg.clean_external_rebuild = True
            cfg.external_workers = 1
            with (
                mock.patch.object(sv, "find_modern_siteone_binary", return_value="/fake/siteone"),
                mock.patch.object(
                    sv, "probe_siteone_help",
                    return_value=(
                        "--url-list=<file>\n--single-page\n--offline-export-dir=<dir>\n"
                        "--max-visited-urls=<count>\n"
                    ),
                ),
                mock.patch.object(sv, "discover_external_page_links", return_value=[old]),
                mock.patch.object(sv, "resolve_external_redirect", side_effect=lambda url, _log: url),
                mock.patch.object(sv, "_capture_isolated_page", side_effect=fake_capture),
                mock.patch.object(sv, "find_chromium_binary", return_value=None),
                mock.patch.object(sv, "find_browsertrix_runtime", return_value=None),
            ):
                manifest = sv.archive_external_pages(cfg, lambda _m: None, lambda *_a, **_k: None, None)
            self.assertEqual(manifest["pages"][old]["status"], "ok")
            self.assertEqual(manifest["pages"][old]["resolved_url"], successor)
            self.assertTrue(manifest["pages"][old]["redirect_alias"])
            entry = root / manifest["pages"][old]["entry"]
            self.assertTrue(entry.is_file())
            self.assertIn("Successor store", entry.read_text())

    def test_post_redirect_login_page_is_not_sent_to_capture(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            good = "https://article.test/guide/"
            mail = "http://mail.test/"
            login = "https://accounts.test/v3/signin/identifier"
            captured: list[str] = []

            def fake_capture(_binary, _help, url, capture_root, _cache, _browser, _browser_path,
                             _log, _controller, _ordinal, _total):
                captured.append(url)
                job = sv._external_job_dir(capture_root, url)
                entry = write(
                    job / "guide/index.html",
                    '<!doctype html><html><body><h1>Useful guide</h1><p>'
                    + ('Substantial visible article content. ' * 20)
                    + '</p></body></html>',
                )
                return entry, sv.validate_siteone_snapshot(entry, url, job), job, None

            cfg = sv.CreateConfig(url="https://primary.test/", output=root, siteone_binary="/fake/primary")
            cfg.external_depth = 1
            cfg.clean_external_rebuild = True
            cfg.external_workers = 1
            with (
                mock.patch.object(sv, "find_modern_siteone_binary", return_value="/fake/siteone"),
                mock.patch.object(
                    sv, "probe_siteone_help",
                    return_value="--url-list=<file>\n--single-page\n--offline-export-dir=<dir>\n--max-visited-urls=<count>\n",
                ),
                mock.patch.object(sv, "discover_external_page_links", return_value=[good, mail]),
                mock.patch.object(
                    sv, "resolve_external_redirect",
                    side_effect=lambda url, _log: login if url == mail else url,
                ),
                mock.patch.object(sv, "_capture_isolated_page", side_effect=fake_capture),
                mock.patch.object(sv, "find_chromium_binary", return_value=None),
                mock.patch.object(sv, "find_browsertrix_runtime", return_value=None),
            ):
                manifest = sv.archive_external_pages(cfg, lambda _m: None, lambda *_a, **_k: None, None)
            self.assertEqual(captured, [good])
            self.assertEqual(manifest["pages"][mail]["status"], "online-only")
            self.assertIn("excluded by policy", manifest["pages"][mail]["quality"]["reason"])

    def test_browsertrix_page_records_require_real_success_not_merely_a_record(self):
        good = sv._browsertrix_record_quality({
            "status": 200, "loadState": 4, "title": "Useful rope guide",
            "text": "Substantial archived article content. " * 20,
        })
        self.assertTrue(good["ok"], good)
        not_found = sv._browsertrix_record_quality({
            "status": 404, "loadState": 3, "title": "Page not found",
            "text": "Navigation and error-page text. " * 20,
        })
        self.assertFalse(not_found["ok"], not_found)
        no_response = sv._browsertrix_record_quality({"status": None, "loadState": 0})
        self.assertFalse(no_response["ok"], no_response)

    def test_browsertrix_fullpage_screenshot_becomes_visible_terminal_wrapper(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            warc = root / "archive/screenshots-test.warc.gz"
            warc.parent.mkdir(parents=True)
            png = b"\x89PNG\r\n\x1a\n" + b"visual page bytes"
            record = (
                b"WARC/1.1\r\n"
                b"WARC-Type: resource\r\n"
                b"WARC-Target-URI: urn:fullPage:https://example.test/guide/\r\n"
                b"Content-Type: image/png\r\n"
                + f"Content-Length: {len(png)}\r\n\r\n".encode()
                + png + b"\r\n\r\n"
            )
            with sv.gzip.open(warc, "wb") as handle:
                handle.write(record)
            screenshots = sv._browsertrix_fullpage_screenshots(root)
            self.assertEqual(screenshots["https://example.test/guide/"], png)
            wrapper = sv._browsertrix_visual_wrapper(
                "https://example.test/guide/", "../screenshots/guide.png",
                title="Useful guide", extracted_text="Searchable article text",
            )
            self.assertIn("Live browser snapshot", wrapper)
            self.assertIn("../screenshots/guide.png", wrapper)
            self.assertIn("Searchable article text", wrapper)
            self.assertNotIn("replay-web-page", wrapper)

    def test_wayback_lookup_records_snapshot_provenance_and_uses_cache(self):
        class Response:
            def __enter__(self): return self
            def __exit__(self, *_args): return False
            def read(self):
                return json.dumps([
                    ["timestamp", "original", "statuscode", "mimetype", "digest"],
                    ["20200102030405", "https://gone.test/guide/", "200", "text/html", "ABC"],
                    ["20240203040506", "https://gone.test/guide/", "200", "text/html", "DEF"],
                ]).encode()
        with tempfile.TemporaryDirectory() as temp, mock.patch.object(sv.urllib.request, "urlopen", return_value=Response()) as fetch:
            first = sv._wayback_snapshot("https://gone.test/guide/", Path(temp), lambda _m: None)
            second = sv._wayback_snapshot("https://gone.test/guide/", Path(temp), lambda _m: None)
        self.assertEqual(first, second)
        self.assertEqual(first["timestamp"], "20240203040506")
        self.assertIn("web.archive.org/web/20240203040506/", first["snapshot_url"])
        self.assertEqual(fetch.call_count, 1)

    def test_retry_only_recovery_preserves_working_archive_and_updates_failed_page(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            write(root / "offline_external/working/index.html", "<h1>Existing working page</h1>")
            failed = "https://failed.test/guide/"
            manifest = {
                "strategy": sv.SITEONE_ISOLATED_STRATEGY,
                "pages": {
                    "https://working.test/": {
                        "status": "ok", "entry": "offline_external/working/index.html",
                    },
                    failed: {"status": "online-only", "quality": {"reason": "missing output"}},
                },
            }
            write(root / sv.EXTERNAL_MANIFEST, json.dumps(manifest))

            def fake_live(urls, capture_root, *_args, **_kwargs):
                entry = write(
                    capture_root / "browsertrix/live-001/pages/recovered.html",
                    "<!doctype html><h1>Recovered page</h1>",
                )
                write(capture_root / "browsertrix/live-001/replay/ui.js", "// replay")
                write(capture_root / "browsertrix/live-001/sitevault-external.wacz", "wacz")
                return {failed: entry}, {failed: {"ok": True, "reason": "validated"}}

            cfg = sv.CreateConfig(url="https://primary.test/", output=root, siteone_binary="unused")
            cfg.external_recovery = "live"
            cfg.retry_external_failures_only = True
            with (
                mock.patch.object(sv, "find_browsertrix_runtime", return_value="/usr/bin/podman"),
                mock.patch.object(sv, "_replay_assets_available", return_value=True),
                mock.patch.object(sv, "_run_browsertrix_batches", side_effect=fake_live),
            ):
                result = sv.recover_online_only_external_pages(
                    cfg, lambda _m: None, lambda *_a, **_k: None, None
                )
            self.assertTrue((root / "offline_external/working/index.html").is_file())
            self.assertEqual(result["pages"][failed]["status"], "ok")
            recovered_entry = root / result["pages"][failed]["entry"]
            self.assertTrue(recovered_entry.is_file())
            self.assertIn("Recovered page", recovered_entry.read_text())

    def test_retry_only_upgrades_old_nested_historical_replay_without_live_retry(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            old = "https://gone.test/guide/"
            old_entry = write(
                root / "offline_external/old-history/pages/blank.html",
                "<!doctype html><h1>Old nested replay wrapper</h1>",
            )
            write(
                root / sv.EXTERNAL_MANIFEST,
                json.dumps({
                    "pages": {
                        old: {
                            "status": "ok", "entry": str(old_entry.relative_to(root)),
                            "archiver": "Browsertrix historical WACZ",
                            "quality": {"historical": True},
                        }
                    }
                }),
            )

            def fake_history(urls, capture_root, *_args, **_kwargs):
                self.assertEqual(urls, [old])
                entry = write(
                    capture_root / "browsertrix/history-static/recovered/index.html",
                    "<!doctype html><h1>Visible self-contained history</h1>",
                )
                return {old: entry}, {old: {
                    "ok": True, "reason": "self-contained historical snapshot passed",
                    "historical": True, "capture_format": "self-contained HTML",
                }}

            cfg = sv.CreateConfig(url="https://primary.test/", output=root, siteone_binary="unused")
            cfg.external_recovery = "live-history"
            with (
                mock.patch.object(sv, "find_browsertrix_runtime", return_value="/usr/bin/podman"),
                mock.patch.object(sv, "_replay_assets_available", return_value=True),
                mock.patch.object(sv, "_run_browsertrix_batches") as live,
                mock.patch.object(sv, "_historical_browsertrix_recovery", side_effect=fake_history),
            ):
                result = sv.recover_online_only_external_pages(
                    cfg, lambda _m: None, lambda *_a, **_k: None, None
                )
            live.assert_not_called()
            self.assertEqual(result["pages"][old]["archiver"], "Historical self-contained HTML")
            upgraded = root / result["pages"][old]["entry"]
            self.assertIn("Visible self-contained history", upgraded.read_text())


if __name__ == "__main__":
    unittest.main(verbosity=2)
