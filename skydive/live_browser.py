"""Interactive, disposable browser. Only a checked HTTPS reader can reach the network."""
from contextlib import suppress
from html.parser import HTMLParser
from http.client import HTTPSConnection
from ipaddress import ip_address
from pathlib import Path
import re
import secrets
import socket
import ssl
from threading import current_thread
from time import monotonic
from unicodedata import normalize
from urllib.parse import unquote, urljoin, urlsplit

from .browser import Browser, CHROME, DEMO, HOME, LIMIT, _POINTER, _fetch, public_url
from .identity import badge, color
from .inbox import LABEL

ACTIONS = ("open", "inspect", "scroll", "press", "click", "type", "back", "close", "refresh", "move_text")
_RISK = re.compile(
    r"sign[ -]?(in|out|up)|log[ -]?(in|out|on)|pass(word|code)|credential|secret|token|api[ _-]?key|"
    r"account|authenticat|authorize|register|subscribe|unsubscribe|donat|pay(ment|pal)?\b|checkout|"
    r"purchase|buy|cart|billing|credit|card|wallet|transfer|transaction|order now|submit|send|"
    r"remove|delete|erase|destroy|download|upload|install|invite|publish|post comment|accept all|"
    r"로그인|로그아웃|가입|계정|비밀|암호|인증|결제|카드|구매|주문|송금|후원|기부|삭제|전송|등록|동의|다운로드",
    re.I)
_PRIVATE = re.compile(
    r"\b(otp|ssn|pin|cvv|cvc|totp|password|bearer|username)\b|"
    r"one[ -]?time|user[ _-]?(id|name)|e[ -]?mail|otp(code|input)|phone|verification|"
    r"\b(sk-|ghp_|gho_|xox[bpa]-)|"
    r"@[a-z0-9.-]+\.[a-z]{2,}|(?:\d[ -]?){6,}|[a-z0-9_-]{30,}|"
    r"주민번호|전화번호|이메일|연락처|보안코드", re.I)
_FILE = re.compile(r"\.(?:zip|tar|gz|pkg|dmg|exe|msi|pdf|csv|bin|iso|deb|rpm)(?:[?#]|$)", re.I)
_ASSET_TYPES = {
    "stylesheet": {"text/css"},
    "script": {"application/javascript", "text/javascript", "application/x-javascript"},
    "image": {"image/jpeg", "image/png", "image/svg+xml", "image/gif", "image/webp", "image/avif"},
}
_POLICY = ("default-src 'none'; sandbox allow-same-origin allow-scripts; "
           "script-src 'self' 'unsafe-inline'; img-src 'self' data:; style-src 'self' 'unsafe-inline'; "
           "base-uri 'none'; form-action 'none'; frame-ancestors 'none'; connect-src 'none'")


def _risky(s):
    return bool(_RISK.search(normalize("NFKC", unquote(unquote(s))).replace("_", "-")))


def _safe_url(url):
    return public_url(url) and not _risky(url) and not _FILE.search(unquote(url))


def _same_host(url, base):
    return public_url(url) and urlsplit(url).hostname == urlsplit(base).hostname


def _safe_text(text):
    return (type(text) is str and 0 < len(text) <= 500 and text.isprintable()
            and bool(text.strip()) and not _PRIVATE.search(normalize("NFKC", text)) and not _risky(text))


class _Resources(HTMLParser):
    """Only declared same-host static assets. No requests generated from interactive input."""
    def __init__(self, url):
        super().__init__()
        self.url = url
        self.assets = {}

    def handle_starttag(self, tag, attrs):
        if len(self.assets) >= 36 or tag not in ("link", "script", "img"):
            return
        values = dict(attrs)
        if tag == "link" and (values.get("rel") or "").lower() != "stylesheet":
            return
        src = values.get("href" if tag == "link" else "src")
        if not src:
            return
        url = urljoin(self.url, src).split("#")[0]
        if _same_host(url, self.url) and not _risky(url):
            self.assets[url] = {"link": "stylesheet", "script": "script", "img": "image"}[tag]


def _asset(url, kind):
    # Pin the TLS connection to a validated address, just like browser._fetch.
    if kind not in _ASSET_TYPES or not public_url(url):
        raise ValueError("invalid_asset")
    parts = urlsplit(url)
    answers = socket.getaddrinfo(parts.hostname, 443, type=socket.SOCK_STREAM)
    addresses = [ip_address(r[4][0]) for r in answers]
    if not addresses or any(not a.is_global or a.is_multicast or a.is_reserved for a in addresses):
        raise ValueError("private_address")
    address = min(addresses, key=lambda a: a.version)
    with socket.create_connection((str(address), 443), timeout=3) as sock:
        conn = HTTPSConnection(parts.hostname, timeout=3)
        conn.sock = ssl.create_default_context().wrap_socket(sock, server_hostname=parts.hostname)
        try:
            path = (parts.path or "/") + ("?" + parts.query if parts.query else "")
            conn.request("GET", path, headers={"Connection": "close"})
            res = conn.getresponse()
            mime = res.headers.get_content_type()
            if res.status != 200 or mime not in _ASSET_TYPES[kind] or res.headers.get("Content-Disposition"):
                raise ValueError("invalid_asset")
            body = res.read(LIMIT + 1)
            if len(body) > LIMIT:
                raise ValueError("large_asset")
            return body, mime
        finally:
            conn.close()


# Keep the hit test and the final activation in one synchronous browser task.
# All parameters, including typed text, are data arguments to this fixed function.
_SCAN = r"""arg => {
 const width = innerWidth, height = innerHeight;
 const clean = s => String(s||'').replace(/[\s\p{C}]+/gu,' ').trim().slice(0,120);
 const controls = 'a[href],button,input,textarea,[role=button],summary';
 const nodes = document.querySelectorAll(controls), rows = [];
 const hit = (x,y) => document.elementFromPoint(x,y)?.closest(controls);
 for(let i=0; i<Math.min(1500,nodes.length) && rows.length<160; ++i) {
   const el=nodes[i];
   if(el.matches(':disabled,[readonly],[aria-readonly=true]') ||
      el.closest('[inert],[hidden],[aria-hidden=true],[aria-disabled=true],[contenteditable]') ||
      !el.checkVisibility({opacityProperty:true,visibilityProperty:true})) continue;
   const b=el.getBoundingClientRect();
   const left=Math.max(0,b.left), top=Math.max(0,b.top),
         right=Math.min(width,b.right), bottom=Math.min(height,b.bottom);
   if(right-left<4 || bottom-top<4) continue;
   const x=(left+right)/2,y=(top+bottom)/2;
   if(hit(x,y)!==el) continue;
   let role='button', href='';
   const label=clean(el.getAttribute('aria-label') || el.labels?.[0]?.innerText ||
                     el.innerText || el.placeholder || el.title || el.querySelector('img')?.alt);
   if(!label) continue;
   if(el.tagName==='A') {
     if(el.hasAttribute('download') || el.hasAttribute('ping') ||
        (el.target && el.target!=='_self')) continue;
     role='link'; href=el.href;
   } else if(el.tagName==='INPUT' || el.tagName==='TEXTAREA') {
     if(!['search','text','textarea'].includes(el.type) || el.value || el.maxLength===0 ||
        !['','off','on'].includes(el.autocomplete) ||
        el.matches('[aria-autocomplete=list]') ||
        el.form?.querySelector('input[type=password],input[autocomplete=one-time-code]')) continue;
     role='textbox';
   } else if(el.form || el.closest('form') || el.hasAttribute('formaction')) continue;
   const row = {pos:i, role,label,href,
     hint:[el.name,el.id,el.title,el.placeholder,el.autocomplete,
           el.getAttribute('aria-label'),el.form?.getAttribute('action')].join(' ').slice(0,500),
     x:Math.round(x),y:Math.round(y)};
   if(arg?.point && hit(...arg.point)===el && !arg.target) return i;
   if(arg?.target?.pos===i) {
     if(JSON.stringify(row)!==JSON.stringify(arg.target) || hit(...arg.point)!==el) return false;
     if(arg.type) {
       if(role!=='textbox' || el.value || (el.maxLength>=0 && arg.text.length>el.maxLength)) return false;
       el.focus({preventScroll:true});
       if(document.activeElement!==el || el.value || !el.isConnected ||
          !['search','text','textarea'].includes(el.type)) return false;
       el.value=arg.text;
       el.dispatchEvent(new Event('input',{bubbles:true}));
       el.dispatchEvent(new Event('change',{bubbles:true}));
       return el.isConnected && el.value===arg.text;
     }
     if(role==='link') return true;
     el.click();
     return true;
   }
   rows.push(row);
 }
 if(arg?.point) return false;
 return {title:clean(document.title),rows,width,height,outerWidth,outerHeight,
         scroll_y:Math.round(scrollY),scroll_max:Math.max(0,document.documentElement.scrollHeight-height)};
}"""


def _viewport(view):
    # DirectVideo fits the entire window inside a 16:10 video, including the toolbar.
    w, h = view["width"], view["height"]
    ow, oh = max(w, view["outerWidth"]), max(h, view["outerHeight"])
    scale = min(1024 / ow, 640 / oh)
    rect = [(1024 - w * scale) / 2048, ((640 - oh * scale) / 2 + (oh - h) * scale) / 640,
            w * scale / 1024, h * scale / 640]
    return dict(width=w, height=h, scroll_y=view["scroll_y"], scroll_max=view["scroll_max"],
                video_rect=[round(x, 5) for x in rect])


class LiveBrowser(Browser):
    """A separate Chrome process, disposable contexts, and no native keyboard or mouse events."""
    def __init__(self, approved_urls=()):
        super().__init__()
        if not isinstance(approved_urls, (tuple, list)) or not all(_safe_url(u) for u in approved_urls):
            raise ValueError("invalid_url")
        self._seeds = tuple(approved_urls)
        self._history = []
        self._assets = {}
        self._budget = 0
        self._until = 0
        self._site = None

    def _start(self):
        from playwright.sync_api import sync_playwright

        self._owner = current_thread()
        self._driver = sync_playwright().start()
        binary = next((path for path in CHROME if Path(path).is_file()), None)
        self._browser = self._driver.chromium.launch(
            executable_path=binary, headless=False, chromium_sandbox=True,
            args=["--disable-background-networking", "--disable-extensions",
                  "--host-resolver-rules=MAP * ~NOTFOUND", "--disable-sync",
                  "--force-webrtc-ip-handling-policy=disable_non_proxied_udp"])

    def _new_context(self, url):
        if self._page:
            self._page.context.close()
        self._site = url
        self._view = None
        self._document_url = None
        self._snapshot = ""
        self._assets.clear()
        context = self._browser.new_context(offline=True, service_workers="block", accept_downloads=False,
                                            no_viewport=True, permissions=[])
        context.route("**/*", self._route)
        context.route_web_socket("**/*", lambda ws: ws.close())
        self._page = context.new_page()
        self._page.set_default_timeout(3000)
        self._page.set_default_navigation_timeout(16000)
        self._page.on("popup", lambda p: p.close())
        self._page.on("dialog", lambda dialog: dialog.dismiss())
        self._page.on("download", lambda download: download.cancel())

    def _route(self, route):
        req = route.request
        try:
            if req.method != "GET" or req.frame != self._page.main_frame:
                return route.abort()
            if req.is_navigation_request():
                if not self._allowed or req.url.split("#")[0] != self._allowed.split("#")[0]:
                    return route.abort()
                self._allowed = None
                self._assets.clear()
                if req.url == HOME:
                    body = DEMO.encode()
                elif _same_host(req.url, self._site) and _safe_url(req.url):
                    body = _fetch(req.url)
                    resources = _Resources(req.url)
                    resources.feed(body.decode("utf-8", errors="replace"))
                    self._assets = resources.assets
                    self._budget = 12 * 1024 * 1024
                    self._until = monotonic() + 9
                else:
                    return route.abort()
                return self._serve_document(route, body=body,
                    headers={"Content-Security-Policy": _POLICY, "Referrer-Policy": "no-referrer",
                             "X-Content-Type-Options": "nosniff"})
            if (req.resource_type not in _ASSET_TYPES or self._assets.pop(req.url, None) != req.resource_type
                    or self._budget <= 0 or monotonic() > self._until):
                return route.abort()
            body, mime = _asset(req.url, req.resource_type)
            self._budget -= len(body)
            if self._budget < 0:
                return route.abort()
            return route.fulfill(body=body, content_type=mime)
        except Exception:
            with suppress(Exception):
                route.abort()

    def close(self):
        if self._owner and self._owner is not current_thread():
            return
        super().close()
        self._history.clear()
        self._assets.clear()
        self._site = None

    def _read(self):
        url = self._page.url
        if url != HOME and not (_safe_url(url) and _same_host(url, self._site)):
            raise ValueError("outside_scope")
        view = self._page.evaluate(_SCAN, None)
        view["url"] = url
        if url == HOME:
            view["placement"] = self._placement()
        safe = []
        for row in view["rows"]:
            hint = row["label"] + " " + row["hint"]
            if _risky(hint) or _PRIVATE.search(hint):
                continue
            if row["role"] == "link" and not (_safe_url(row["href"]) and _same_host(row["href"], url)):
                continue
            safe.append(row)
        view["rows"] = safe
        return view

    def _reply(self, action, error=None):
        reply = dict(ok=not error, app="browser", action=action, running=self.active, elements=[])
        if error:
            return dict(reply, error=error)
        if not self.active:
            return reply
        view = self._read()
        self._view = view
        self._snapshot = secrets.token_hex(32)
        reply.update(url=view["url"], title=view["title"], snapshot=self._snapshot, viewport=_viewport(view))
        self._add_details(action, reply)
        for i, row in enumerate(view["rows"], 1):
            entry = dict(index=i, label=row["label"], role=row["role"],
                         x=row["x"] / view["width"], y=row["y"] / view["height"],
                         actions=["type" if row["role"] == "textbox" else "press"])
            if row["href"]:
                entry["href"] = row["href"]
            reply["elements"].append(entry)
        return reply

    def read_page(self):
        if self._site == HOME:
            return dict(ok=False, error="public_page_required")
        data = super().read_page()
        if data.get("ok"):
            data["links"] = [x for x in data["links"] if _same_host(x["url"], self._site)
                             and _safe_url(x["url"]) and not _risky(x["label"])]
        return data

    def _visit(self, url, agent, *, fresh=False):
        if not self._browser:
            self._start()
        if fresh or not self.active or not _same_host(url, self._site):
            self._new_context(url)
        self._navigate(url)
        self._page.wait_for_timeout(200)
        self._move(agent)

    def _activate(self, verb, text, index, snapshot, agent, x, y):
        if not snapshot or snapshot != self._snapshot or not self._view or self._read() != self._view:
            return "stale_snapshot"
        view = self._view
        rows = view["rows"]
        if index is not None:
            if x is not None or y is not None or type(index) is not int or not 1 <= index <= len(rows):
                return "invalid_index"
            row = rows[index-1]
            point = [row["x"], row["y"]]
        else:
            if not all(type(v) in (int, float) and 0 <= v < 1 for v in (x, y)):
                return "invalid_coordinates"
            point = [x * view["width"], y * view["height"]]
            pos = self._page.evaluate(_SCAN, {"point": point})
            row = next((r for r in rows if type(pos) is int and r["pos"] == pos), None)
            if row is None:
                return "unsafe_target"
        if (verb == "type") != (row["role"] == "textbox"):
            return "invalid_action"
        if verb == "type" and not _safe_text(text):
            return "invalid_text"
        self._page.evaluate(_POINTER, [badge(agent), color(agent)])
        self._page.mouse.move(*point, steps=12)
        self._page.evaluate("window[Symbol.for('skydive.pointer')].tracking = false")
        if self._read() != view:
            return "stale_snapshot"
        self._snapshot = ""
        activated = self._page.evaluate(_SCAN, dict(point=point, target=row, type=verb == "type", text=text))
        if activated is not True:
            return "control_changed"
        if row["role"] == "link":
            # Never dispatch arbitrary link-side handlers or browser-selected targets.
            self._visit(row["href"], agent)
            self._history.append(row["href"])
        else:
            self._page.wait_for_timeout(150)
        return None

    def perform(self, action, text="", index=None, snapshot="", agent="worker", *, x=None, y=None, delta=None):
        if self._owner and self._owner is not current_thread():
            return dict(ok=False, error="wrong_thread", app="browser")
        if type(agent) is not str or not re.fullmatch(LABEL, agent):
            return self._reply("invalid", "invalid_agent")
        target = action in ("press", "click", "type")
        if (action not in ACTIONS or type(text) is not str or (text and action not in ("open", "type", "move_text"))
                or (action in ("refresh", "move_text") and snapshot)
                or (not target and any(v is not None for v in (index, x, y)))
                or (action != "scroll" and delta is not None)):
            return self._reply("invalid", "invalid_action")
        try:
            if action == "close":
                self.close()
            elif action == "open":
                if text and text not in self._seeds:
                    return self._reply(action, "url_not_approved")
                self._visit(text or HOME, agent, fresh=True)
                # A page may alter address-bar state. Only replay approved destinations.
                self._history = [text or HOME]
            elif not self.active:
                return self._reply(action, "browser_closed")
            elif action in ("refresh", "move_text"):
                return self._update_page(action, text, agent)
            elif target:
                error = self._activate(action, text, index, snapshot, agent, x, y)
                if error:
                    return self._reply(action, error)
            elif action == "scroll":
                if type(delta) is not int or not 0 < abs(delta) <= 2500:
                    return self._reply(action, "invalid_scroll")
                self._move(agent)
                self._page.evaluate("dy => window.scrollBy({top:dy, behavior:'instant'})", delta)
                self._page.wait_for_timeout(170)
            elif action == "back":
                if len(self._history) < 2:
                    return self._reply(action, "no_history")
                self._visit(self._history[-2], agent)
                self._history.pop()
            elif action == "inspect":
                self._move(agent)
            return self._reply(action)
        except ImportError:
            self.close()
            return self._reply(action, "playwright_required")
        except Exception:
            self.close()
            return self._reply(action, "browser_unavailable")
        finally:
            self._allowed = None
