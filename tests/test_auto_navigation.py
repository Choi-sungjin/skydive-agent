"""Local policy and intercepted navigation. No real Chrome, DNS or outbound traffic."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from threading import current_thread
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

from skydive import browser, live_browser
from skydive.live_browser import LiveBrowser, safe_navigation_url

SITE = "https://www.python.org/"
ABOUT = SITE + "about/"
OTHER = "https://example.org/"


class AutoNavigationTests(TestCase):
    def setUp(self):
        mocks = ExitStack()
        self.addCleanup(mocks.close)
        self.blocked = [mocks.enter_context(patch(name, side_effect=AssertionError(name)))
                        for name in ("socket.socket.connect", "socket.getaddrinfo", "subprocess.Popen")]
        self.fetch = mocks.enter_context(patch.object(live_browser, "_fetch", return_value=b"<title>Fixture</title>"))
        self.live = LiveBrowser([SITE], auto_navigation=True)
        self.addCleanup(self.live.close)
        self.live._start = Mock(side_effect=self.start)
        self.live._move = Mock()
        self.links = []
        self.view_changes = {}
        self.row_changes = {}
        self.checks = []
        self.same_element = True
        self.routes = []

    def tearDown(self):
        for blocked in self.blocked:
            blocked.assert_not_called()

    def start(self):
        self.live._owner = current_thread()
        self.live._browser = Mock()
        self.live._browser.new_context.side_effect = self.context

    def context(self, **options):
        self.assertTrue(options["offline"])
        self.assertEqual(options["service_workers"], "block")
        self.assertFalse(options["accept_downloads"])
        context = Mock()
        page = context.new_page.return_value
        page.context = context
        page.is_closed.return_value = False

        def goto(url, *, wait_until):
            route = self.route(url)
            if not route.fulfill.called or route.abort.called:
                raise ValueError("navigation denied")
            page.url = url
            return SimpleNamespace(status=200)

        def evaluate(script, arg=None):
            if "new URL" in script:  # Legacy manually approved open.
                return arg
            if script != live_browser._SCAN:
                return None
            if arg and "revision" in arg:
                self.checks.append(arg)
                if not self.same_element:
                    return False  # DOM identity or hit test failed inside _SCAN.
            rows = [dict(label="Read", role="link", href=href, hint="", pos=i, x=30, y=20)
                    for i, href in enumerate(self.links)]
            for i, fields in self.row_changes.items():
                rows[i].update(fields)
            return dict(title="Fixture", rows=rows, width=800, height=500, outerWidth=800,
                        outerHeight=500, scroll_y=0, scroll_x=0, exact_y=0, scroll_max=0) | self.view_changes

        def capture(script, arg):
            self.assertEqual(arg, {"retain": True})
            handle = Mock()
            handle.evaluate.return_value = evaluate(script)
            return handle

        page.goto.side_effect = goto
        page.evaluate.side_effect = evaluate
        page.evaluate_handle.side_effect = capture
        return context

    def route(self, url, *, kind="document", method="GET", top=True):
        frame = self.live._page.main_frame if top else object()
        route = Mock()
        route.request = SimpleNamespace(method=method, frame=frame, resource_type=kind,
                                        is_navigation_request=lambda: kind == "document", url=url)
        self.live._route(route)
        self.routes.append(route)
        return route

    def test_opt_in_is_explicit_and_never_extends_normal_open(self):
        for flag in (1, "true", None):
            with self.assertRaises(ValueError):
                LiveBrowser(auto_navigation=flag)
        manual = LiveBrowser([SITE])
        with patch.object(manual, "_start") as start:
            for url in (SITE, ABOUT):
                self.assertEqual(manual.navigate_public(url)["error"], "url_not_approved")
            self.assertFalse(manual.perform("open", ABOUT)["ok"])
            start.assert_not_called()
        self.assertFalse(self.live.perform("navigate_public", ABOUT)["ok"])
        self.assertFalse(self.live.perform("open", ABOUT)["ok"])
        self.assertFalse(self.live.navigate_public(SITE, agent="unsafe label")["ok"])
        self.live._start.assert_not_called()

    def test_untrusted_addresses_rejected_before_browser_start(self):
        for url in ("", None, 1, "http://example.org", "data:text/html,x", "javascript:alert(1)",
                    "file:///tmp/file", "https://127.0.0.1/", "https://[::1]/", "https://localhost/",
                    "https://app.local/", "https://internal.lan/", "https://example.org:1234/",
                    "https://user:pass@example.org/", "https://foo\\@example.org/",
                    "https://example.org/\n", "https://example.org/a b",
                    *(SITE + part for part in (
                        "search?q=private", "about/?view=compact", "?key=private", "#session",
                        "search/personal-term", "results/keywords", "profile/person", "u/alice",
                        "subscriptions/login", "api/session", "download/file.zip", "billing/",
                        "about/../logout", "%256Cogin", "topic%20text", "secret.txt", "report.docx",
                        "notes/uuid", "homework/week", "coursework/read", "user@site.org",
                        "public/555123456", "p/c7c18e31-ad02-430e-a930-c71308f23586",
                        "topic/" + "a"*40))):
            with self.subTest(url=url):
                self.assertFalse(safe_navigation_url(url))
                self.assertFalse(self.live.navigate_public(url)["ok"])
        self.live._start.assert_not_called()
        self.fetch.assert_not_called()

    def test_first_approved_site_cross_site_return_and_revisit(self):
        for url in (SITE, ABOUT, OTHER, "https://docs.python.org/3/library/pathlib.html"):
            self.assertTrue(safe_navigation_url(url))
        self.assertTrue(self.live.perform("open", SITE)["ok"])
        page = self.live._page
        result = self.live.navigate_public(ABOUT, agent="local")
        self.assertTrue(result["ok"], result)
        self.assertEqual((result["action"], result["app"], result["url"]), ("open", "browser", ABOUT))
        self.assertRegex(result["snapshot"], "^[0-9a-f]{64}$")
        self.assertIsNot(page, self.live._page)
        page.context.close.assert_called_once()
        self.assertEqual(self.live.perform("back")["url"], SITE)
        self.assertEqual(self.live.navigate_public(OTHER)["url"], OTHER)
        self.assertEqual(self.live.navigate_public(SITE)["url"], SITE)
        self.assertEqual(self.live.sites, (SITE,))
        self.assertFalse(self.live.perform("open", OTHER)["ok"])
        self.assertEqual(self.live.perform("open", SITE)["url"], SITE)
        self.assertEqual([c.args[0] for c in self.fetch.call_args_list], [SITE, ABOUT, SITE, OTHER, SITE, SITE])

    def test_new_destinations_keep_route_and_asset_constraints(self):
        self.fetch.return_value = b'<script src="/static/main.js"></script><img src="https://example.org/img.png">'
        self.links = [ABOUT, OTHER, SITE + "search?q=example", SITE + "account", SITE + "profile/me"]
        result = self.live.navigate_public(SITE)
        self.assertEqual([el["href"] for el in result["elements"]], [ABOUT])
        headers = self.routes[0].fulfill.call_args.kwargs["headers"]
        self.assertEqual(headers["Referrer-Policy"], "no-referrer")
        self.assertIn("form-action 'none'", headers["Content-Security-Policy"])
        self.assertIn("connect-src 'none'", headers["Content-Security-Policy"])
        for route in (self.route(ABOUT), self.route(ABOUT, method="POST"), self.route(ABOUT, top=False),
                      self.route(OTHER), self.route(OTHER + "img.png", kind="image")):
            route.abort.assert_called_once()
        with patch.object(live_browser, "_asset", return_value=(b"/* fixture */", "text/javascript")) as fetch:
            asset_url = SITE + "static/main.js"
            self.route(asset_url, kind="script").fulfill.assert_called_once()
            self.route(asset_url, kind="script").abort.assert_called_once()
            self.route(SITE + "generated.js", kind="script").abort.assert_called_once()
            fetch.assert_called_once_with(asset_url, "script", self.live._asset_link)
        self.fetch.assert_called_once_with(SITE)

    def test_only_an_indexed_public_link_can_ignore_unrelated_carousel_updates(self):
        self.links = [ABOUT, SITE + "one/"]
        opened = self.live.navigate_public(SITE)
        anchors = self.live._anchors
        self.links[1] = SITE + "two/"
        self.live._page.mouse.move.side_effect = lambda *a, **k: self.links.append(SITE + "three/")
        result = self.live.perform("click", index=1, snapshot=opened["snapshot"])
        self.assertEqual(result.get("url"), ABOUT, result)
        self.assertEqual([c.args[0] for c in self.fetch.call_args_list], [SITE, ABOUT])
        self.assertEqual(len(self.checks), 2)
        for check in self.checks:
            self.assertIs(check["revision"], anchors)
            self.assertEqual(check["point"], [30, 20])
            self.assertEqual(check["target"]["href"], ABOUT)
        anchors.dispose.assert_called_once()
        self.assertFalse(self.live.perform("click", index=1, snapshot=opened["snapshot"])["ok"])

    def test_before_movement_all_target_and_viewport_fields_must_match(self):
        self.links = [ABOUT, SITE + "news/"]
        opened = self.live.navigate_public(SITE)
        for key, value in (("label", "Other"), ("role", "button"), ("x", 31), ("y", 21),
                           ("pos", 4), ("hint", "Other"), ("href", ABOUT.rstrip("/"))):
            self.row_changes = {0: {key: value}}
            with self.subTest(key=key):
                self.assertFalse(self.live.perform("press", index=1, snapshot=opened["snapshot"])["ok"])
        self.row_changes.clear()
        for key in ("width", "height", "outerWidth", "outerHeight", "scroll_x", "scroll_y", "exact_y", "scroll_max"):
            self.view_changes = {key: 2}
            with self.subTest(key=key):
                self.assertFalse(self.live.perform("click", index=1, snapshot=opened["snapshot"])["ok"])
        self.view_changes.clear()
        self.live._page.url = SITE + "other/"
        self.assertFalse(self.live.perform("click", index=1, snapshot=opened["snapshot"])["ok"])
        self.live._page.mouse.move.assert_not_called()
        self.fetch.assert_called_once_with(SITE)

    def test_hover_cannot_retarget_reorder_replace_or_obscure_an_anchor(self):
        for change in ("href", "visibility", "node_or_hit", "position", "scroll", "location"):
            with self.subTest(change=change):
                self.links = [SITE + "earlier/", ABOUT, SITE + "later/"]
                self.view_changes.clear()
                self.row_changes.clear()
                self.same_element = True
                opened = self.live.navigate_public(SITE)
                self.fetch.reset_mock()

                def hover(*_, **kwargs):
                    if change == "href":
                        self.links[1] = SITE + "different/"
                    elif change == "visibility":
                        # Same DOM position for About, but filtering reassigns its public index.
                        self.links[0] = SITE + "login"
                    elif change == "node_or_hit":
                        self.same_element = False
                    elif change == "position":
                        self.row_changes[1] = {"x": 32}
                    elif change == "scroll":
                        self.view_changes["scroll_y"] = 90
                    else:
                        self.live._page.url = SITE + "other/"

                self.live._page.mouse.move.side_effect = hover
                reply = self.live.perform("click", index=2, snapshot=opened["snapshot"])
                self.assertEqual(reply["error"], "stale_snapshot")
                self.fetch.assert_not_called()

    def test_manual_and_coordinate_actions_buttons_and_typing_remain_strict(self):
        for mode in ("manual", "coordinates", "button", "textbox"):
            with self.subTest(mode=mode):
                self.row_changes.clear()
                self.links = [ABOUT, SITE + "old/"]
                if mode in ("button", "textbox"):
                    self.row_changes[0] = dict(role=mode, href="")
                view = (self.live.perform("open", SITE) if mode == "manual"
                        else self.live.navigate_public(SITE))
                self.links[1] = SITE + "updated/"
                opts = dict(x=.1, y=.1) if mode == "coordinates" else dict(index=1)
                name, text = ("type", "test") if mode == "textbox" else ("press", "")
                reply = self.live.perform(name, text, snapshot=view["snapshot"], **opts)
                self.assertEqual(reply["error"], "stale_snapshot")
                self.live._page.mouse.move.assert_not_called()
        self.assertFalse(self.checks)

    def test_trailing_slash_resolution_requires_an_unchanged_same_page_link(self):
        self.links = [ABOUT, OTHER + "news/"]
        self.live.navigate_public(SITE)
        self.same_element = False
        denied = self.live.navigate_public(ABOUT.rstrip("/"))
        self.assertEqual(denied["error"], "stale_snapshot")
        self.fetch.assert_called_once_with(SITE)
        self.same_element = True
        self.assertEqual(self.live.navigate_public("https://WWW.PYTHON.ORG:443/about")["url"], ABOUT)
        # An unobserved or cross-origin path is used exactly as supplied.
        self.assertEqual(self.live.navigate_public(OTHER + "news")["url"], OTHER + "news")
        self.assertEqual([c.args[0] for c in self.fetch.call_args_list], [SITE, ABOUT, OTHER + "news"])

    def test_script_rewritten_location_not_promoted_and_wrong_thread_is_denied(self):
        self.assertEqual(self.live.navigate_public(SITE)["url"], SITE)
        with ThreadPoolExecutor(max_workers=1) as pool:
            result = pool.submit(self.live.navigate_public, ABOUT).result()
            self.assertEqual(result["error"], "wrong_thread")
        self.live._page.url = SITE + "search?text=private"
        self.assertFalse(self.live.perform("inspect")["ok"])
        self.assertFalse(self.live.read_page()["ok"])
        self.fetch.assert_called_once_with(SITE)

    def test_real_reader_still_rejects_mixed_dns_and_redirects(self):
        self.fetch.side_effect = browser._fetch
        answers = [(0, 0, 0, "", ("1.1.1.1", 443)), (0, 0, 0, "", ("10.1.2.3", 443))]
        with patch("socket.getaddrinfo", return_value=answers), patch("socket.create_connection") as connect:
            self.assertFalse(self.live.navigate_public(ABOUT)["ok"])
            connect.assert_not_called()
        with patch("socket.getaddrinfo", return_value=answers[:1]), \
                patch("socket.create_connection") as connect, patch("ssl.create_default_context"), \
                patch("skydive.browser.HTTPSConnection") as factory:
            conn = factory.return_value
            conn.getresponse.return_value.status = 302
            self.assertFalse(self.live.navigate_public(ABOUT)["ok"])
            connect.assert_called_once_with(("1.1.1.1", 443), timeout=6)
            self.assertEqual(conn.request.call_count, 1)
            self.assertEqual(conn.request.call_args.args[:2], ("GET", "/about/"))
        self.assertEqual(self.fetch.call_count, 2)
