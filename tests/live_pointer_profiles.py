"""Opt-in real Chrome rendering and native pointer receipts for every menu route."""
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from skydive.automatic import current_window  # noqa: E402
from skydive.live_browser import LiveBrowser  # noqa: E402
from skydive.live_scope import native_action  # noqa: E402
from skydive.profiles import CATALOG  # noqa: E402
from live_native import gone  # noqa: E402


def run():
    browser = LiveBrowser((), auto_navigation=True)
    pid = None
    try:
        assert browser.navigate_public("https://www.python.org/about/")["ok"]
        pid = browser.process_id()
        assert browser.bring_front()
        window = current_window()
        assert window and window.pid == pid
        for key, choice in CATALOG.items():
            assert current_window() == window
            result = browser.perform("scroll", agent=key, delta=280)
            assert result.get("ok"), result.get("error")
            text, visible = browser._page.evaluate("""() => {
              const badge = window[Symbol.for('skydive.pointer')].badge;
              const r = badge.getBoundingClientRect();
              return [badge.textContent, r.width > 0 && r.height > 0 &&
                r.x >= 0 && r.y >= 0 && r.right <= innerWidth && r.bottom <= innerHeight];
            }""")
            assert text == choice.agent and visible
            assert current_window() == window
            native = native_action("scroll", window, direction="up", agent=key)
            assert native.get("ok") and native["pointer"]["agent"] == choice.agent
            browser._page.wait_for_timeout(240)
            assert browser._page.evaluate("window.scrollY") < result["viewport"]["scroll_y"]
            print(key, "web", text, "native", native["pointer"]["agent"], flush=True)
    finally:
        browser.close()
        if pid:
            assert gone(pid)
    print("PASS", len(CATALOG), "routes, browser exited")


if __name__ == "__main__":
    run()
