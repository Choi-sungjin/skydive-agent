"""Set SKYDIVE_BROWSER_LIVE=1 for a disposable Chrome window and a Python.org visit."""
from concurrent.futures import ThreadPoolExecutor
import json
import os
from unittest import TestCase, skipUnless
from unittest.mock import Mock, patch

from skydive.live_browser import LiveBrowser, _AssetLink, _asset, _Resources, _safe_text, _viewport

SITE = "https://www.python.org/"
FIXTURE = "https://example.org/"


class LiveBrowserPolicyTests(TestCase):
    def test_no_implicit_sites_or_unreviewed_commands(self):
        for url in ("http://example.org", "https://user@example.org", "file:///tmp",
                    "https://127.0.0.1", "https://localhost", "https://site.local",
                    "https://example.org/sign-in", "https://example.org/%64elete",
                    "https://example.org/pay", "https://example.org/a.zip"):
            with self.subTest(url=url), self.assertRaises(ValueError):
                LiveBrowser([url])
        browser = LiveBrowser([FIXTURE])
        with patch.object(browser, "_start") as start:
            self.assertFalse(browser.perform("evaluate", "script")["ok"])
            self.assertFalse(browser.perform("open", SITE)["ok"])
            self.assertFalse(browser.perform("open", FIXTURE + "other")["ok"])
            self.assertFalse(browser.perform("open", agent="<user>")["ok"])
            self.assertFalse(browser.perform("open", x=0.4, y=0.5)["ok"])
            self.assertFalse(browser.perform("inspect")["ok"])
            start.assert_not_called()
        self.assertFalse(browser.bring_front())
        self.assertEqual(browser.process_id(), 0)

    def test_only_explicit_same_host_static_assets(self):
        resources = _Resources(FIXTURE)
        resources.feed("""
        <link rel="stylesheet" href="main.css"><script src="/logic.js"></script>
        <link rel="preload" href="/index"><img src="/icon.png">
        <script src="https://remote.example.org/other.js"></script>
        <img src="//127.0.0.1/i"><img src="/logout"><img src="/purchase"><iframe src="/frame"></iframe>
        """)
        self.assertEqual(resources.assets, {
            FIXTURE + "main.css": "stylesheet", FIXTURE + "logic.js": "script",
            FIXTURE + "icon.png": "image"})
        for ip in ("127.0.0.1", "169.254.169.254", "192.168.0.10", "::1", "fc00::1"):
            answers = [(0, 0, 0, "", (ip, 443)), (0, 0, 0, "", ("1.1.1.1", 443))]
            with self.subTest(ip=ip), patch("socket.getaddrinfo", return_value=answers), \
                    patch("socket.create_connection") as connect:
                with self.assertRaises(ValueError):
                    _asset(FIXTURE + "main.css", "stylesheet")
                connect.assert_not_called()

    def test_static_connections_are_pinned_and_closed_on_new_document(self):
        browser = LiveBrowser([FIXTURE])
        self.addCleanup(browser.close)
        pool = browser._asset_link
        def lookup(ip):
            return [(0, 0, 0, "", (ip, 443))]
        def client(*args, **kwargs):
            link = Mock()
            res = link.getresponse.return_value
            res.status = 200
            res.headers.get_content_type.return_value = "text/css"
            res.headers.get.return_value = None
            res.read.return_value = b"body{}"
            res.isclosed.return_value = True
            res.will_close = False
            res.length = 0
            return link
        with patch("socket.getaddrinfo", return_value=lookup("1.1.1.1")) as dns, \
                patch("socket.create_connection") as connect, \
                patch("ssl.create_default_context") as tls, \
                patch("skydive.live_browser.HTTPSConnection", side_effect=client):
            for name in ("one", "two"):
                self.assertEqual(_asset(FIXTURE+name+".css","stylesheet",pool),(b"body{}","text/css"))
            self.assertEqual(connect.call_count,1)
            self.assertEqual(dns.call_count,2)
            self.assertEqual(tls.return_value.wrap_socket.call_args.kwargs["server_hostname"],"example.org")
            first=pool.connection
            self.assertIs(first.auto_open,False)
            self.assertEqual(first.request.call_count,2)
            dns.return_value=lookup("127.0.0.1")
            with self.assertRaisesRegex(ValueError,"private_address"):
                _asset(FIXTURE+"three.css","stylesheet",pool)
            self.assertEqual(first.request.call_count,2)
            dns.return_value=lookup("8.8.8.8")
            _asset(FIXTURE+"new.css","stylesheet",pool)
            first.close.assert_called_once()
            self.assertEqual(connect.call_count,2)
            second=pool.connection
            _asset("https://other.example.org/style.css","stylesheet",pool)
            second.close.assert_called_once()
            third=pool.connection
            browser.close()
            third.close.assert_called_once()
            self.assertIsNone(pool.connection)

    def test_unverified_response_never_reenters_pool(self):
        for length in (1,0):
            pool=_AssetLink()
            conn=Mock()
            res=conn.getresponse.return_value
            res.headers.get.return_value=None
            res.headers.get_content_type.return_value="text/css"
            res.status=200
            res.read.return_value=b""
            res.length=length
            res.will_close=True
            with patch("socket.getaddrinfo",return_value=[(0,0,0,"",("1.1.1.1",443))]), \
                    patch.object(pool,"take",return_value=conn):
                if length:
                    with self.assertRaisesRegex(ValueError,"invalid_asset_length"):
                        _asset(FIXTURE+"a.css","stylesheet",pool)
                else:
                    _asset(FIXTURE+"a.css","stylesheet",pool)
                conn.close.assert_called_once()
                self.assertIsNone(pool.connection)

    def test_rejects_sensitive_inputs(self):
        for text in ("", " ", "123456", "123-456-7890", "sk-example", "otp: 1234", "password",
                     "person@example.org", "인증 코드", "영수증\n확인", "x" * 501):
            self.assertFalse(_safe_text(text), text)
        self.assertTrue(_safe_text("Skydive 공개 문구"))

    def test_direct_window_letterboxing_and_toolbar(self):
        geometry = _viewport(dict(width=1000, height=700, outerWidth=1000, outerHeight=800,
                                  scroll_y=13, scroll_max=50))
        self.assertEqual(geometry["video_rect"], [0.10938, 0.125, 0.78125, 0.875])


@skipUnless(os.environ.get("SKYDIVE_BROWSER_LIVE") == "1", "requires a headed Chrome session")
class InteractiveTests(TestCase):
    def setUp(self):
        self.live = LiveBrowser([SITE, FIXTURE])
        self.addCleanup(self.live.close)
        self.act = self.live.perform

    def test_local_coordinates_index_snapshot_and_isolation(self):
        opened = self.act("open")
        self.assertTrue(opened["ok"], opened)
        self.assertGreater(self.live.process_id(), 1)
        self.assertTrue(self.live.bring_front())
        with ThreadPoolExecutor(max_workers=1) as worker:
            self.assertEqual(worker.submit(self.act, "close").result()["error"], "wrong_thread")
        view = self.act("inspect")
        field = view["elements"][0]
        for x in (True, 1, -0.1, float("nan")):
            reply = self.act("type", "sample", x=x, y=field["y"], snapshot=view["snapshot"])
            self.assertEqual(reply["error"], "invalid_coordinates")
        self.assertEqual(self.act("type", "text", index=1, snapshot=opened["snapshot"])["error"],
                         "stale_snapshot")
        self.assertFalse(self.act("press", x=0.01, y=0.01, snapshot=view["snapshot"])["ok"])
        filled = self.act("type", "테스트 문구", x=field["x"], y=field["y"], snapshot=view["snapshot"])
        self.assertTrue(filled["ok"], filled)
        self.assertNotIn("테스트 문구", json.dumps(filled, ensure_ascii=False))
        self.assertEqual(self.live._page.locator("#note").input_value(), "테스트 문구")
        self.assertFalse(self.act("type", "again", index=1, snapshot=filled["snapshot"])["ok"])
        pressed = self.act("click", index=1, snapshot=filled["snapshot"], agent="gemini-helium-xhigh")
        self.assertEqual(pressed["title"], "Skydive · 입력 확인 완료")
        page = self.live._page
        page.evaluate("localStorage.setItem('marker','test')")
        self.act("open")
        self.assertTrue(page.is_closed())
        self.assertIsNone(self.live._page.evaluate("localStorage.getItem('marker')"))
        self.assertFalse(self.live.read_page()["ok"])
        self.assertFalse(self.act("close")["running"])

    def test_protected_controls_and_mouseover_change_are_blocked(self):
        body = b"""<title>Demo</title><input aria-label="query" name="email">
            <input aria-label="password" type="password"><input aria-label="OTP">
            <form><input aria-label="test"><input type="password"><button>Continue</button></form>
            <input aria-label="phrase" value="existing"><button>PAY</button><button>Delete</button>
            <a href="/sign-in">Continue</a><a download href="/hello">Details</a>
            <a href="https://other.org/">Outside</a><a href="http://127.0.0.1">Internal</a>
            <button id="b" onmouseenter="this.innerText='Delete'" onclick="document.title='wrong'">Read</button>"""
        with patch("skydive.live_browser._fetch", return_value=body):
            view = self.act("open", FIXTURE)
            self.assertEqual([e["label"] for e in view["elements"]], ["Read"])
            self.assertFalse(self.act("press", index=1, snapshot=view["snapshot"])["ok"])
            self.assertEqual(self.live._page.title(), "Demo")

    def test_refresh_retains_local_text_and_button_position_without_echoing_it(self):
        start = self.act("open")
        draft = self.act("type", "테스트 문구", index=1, snapshot=start["snapshot"])
        self.assertTrue(draft["ok"])
        reloaded = self.act("refresh")
        self.assertFalse(reloaded["placement"]["confirmed"])
        checked = self.act("press", index=1, snapshot=reloaded["snapshot"])
        right = next(row for row in checked["elements"] if row["label"] == "오른쪽")
        moved = self.act("click", x=right["x"], y=right["y"], snapshot=checked["snapshot"])
        self.assertEqual(moved["placement"]["horizontal"], "right")
        self.assertEqual(self.act("move_text", "down")["placement"]["vertical"], "bottom")
        reloaded = self.act("refresh")
        self.assertTrue(reloaded["verified"])
        self.assertEqual(reloaded["placement"]["horizontal"], "right")
        self.assertEqual(reloaded["placement"]["vertical"], "bottom")
        self.assertEqual(self.live._page.locator("#phrase").text_content(), "테스트 문구")
        self.assertNotIn("테스트 문구", json.dumps(reloaded, ensure_ascii=False))

    def test_public_refresh_denies_unsaved_input_and_script_rewritten_destination(self):
        with patch("skydive.live_browser._fetch", return_value=b'<input aria-label="query">') as fetch:
            self.assertTrue(self.act("open", FIXTURE)["ok"])
            self.assertTrue(self.act("refresh")["refreshed"])
            page = self.live._page
            page.locator("input").fill("draft")
            self.assertEqual(self.act("refresh")["error"], "unsaved_input")
            self.assertEqual(page.locator("input").input_value(), "draft")
            page.locator("input").clear()
            page.evaluate("history.replaceState(null, '', '/other')")
            self.act("inspect")
            self.assertEqual(self.act("refresh")["error"], "refresh_not_permitted")
            self.assertEqual([c.args for c in fetch.call_args_list], [(FIXTURE,), (FIXTURE,)])

    def test_dynamic_link_can_only_be_followed_on_the_approved_site(self):
        body = b"""<title>Start</title>
          <button onclick="document.getElementById('next').hidden=false">Details</button>
          <a hidden id="next" href="/next">Go to details</a>
          <script>fetch('/unrequested', {method: 'POST'}).catch(()=>{});</script>"""
        with patch("skydive.live_browser._fetch", side_effect=[body, b"<title>Details</title>"]) as fetch:
            view = self.act("open", FIXTURE)
            self.assertEqual([r["label"] for r in view["elements"]], ["Details"])
            changed = self.act("press", index=1, snapshot=view["snapshot"])
            link = changed["elements"][1]
            followed = self.act("click", x=link["x"], y=link["y"], snapshot=changed["snapshot"])
            self.assertEqual(followed["title"], "Details")
            self.assertEqual([c.args[0] for c in fetch.call_args_list], [FIXTURE, FIXTURE + "next"])

    def test_bound_browser_scroll_roundtrip_on_the_front_window(self):
        from skydive import automatic,live_scope
        if not automatic.HOST.exists():
            self.skipTest("requires macOS auto-window")
        browser=LiveBrowser((),auto_navigation=True)
        self.addCleanup(browser.close)
        result=browser.navigate_public(SITE+"about/")
        self.assertTrue(result.get("ok"), result.get("error"))
        self.assertTrue(browser.bring_front())
        window=automatic.current_window()
        self.assertIsNotNone(window)
        self.assertEqual(window.pid,browser.process_id())
        for direction, profile, label in (
            ("down", "gemini-helium-xhigh-2", "Gemini"),
            ("up", "claude-team", "Claude"),
        ):
            self.assertEqual(automatic.current_window(),window)
            event = live_scope.native_action("scroll", window, direction=direction, agent=profile)
            self.assertTrue(event.get("ok"),event.get("error"))
            self.assertEqual(event.get("pointer", {}).get("agent"), label)
            browser._page.wait_for_timeout(300)
            pos=browser._page.evaluate("window.scrollY")
            if direction=="down":
                self.assertGreater(pos,0)
            else:
                self.assertEqual(pos,0)

    def test_public_site_navigation_real_scroll_and_back(self):
        opened = self.act("open", SITE)
        self.assertTrue(opened["ok"], opened)
        about = next(item for item in opened["elements"] if item.get("href") == SITE + "about/")
        detail = self.act("press", index=about["index"], snapshot=opened["snapshot"])
        self.assertEqual(detail.get("url"), about["href"], detail)
        self.assertIn("Python", detail["title"])
        self.assertTrue(self.live.read_page()["ok"])
        self.assertGreater(self.act("scroll", delta=500)["viewport"]["scroll_y"], 0)
        self.assertEqual(self.act("back")["url"], SITE)
