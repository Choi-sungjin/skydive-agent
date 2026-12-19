"""Set SKYDIVE_BROWSER_LIVE=1 for headed Chrome, example.com and www.python.org."""
from concurrent.futures import ThreadPoolExecutor
import json
import os
from unittest import TestCase, skipUnless
from unittest.mock import patch

from skydive.browser import Browser, _fetch, public_url


class BrowserPolicyTests(TestCase):
    def test_public_https_only_and_no_client_code(self):
        browser = Browser()
        for url in ("http://example.com", "file:///tmp/page", "javascript:alert(1)",
                    "data:text/html,test", "https://user:pw@example.com", "https://user@example.com",
                    "https://example.com@127.0.0.1", "https://localhost", "https://host.local/",
                    "https://example.com:9000", "https://example.com\\@localhost",
                    "https://example.com\n", "https://example.com/%20 test",
                    "https://127.0.0.1/", "https://0x7f.0.0.1/", "https://[::1]/",
                    "https://192.168.0.1/", "https://169.254.169.254/", "https://2130706433/"):
            with self.subTest(url=url):
                self.assertFalse(public_url(url))
                self.assertEqual(browser.perform("open", url)["error"], "invalid_url")
        self.assertTrue(public_url("https://example.com"))
        self.assertTrue(public_url("https://www.example.com:443/page?id=1"))
        self.assertFalse(browser.perform("evaluate", "document.title")["ok"])
        self.assertEqual(browser.perform("open", agent="<script>")["error"], "invalid_agent")
        self.assertFalse(browser.perform("inspect")["running"])
        self.assertFalse(browser.perform("close")["running"])
        self.assertEqual(browser.process_id(), 0)
        self.assertFalse(browser.bring_front())
        self.assertFalse(browser.read_page()["ok"])
        self.assertFalse(public_url("https://skydive.invalid/sequence"))

    def test_one_private_dns_result_blocks_the_entire_request(self):
        for ip in ("127.0.0.1", "10.0.0.10", "169.254.169.254", "224.0.0.1", "::1", "fc00::1"):
            answers = [(0, 0, 0, "", (ip, 443)), (0, 0, 0, "", ("1.1.1.1", 443))]
            with self.subTest(ip=ip), patch("socket.getaddrinfo", return_value=answers), \
                    patch("socket.create_connection") as connect:
                with self.assertRaises(ValueError):
                    _fetch("https://example.com")
                connect.assert_not_called()


@skipUnless(os.environ.get("SKYDIVE_BROWSER_LIVE") == "1", "Opt in to headed Chrome and public HTTPS")
class BrowserLiveTests(TestCase):
    def setUp(self):
        self.browser = Browser()
        self.addCleanup(self.browser.close)
        self.perform = self.browser.perform

    def assert_pointer(self, agent, selector=None):
        page = self.browser._page
        pointer = page.locator("[data-skydive-pointer]")
        self.assertEqual(pointer.count(), 1)
        self.assertEqual(pointer.evaluate("p => getComputedStyle(p).pointerEvents"), "none")
        self.assertEqual(pointer.evaluate("p => p.shadowRoot.querySelector('span').textContent"), agent)
        if selector:
            self.assertTrue(pointer.evaluate("""(p, selector) => {
                const {x,y} = p.getBoundingClientRect();
                return document.elementFromPoint(x,y) === document.querySelector(selector);
            }""", selector))

    def test_real_buttons_typing_and_https_navigation(self):
        opened = self.perform("open", agent="AtlasCargo")
        self.assertTrue(opened["running"], opened)
        self.assert_pointer("Atlas")
        view = self.perform("inspect")
        self.assert_pointer("worker")
        self.assertRegex(view["snapshot"], "^[0-9a-f]{64}$")
        self.assertEqual(view["elements"][0], dict(index=1, role="textbox", label="연습 문구",
                                                  actions=["type"]))
        with ThreadPoolExecutor(max_workers=1) as pool:
            self.assertEqual(pool.submit(self.perform, "close").result()["error"], "wrong_thread")
        self.assertEqual(self.perform("type", "연습", 1, opened["snapshot"])["error"], "stale_snapshot")
        for index in (None, True, -1, 0, 4):
            self.assertFalse(self.perform("press", index=index, snapshot=view["snapshot"])["ok"])
        self.assertFalse(self.perform("type", "a\nb", 1, view["snapshot"])["ok"])
        self.assertFalse(self.perform("type", "입력", 2, view["snapshot"])["ok"])
        text = "브라우저 테스트 <b>문구</b>"
        self.browser._page.evaluate("""() => {
            window.moves = new Set();
            window.addEventListener('mousemove', e => window.moves.add(e.clientY));
        }""")
        filled = self.perform("type", text, 1, view["snapshot"], agent="작성자-1")
        self.assertTrue(filled["ok"], filled)
        self.assertGreater(self.browser._page.evaluate("window.moves.size"), 5)
        self.assert_pointer("작성자", "#note")
        self.assertNotIn("작성자-1", json.dumps(filled, ensure_ascii=False))
        self.assertNotIn(text, json.dumps(filled, ensure_ascii=False))
        self.assertEqual(self.browser._page.locator("#note").input_value(), text)
        self.assertEqual([row["label"] for row in filled["elements"]], ["확인", "초기화"])
        self.assertFalse(self.perform("type", "다시", 1, filled["snapshot"])["ok"])
        checked = self.perform("press", index=1, snapshot=filled["snapshot"], agent="AtlasCargo")
        self.assertEqual(checked["title"], "Skydive · 입력 확인 완료")
        self.assert_pointer("Atlas", "#check")
        self.browser._page.mouse.move(2, 2)
        self.assert_pointer("Atlas", "#check")
        cleared = self.perform("press", index=2, snapshot=checked["snapshot"])
        self.assertEqual(cleared["elements"], view["elements"])
        external = self.perform("open", "https://example.com")
        self.assertEqual(external.get("title"), "Example Domain", external)
        self.assert_pointer("worker")
        page = self.browser.read_page()
        self.assertEqual(page["title"], "Example Domain")
        self.assertEqual(page["url"], "https://example.com/")
        self.assertEqual(self.perform("back")["title"], opened["title"])
        self.assert_pointer("worker")
        self.assertFalse(self.browser.read_page()["ok"])
        self.assertTrue(self.perform("open", "https://www.python.org/")["ok"])
        public = self.browser.read_page()
        self.assertTrue(public["ok"])
        self.assertIn("Python", public["title"])
        self.assertTrue(public["paragraphs"] and public["links"])
        self.assertTrue(all(public_url(link["url"]) for link in public["links"]))
        self.assertFalse(self.perform("close")["running"])
        self.assertFalse(self.perform("inspect")["ok"])

    def test_move_text_preserves_draft_and_verified_layout_across_refresh(self):
        text = "오후 회의 <b>공지</b>"
        start = self.perform("open")
        self.assertEqual(self.perform("move_text", "right")["error"], "confirm_text_first")
        typed = self.perform("type", text, 1, start["snapshot"])
        draft = self.perform("refresh")
        page = self.browser._page
        self.assertTrue(draft["refreshed"] and draft["verified"])
        self.assertNotEqual(typed["snapshot"], draft["snapshot"])
        self.assertEqual(page.locator("#note").input_value(), text)
        self.assertFalse(draft["placement"]["confirmed"])
        self.assertFalse(self.perform("press", index=1, snapshot=typed["snapshot"])["ok"])
        self.perform("press", index=1, snapshot=draft["snapshot"])
        phrase = page.locator("#phrase")
        self.assertEqual(phrase.text_content(), text)
        self.assertEqual(phrase.locator("b").count(), 0)
        left = phrase.bounding_box()
        self.assertEqual(self.perform("move_text", "top")["error"], "invalid_direction")
        self.assertTrue(self.perform("move_text", "center")["verified"])
        center = phrase.bounding_box()
        self.perform("move_text", "right")
        right = phrase.bounding_box()
        self.assertLess(left["x"], center["x"])
        self.assertLess(center["x"], right["x"])
        moved = self.perform("move_text", "up")
        self.assertLess(phrase.bounding_box()["y"], right["y"])
        refreshed = self.perform("refresh")
        self.assertEqual(refreshed["placement"], moved["placement"])
        self.assertEqual(phrase.text_content(), text)
        self.assertNotIn(text, json.dumps(refreshed, ensure_ascii=False))
        self.assertEqual(page.evaluate("performance.getEntriesByType('navigation')[0].type"), "reload")
        self.perform("press", index=2, snapshot=refreshed["snapshot"])
        reset = self.perform("refresh")
        self.assertFalse(reset["placement"]["has_text"])
        self.assertEqual(page.locator("#note").input_value(), "")
        self.assertEqual(phrase.text_content(), "")

    def test_public_refresh_gets_only_the_current_page_and_blocks_dirty_fields(self):
        url = "https://example.org/report"
        with patch("skydive.browser._fetch", side_effect=[
                b"<title>Old</title>", b'<title>New</title><input aria-label="query">']) as fetch:
            self.assertTrue(self.perform("open", url)["ok"])
            self.assertFalse(self.perform("refresh", "https://example.org/elsewhere")["ok"])
            self.assertEqual(self.perform("move_text", "up")["error"], "local_page_required")
            current = self.perform("refresh")
            self.assertEqual(current["title"], "New")
            self.assertTrue(self.perform("type", "sample", 1, current["snapshot"])["ok"])
            self.assertEqual(self.perform("refresh")["error"], "unsaved_input")
            self.assertEqual(self.browser._page.locator("input").input_value(), "sample")
            self.assertEqual([c.args for c in fetch.call_args_list], [(url,), (url,)])

    def test_isolated_visual_exercises_allow_reset_without_publishing_target(self):
        # Only a live video observer can provide a correct answer. Exercise
        # failure and retry with a nonnumeric string. Never inspect the canvas.
        with patch("skydive.browser._fetch") as fetch:
            pid = None
            for temporal in (False, True):
                opened = self.browser.open_workbench("tester", temporal=temporal)
                self.assertEqual(opened["title"], "Skydive · Workbench")
                self.assertEqual([r["label"] for r in opened["elements"]], ["Entry", "Verify", "Reset"])
                self.assertTrue(self.browser.bring_front())
                if pid is None:
                    pid = self.browser.process_id()
                    self.assertGreater(pid, 1)
                    self.assertNotEqual(pid, os.getpid())
                self.assertEqual(self.browser.process_id(), pid)
                self.assertFalse(self.browser.read_page()["ok"])
                view = self.perform("inspect")
                self.assertEqual(view["elements"], opened["elements"])
                typed = self.perform("type", "test", 1, view["snapshot"])
                self.assertEqual([r["label"] for r in typed["elements"]], ["Verify", "Reset"])
                wrong = self.perform("press", index=1, snapshot=typed["snapshot"])
                self.assertEqual(wrong["title"], "Skydive · Try again")
                reset = self.perform("press", index=2, snapshot=wrong["snapshot"])
                self.assertEqual(reset["elements"], opened["elements"])
                self.assertEqual(reset["title"], opened["title"])
            fetch.assert_not_called()
        with ThreadPoolExecutor(max_workers=1) as pool:
            self.assertEqual(pool.submit(self.browser.process_id).result(), 0)
            self.assertFalse(pool.submit(self.browser.bring_front).result())
        self.perform("close")
        self.assertEqual(self.browser.process_id(), 0)

    def test_public_readout_is_bounded_and_omits_forms_and_hidden_content(self):
        html = """<title>Public report</title><h1>Daily update</h1>
            <p>This is <strong>visible</strong>.<span hidden>private</span></p>
            <p style="opacity:0">private</p><p contenteditable>private</p>
            <form><p>private</p><input type="password" value="private"></form>
            <p><textarea>private</textarea></p>
            <a href="https://127.0.0.1/">private</a>
            <a href="https://www.python.org/">Python</a>
            """ + ("<p>" + "x"*500 + "</p>") * 30
        with patch("skydive.browser._fetch", return_value=html.encode()):
            opened = self.perform("open", "https://example.com")
            self.assertTrue(opened["ok"])
            data = self.browser.read_page()
            self.assertTrue(data["ok"])
            self.assertEqual(data["heading"], "Daily update")
            self.assertEqual(data["paragraphs"][0], "This is visible.")
            self.assertEqual(len(data["paragraphs"]), 8)
            self.assertTrue(all(len(p) <= 440 for p in data["paragraphs"]))
            self.assertEqual(data["links"], [{"label": "Python", "url": "https://www.python.org/"}])
            self.assertNotIn("private", json.dumps(data))

    def test_direct_article_scroll_bypasses_a_long_navigation_header(self):
        page = b'<title>Report</title><nav style="height:1800px">Links</nav><h1>Actual body</h1><p style="height:2000px">Words</p>'
        with patch("skydive.browser._fetch", return_value=page):
            self.assertTrue(self.perform("open", "https://example.com/")["ok"])
            self.assertTrue(self.browser.frame_article()["above"])
            self.assertTrue(self.browser._page.evaluate("document.querySelector('h1').getBoundingClientRect().top < 130"))
            start = self.browser._page.evaluate("scrollY")
            self.browser.frame_article("down")
            self.assertGreater(self.browser._page.evaluate("scrollY"), start)
            self.browser.frame_article("up")
            self.assertAlmostEqual(self.browser._page.evaluate("scrollY"), start, delta=2)

    def test_sensitive_hidden_and_changed_controls_are_excluded(self):
        html = """<title>Test</title><script>document.title='not trusted'</script>
          <input aria-label="비밀번호" type="text"><input aria-label="Name" type="password">
          <input aria-label="OTP" autocomplete="one-time-code">
          <input aria-label="File" type="file"><input aria-label="readonly" readonly>
          <input aria-label="occupied" value="keep"><textarea aria-label="safe"></textarea>
          <a href="http://localhost/">Private</a><button hidden>Hidden</button>
          <button disabled>Disabled</button><a href="https://example.com/details">Details</a>
          """
        with patch("skydive.browser._fetch", return_value=html.encode()):
            initial = self.perform("open", "https://example.com")
            self.assertEqual(initial.get("title"), "Test", initial)
            self.assertEqual([row["label"] for row in initial["elements"]], ["safe", "Details"])
            self.browser._page.locator("textarea").fill("user edit")
            race = self.perform("type", "overwrite", 1, initial["snapshot"])
            self.assertEqual(race["error"], "stale_snapshot")
            self.assertEqual(self.browser._page.locator("textarea").input_value(), "user edit")
            view = self.perform("inspect")
            linked = self.perform("press", index=1, snapshot=view["snapshot"])
            self.assertTrue(linked["ok"], linked)
            self.assertEqual(self.browser._page.url, "https://example.com/details")
