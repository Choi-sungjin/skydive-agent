"""One headed, disposable Chromium window. All Playwright work stays on its owner thread."""
from contextlib import suppress
from hashlib import sha256
from http.client import HTTPSConnection
from ipaddress import ip_address
import json
from pathlib import Path
import re
import secrets
import socket
import ssl
from threading import current_thread
from urllib.parse import urlsplit

from .inbox import LABEL
from .identity import badge, color

HOME = "https://skydive.invalid/"
WORKBENCH = HOME + "workbench"
SEQUENCE = HOME + "sequence"
_LOCAL = {HOME, WORKBENCH, SEQUENCE}
MOVES = ("left", "center", "right", "up", "down")
CHROME = ("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
          "/Applications/Chromium.app/Contents/MacOS/Chromium",
          "/usr/bin/chromium", "/usr/bin/chromium-browser", "/usr/bin/google-chrome-stable")
LIMIT = 2 * 1024 * 1024
DEMO = """<!doctype html><html lang="ko"><meta charset="utf-8">
<title>Skydive · 브라우저 연습</title>
<style>
body {margin:0; background:#eef4fb; color:#13243b; font:17px system-ui; letter-spacing:-.02em;
      display:grid; place-items:center; min-height:100vh}
main {width:min(660px,83vw); padding:26px 4vw 30px; border-radius:24px; background:white;
      border:1px solid #dfe8f2; box-shadow:0 15px 48px #244c7310}
header,strong,footer {display:flex; align-items:center; gap:10px}
strong {font-size:21px; letter-spacing:-.04em}
small {margin-left:auto; color:#176357; font-weight:600}
small:before {content:""; display:inline-block; width:8px; height:8px; margin-right:7px;
              border-radius:50%; background:#139875}
h1 {margin:20px 0 6px; font-size:30px; letter-spacing:-.045em}
p {margin:0; color:#52657d; line-height:1.6}
label {display:block; margin:18px 0 8px; font-size:16px; font-weight:600}
input, button {font:inherit; border-radius:10px; padding:14px 20px}
input {display:block; border:1px solid #abc0d3; width:100%; box-sizing:border-box;}
input:focus {outline:3px solid #dbeafe; border-color:#276fe0}
footer {margin-top:12px; flex-wrap:wrap}
button {background:#056654; color:white; border:0; cursor:pointer; min-width:104px; font-weight:600}
button+button {background:#edf2f7; color:#192c43}
output {margin-left:auto; color:#056654; font-size:15px; font-weight:600}
output:not(:empty):before {content:"✓"; padding-right:7px}
#board {margin-top:18px;display:flex;align-items:center;justify-content:flex-start;
        height:144px;padding:12px;box-sizing:border-box;border-radius:12px;overflow:auto;
        background:radial-gradient(#c9d5e5 1px,transparent 1px) 0 0/15px 15px,#f1f6fc}
#phrase {max-width:100%;box-sizing:border-box;padding:8px 16px;max-height:100%;overflow:auto;
         overflow-wrap:anywhere;white-space:pre-wrap;border-radius:10px;background:#153563;
         color:white;font-size:22px;font-weight:650;line-height:1.35}
#phrase:empty {margin:auto;color:#536581;background:#f1f6fc;font-size:15px;font-weight:500}
#phrase:empty:before {content:"확인한 문구가 여기에 표시됩니다."}
nav {display:flex;gap:6px;flex-wrap:wrap;margin-top:10px}
nav button {min-width:0;padding:10px 14px;font-size:15px;background:#edf2f7;color:#192c43}
nav button:disabled {opacity:.48;cursor:default}
nav button[aria-pressed=true] {color:#184bb8;background:#dce9ff}
nav button[data-move=up] {margin-left:auto}
button:focus-visible {outline:3px solid #85b2ff}
@media (max-height:640px) {
  main {padding-block:14px} h1 {margin-top:10px;font-size:25px}
  label {margin-top:12px} #board {height:124px;margin-top:12px}
}
</style>
<main><header><strong><svg height="34" width="34" viewBox="0 0 34 34" aria-hidden="true">
<rect width="34" height="34" rx="10" fill="#2555da"/>
<path d="M5 11 29 7 16 28 15 17Z" fill="white"/><path d="M15 17 29 7 13 15Z" fill="#92baff"/>
</svg>Skydive</strong><small>로컬 전용</small></header><h1>브라우저 연습</h1>
<p>문구를 입력하고 확인을 누른 뒤 아래 버튼으로 위치를 바꿔 보세요.</p>
<label for="note">연습 문구</label><input id="note" autocomplete="off" maxlength="1000">
<footer><button id="check">확인</button><button id="clear">초기화</button><output id="result"></output></footer>
<section id="board" aria-label="문구 배치"><div id="phrase" aria-live="polite"></div></section>
<nav aria-label="문구 위치">
<button data-move="left">왼쪽</button><button data-move="center">가운데</button>
<button data-move="right">오른쪽</button><button data-move="up">위로</button>
<button data-move="down">아래로</button></nav>
</main><script>
(() => {
const field=document.querySelector('#note'), result=document.querySelector('#result');
const board=document.querySelector('#board'), phrase=document.querySelector('#phrase');
const buttons=document.querySelectorAll('[data-move]');
const defaults={draft:'',checked:false,horizontal:'left',vertical:'middle'};
const key='skydive.board';
let state=JSON.parse(sessionStorage.getItem(key)) || {...defaults};
field.value=state.draft;
function render() {
  const visible=state.checked && Boolean(field.value);
  phrase.textContent=visible ? field.value : '';
  board.style.justifyContent={left:'flex-start',center:'center',right:'flex-end'}[state.horizontal];
  board.style.alignItems={top:'flex-start',middle:'center',bottom:'flex-end'}[state.vertical];
  for(const button of buttons) {
    button.disabled=!visible;
    button.setAttribute('aria-pressed',String(visible && (button.dataset.move===state.horizontal ||
        button.dataset.move===({top:'up',bottom:'down'})[state.vertical])));
  }
  result.textContent=state.checked ? (visible ? '입력 확인 완료' : '버튼 동작 확인 완료') : '';
  document.title='Skydive · '+(result.textContent || '브라우저 연습');
}
function save() {
  state.draft=field.value;
  sessionStorage.setItem(key,JSON.stringify(state));
  render();
}
field.oninput=()=>{ state.checked=false; save() };
document.querySelector('#check').onclick=()=>{state.checked=true; save()};
document.querySelector('#clear').onclick=()=>{
  state={...defaults}; field.value=''; sessionStorage.removeItem(key); render();
};
for (const button of buttons) button.onclick=()=>{
  const move=button.dataset.move;
  if(move==='up' || move==='down') state.vertical=move==='up'?'top':'bottom';
  else state.horizontal=move;
  save();
};
render();
// Only report placement and save status. Never include the field contents.
window.skydivePlacement=()=>({
  horizontal:state.horizontal,vertical:state.vertical,
  confirmed:state.checked && !!field.value, has_text:!!field.value,
  saved:field.value===state.draft && phrase.textContent===(state.checked?field.value:'') &&
    JSON.stringify(JSON.parse(sessionStorage.getItem(key)) || defaults)===JSON.stringify(state)
});
})();
</script></html>"""


# A disposable *local* visual exercise. The random target exists only in the
# page's private closure. No element, URL, accessibility label or title holds
# the answer. The canvas stays legible while its activity bar moves.
_EXERCISE = """<!doctype html><html lang="en"><meta charset="utf-8">
<title>Skydive · Workbench</title>
<style>
body {margin:0; min-height:100vh; background:#edf4fa; color:#14233a; font:17px system-ui;
      display:grid; place-items:center}
main {background:white; width:min(94vw,152vh); border:1px solid #d2e0ec; border-radius:24px;
      box-shadow:0 14px 45px #1535570f; overflow:hidden}
header,footer {display:flex; align-items:center; justify-content:space-between; gap:14px;
               padding:22px 4vw; flex-wrap:wrap}
header {font-size:22px; font-weight:bold; color:#1c3558}
small {font-size:15px; color:#087362}
footer {justify-content:center; padding:26px; background:#f8fbfe}
input, button {font:600 18px system-ui; border:1px solid #bbc9d9; border-radius:12px;
               padding:12px 24px; background:white; color:#182e4d}
input {width:120px; text-align:center; letter-spacing:.25em}
button {cursor:pointer} #verify {background:#085d53; color:white; border-color:transparent}
button:disabled {opacity:.5; cursor:default}
output {font-size:16px; font-weight:600; color:#9b4728}
</style>
<main>
  <header>Skydive · Workbench <small>Local exercise</small></header>
  <div id="display" aria-hidden="true"></div>
  <footer>
    <label for="entry">Entry</label>
    <input id="entry" type="text" autocomplete="off" maxlength="4" inputmode="numeric">
    <button id="verify">Verify</button><button id="reset">Reset</button>
    <output></output>
  </footer>
</main>
<script>
(() => {
  const canvas = document.createElement('canvas');
  canvas.width = 1440; canvas.height = 510; canvas.style.cssText='display:block;width:100%';
  document.getElementById('display').attachShadow({mode:'closed'}).append(canvas);
  const ctx = canvas.getContext('2d');
  const field = document.getElementById('entry'), verify = document.getElementById('verify');
  const reset = document.getElementById('reset'), message = document.querySelector('output');
  const choose = limit => {
    let value;
    do {value = crypto.getRandomValues(new Uint16Array(1))[0]}
    while (value >= Math.floor(65536 / limit) * limit);
    return value % limit;
  };
  const temporal = location.pathname === '/sequence';
  let target, entry = '', verified = false;
  if (temporal) {
    const first = String(10 + choose(90));
    let second;
    do {second = String(10 + choose(90))} while (second === first);
    target = first + second;
    document.querySelector('header small').textContent = 'Local exercise · A then B';
  } else {
    target = String(1000 + choose(9000));
  }
  const draw = t => {
    ctx.fillStyle = '#fff';
    ctx.fillRect(0,0,canvas.width,canvas.height);
    ctx.fillStyle = verified ? '#045547' : '#111723';
    ctx.font = verified ? 'bold 248px Arial' : 'bold 452px Arial';
    ctx.textAlign = 'center';
    const first = Math.floor(t / 1250) % 2 === 0;
    const visible = temporal ? (first ? 'A ' + target.slice(0,2) : 'B ' + target.slice(2)) : target;
    ctx.fillText(verified ? 'VERIFIED' : visible,720,395,1340);
    ctx.fillStyle = verified ? '#047668' : '#2768c7';
    ctx.fillRect((Math.sin(t/650)+1)*600,498,240,10);
    requestAnimationFrame(draw);
  };
  draw(0);
  field.oninput = () => {
    entry = Array.from(field.value, (c,i) => c === '•' ? entry[i] || '' : c).join('');
    field.value = '•'.repeat(entry.length);
  };
  verify.onclick = () => {
    if (verified) return;
    verified = entry === target;
    if (verified) {
      document.title = 'Skydive · Verified';
      target = entry = field.value = message.textContent = '';
      field.disabled = verify.disabled = reset.disabled = true;
    } else {
      document.title = 'Skydive · Try again';
      message.textContent = 'Reset to retry';
    }
  };
  reset.onclick = () => {
    entry = field.value = message.textContent = '';
    document.title = 'Skydive · Workbench';
    field.focus();
  };
})();
</script></html>"""


def public_url(url):
    """Only ordinary public DNS names on HTTPS. Resolve and pin separately at fetch time."""
    if (type(url) is not str or not 0 < len(url) <= 2048 or not url.isascii()
            or not url.isprintable() or " " in url or "\\" in url):
        return False
    try:
        parsed = urlsplit(url)
        host = parsed.hostname or ""
        if (parsed.scheme != "https" or parsed.port not in (443, None)
                or not re.fullmatch(r"[a-z0-9.-]+(?::443)?", parsed.netloc.lower())
                or not re.fullmatch(r"(?:[a-z0-9][a-z0-9-]{0,62}\.)+[a-z]{2,63}", host)
                or host.endswith((".localhost", ".local", ".localdomain", ".internal", ".invalid",
                                  ".home", ".lan", ".test", ".arpa", ".onion"))):
            return False
        return True
    except ValueError:
        return False


def _fetch(url):
    """Use the checked address directly with normal hostname/certificate verification.

    Chromium itself is offline. No cookie, authentication, referrer, redirect, POST
    or browser-selected subrequest gets forwarded by this small document reader.
    """
    if not public_url(url):
        raise ValueError("unsupported URL")
    parsed = urlsplit(url)
    host = parsed.hostname
    answers = socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM)
    addresses = [ip_address(info[4][0]) for info in answers]
    if not addresses or any(not ip.is_global or ip.is_multicast or ip.is_reserved for ip in addresses):
        raise ValueError("private address")
    address = min(addresses, key=lambda ip: ip.version)
    context = ssl.create_default_context()
    with socket.create_connection((str(address), 443), timeout=6) as sock:
        conn = HTTPSConnection(host, timeout=6, context=context)
        conn.sock = context.wrap_socket(sock, server_hostname=host)
        try:
            path = (parsed.path or "/") + ("?" + parsed.query if parsed.query else "")
            conn.request("GET", path, headers={"Accept": "text/html", "Connection": "close"})
            response = conn.getresponse()
            if response.status != 200 or response.headers.get_content_type() != "text/html":
                raise ValueError("unexpected response")
            body = response.read(LIMIT + 1)
            if len(body) > LIMIT:
                raise ValueError("document too large")
            return body
        finally:
            conn.close()


# Inspection returns controls without field contents. The fixed scripts accept
# no client selectors or executable text.
_CONTROLS = r"""() => {
  const result = [], nodes = document.querySelectorAll('button,a[href],input,textarea');
  const clean = s => (s || '').replace(/[\s\p{C}]+/gu,' ').trim().slice(0,96);
  for (let i=0; i<Math.min(nodes.length,512) && result.length<40; i++) {
    const e = nodes[i];
    if (!e.checkVisibility({opacityProperty:true, visibilityProperty:true}) ||
        !e.getClientRects().length || e.matches(':disabled') ||
        e.closest('[hidden],[inert],[aria-hidden=true],[aria-disabled=true]')) continue;
    let role, href = '';
    const label = clean(e.getAttribute('aria-label') || e.labels?.[0]?.innerText ||
                        e.innerText || e.placeholder || e.title);
    if (e.tagName==='A') {
      if (e.hasAttribute('download') || (e.target && e.target!=='_self')) continue;
      role='link'; href=e.href;
    } else if (e.tagName==='BUTTON') {
      if (e.form && e.type!=='button') continue;
      role='button';
    } else {
      const hint = [label,e.name,e.id,e.placeholder,e.autocomplete].join(' ');
      if (!['text','textarea','search'].includes(e.type) || e.readOnly || e.value ||
          e.maxLength===0 || e.matches('[aria-readonly=true]') ||
          e.form?.querySelector('input[type=password]') ||
          !['','off','on'].includes(e.autocomplete) ||
          /pass(word|code)?|secret|credential|token|login|userid|user.name|pin\b|otp|credit|card|비밀번호|암호|인증/i.test(hint))
        continue;
      role='textbox';
    }
    if (label && href.length<=2048) result.push({pos:i,role,label,href});
  }
  return {title:clean(document.title), rows:result};
}"""


# Keep the public reading surface separate from control discovery and the
# private exercises. In particular, do not include any text from form widgets.
_PAGE_TEXT = r"""() => {
  const clean = (s,n) => Array.from(s.replace(/[\s\p{C}]+/gu,' ').trim()).slice(0,n).join('');
  const excluded = 'form,input,textarea,select,button,label,output,script,style,noscript,template,' +
    '[contenteditable],[role=textbox],[role=searchbox],[hidden],[inert],[aria-hidden=true]';
  function visible(root,n) {
    const walker = document.createTreeWalker(root, NodeFilter.SHOW_TEXT);
    let text = '';
    for (let i=0; i<128 && text.length<2*n && walker.nextNode(); i++) {
      const node = walker.currentNode, el = node.parentElement;
      if (el.closest(excluded) ||
          !el.checkVisibility({opacityProperty:true, visibilityProperty:true})) continue;
      const rect = el.getBoundingClientRect();
      if (rect.width<=1 || rect.height<=1 || rect.right<=0 || rect.bottom<=0) continue;
      text += node.data.slice(0,2*n);
    }
    return clean(text,n);
  }
  function collect(selector,n,limit) {
    const result = [], nodes = document.querySelectorAll(selector);
    for (let i=0; i<Math.min(128,nodes.length) && result.length<limit; i++) {
      const node = nodes[i], label = visible(node,n);
      if (!label) continue;
      if (node.tagName==='A') {
        if (node.href.length<=512 && !node.hasAttribute('download'))
          result.push({label, url:node.href});
      } else result.push(label);
    }
    return result;
  }
  return {title:clean(document.title.slice(0,512),160),
          heading:collect('h1',180,1)[0] || collect('h2',180,1)[0] || '',
          paragraphs:collect('p',440,8), links:collect('a[href]',96,40)};
}"""


# This overlay lives in the disposable document only. The name is inert text
# in a shadow root, outside the controls queried above. The only mouse moving
# here is Playwright's virtual pointer, scoped to this page.
_POINTER = """([agent, color]) => {
  const key = Symbol.for('skydive.pointer');
  if (!window[key]) {
    const host = document.createElement('div');
    host.dataset.skydivePointer = '';
    host.setAttribute('aria-hidden','true');
    host.inert = true;
    host.style.cssText = 'all:initial!important;position:fixed!important;top:0!important;left:0!important;' +
      'width:0!important;height:0!important;pointer-events:none!important;z-index:2147483647!important';
    const shadow = host.attachShadow({mode:'open'});
    shadow.innerHTML = `
      <style>
        svg,span {position:absolute; pointer-events:none; user-select:none}
        svg {left:-2px; top:-2px; filter:drop-shadow(0 2px 3px #12264b40)}
        span {left:20px; top:24px; color:#fff; background:#214fdb; white-space:nowrap;
              padding:6px 12px; border-radius:5px 15px 15px 15px; font:650 14px/18px system-ui;
              box-shadow:0 2px 9px #14286330; outline:1.5px solid white;
              max-width:min(300px,70vw); text-overflow:ellipsis; overflow:hidden}
      </style>
      <svg width="28" height="32" viewBox="0 0 28 32">
        <path d="M2 2 25 18 14 19 9 29Z" fill="#2155ea" stroke="white"
              stroke-width="2.3" stroke-linejoin="round"/>
      </svg>
      <span></span>`;
    document.documentElement.append(host);
    const badge = shadow.querySelector('span');
    window[key] = {badge, tracking:false};
    window.addEventListener('mousemove', ({clientX:x, clientY:y}) => {
      if (!window[key].tracking) return;
      host.style.setProperty('transform', 'translate('+x+'px,'+y+'px)', 'important');
      badge.style.left = (x+badge.offsetWidth+28 > innerWidth ? -badge.offsetWidth-8 : 20)+'px';
      badge.style.top = (y+62 > innerHeight ? -38 : 24)+'px';
    }, true);
  }
  window[key].badge.textContent = agent;
  window[key].badge.style.backgroundColor = color;
  window[key].badge.getRootNode().querySelector('path').setAttribute('fill', color);
  window[key].tracking = true;
  return [innerWidth * .56, Math.min(56, innerHeight * .15)];
}"""


# Read a boolean inside the disposable page. Field values never cross this boundary.
_DIRTY = """() => {
  if (document.querySelector('[contenteditable]:not([contenteditable=false])')) return true;
  for (const e of document.querySelectorAll('textarea,input,select')) {
    if(e.tagName==='SELECT') {
      if(e.selectedIndex !== Math.max(0,Array.from(e.options).findIndex(o=>o.defaultSelected))) return true;
    } else if (e.type==='checkbox' || e.type==='radio') {
      if(e.checked!==e.defaultChecked) return true;
    } else if(!['hidden','button','image','submit','reset'].includes(e.type) &&
              (e.value!==e.defaultValue || (e.value && ['text','search','password','textarea'].includes(e.type)))) {
      return true;
    }
  }
  return false;
}"""


class Browser:
    def __init__(self):
        self._owner = self._driver = self._browser = self._page = None
        self._snapshot = ""
        self._view = None
        self._allowed = None
        self._document_url = None
        self._loads = 0

    @property
    def active(self):
        return self._page is not None and not self._page.is_closed()

    def process_id(self) -> int:
        """Only identify the browser launched here. Never search the user's apps."""
        if self._owner is not current_thread() or not self.active:
            return 0
        try:
            session = self._browser.new_browser_cdp_session()
            try:
                processes = session.send("SystemInfo.getProcessInfo")["processInfo"]
                pids = [p["id"] for p in processes if p["type"] == "browser"]
                if len(pids) == 1 and type(pids[0]) is int and pids[0] > 1:
                    return pids[0]
            finally:
                session.detach()
        except Exception:
            pass
        return 0

    def bring_front(self) -> bool:
        if self._owner is not current_thread() or not self.active:
            return False
        try:
            self._page.bring_to_front()
            return self._page.evaluate("document.visibilityState === 'visible'")
        except Exception:
            return False

    def link_to(self, url):
        """Bind an already approved destination to a visible link in the current revision."""
        if self._owner is not current_thread() or not self.active or not self._view or not public_url(url):
            return None
        if not public_url(self._view["url"]) or self._view["url"] == url:
            return None
        for index, row in enumerate(self._view["rows"], 1):
            if row["role"] == "link" and row["href"] == url:
                return dict(index=index, snapshot=self._snapshot)
        return None

    def frame_article(self, direction=None):
        """Move the document viewport without extracting or rewriting article text."""
        if (self._owner is not current_thread() or not self.active
                or not public_url(self._page.url) or direction not in (None, "up", "down")):
            raise ValueError("page_unavailable")
        area = self._page.evaluate("""dir => {
            const h = innerHeight;
            const header = document.querySelector('main h1,article h1,[role=main] h1') ||
                           document.querySelector('h1,main,article,[role=main]');
            if (dir) {
                window.scrollBy({top: (dir==='up' ? -1 : 1) * h * .78,behavior:'instant'});
            } else if (header && header.getBoundingClientRect().top > h * .55) {
                window.scrollBy({top:header.getBoundingClientRect().top - h * .06,behavior:'instant'});
            }
            return {above:scrollY>1, below:scrollY+h<document.documentElement.scrollHeight-1};
        }""", direction)
        self._page.wait_for_timeout(120)
        return area

    def read_page(self) -> dict:
        """Return bounded, untrusted public-page text. Never dispatch its contents."""
        if self._owner is not current_thread() or not self.active or not self._view:
            return {"ok": False, "error": "browser_unavailable"}
        try:
            url = self._page.url
            if not public_url(url) or self._view["url"] != url:
                return {"ok": False, "error": "public_page_required"}
            data = self._page.evaluate(_PAGE_TEXT)
            if self._page.url != url:
                return {"ok": False, "error": "stale_snapshot"}
            links = [link for link in data["links"] if public_url(link["url"])]
            return dict(ok=True, title=data["title"], url=url, heading=data["heading"],
                        paragraphs=data["paragraphs"], links=links[:16])
        except Exception:
            return {"ok": False, "error": "page_unavailable"}

    def _start(self):
        from playwright.sync_api import sync_playwright

        self._owner = current_thread()
        self._driver = sync_playwright().start()
        binary = next((path for path in CHROME if Path(path).is_file()), None)
        self._browser = self._driver.chromium.launch(
            executable_path=binary, headless=False, chromium_sandbox=True,
            args=["--disable-background-networking", "--disable-extensions"])
        context = self._browser.new_context(offline=True, service_workers="block",
                                            accept_downloads=False, no_viewport=True)
        context.route("**/*", self._route)
        page = context.new_page()
        page.set_default_timeout(3000)
        page.set_default_navigation_timeout(12000)
        page.on("popup", lambda popup: popup.close())
        self._page = page

    def _route(self, route):
        req = route.request
        if (not self._page or not req.is_navigation_request() or req.method != "GET"
                or req.frame != self._page.main_frame or self._allowed is None):
            return route.abort()
        approved = self._allowed
        self._allowed = None
        if req.url.split("#")[0] != approved.split("#")[0]:
            return route.abort()
        if req.url in _LOCAL:
            return self._serve_document(route, body=DEMO if req.url == HOME else _EXERCISE)
        try:
            body = _fetch(req.url)
        except Exception:
            return route.abort()
        # Public pages are a static, credential-free reading mode.
        policy = "default-src 'none'; style-src 'unsafe-inline'; form-action 'none'; base-uri 'none'"
        return self._serve_document(route, body=body, headers={"Content-Security-Policy": policy})

    def _serve_document(self, route, **content):
        # Only approved, intercepted main-frame GETs can establish a refresh target.
        url = route.request.url.split("#")[0]
        route.fulfill(content_type="text/html; charset=utf-8", **content)
        self._document_url = url
        self._loads += 1

    def close(self):
        if self._owner and self._owner is not current_thread():
            return
        if self._browser:
            with suppress(Exception):
                self._browser.close()
        if self._driver:
            with suppress(Exception):
                self._driver.stop()
        self._owner = self._driver = self._browser = self._page = None
        self._snapshot = ""
        self._view = self._allowed = None
        self._document_url = None

    def _read(self):
        if self._page.url not in _LOCAL and not public_url(self._page.url):
            raise ValueError("outside the approved browser session")
        view = self._page.evaluate(_CONTROLS)
        view["url"] = self._page.url
        if view["url"] == HOME:
            view["placement"] = self._placement()
        view["rows"] = [r for r in view["rows"] if not r["href"] or public_url(r["href"])]
        return view

    def _reply(self, action, error=None):
        result = dict(ok=not error, app="browser", action=action, running=self.active,
                      snapshot="", elements=[])
        if error:
            result["error"] = error
        elif self.active:
            self._view = self._read()
            payload = json.dumps(self._view, sort_keys=True).encode()
            self._snapshot = sha256(secrets.token_bytes(16) + payload).hexdigest()
            result.update(snapshot=self._snapshot, title=self._view["title"])
            self._add_details(action, result)
            for index, row in enumerate(self._view["rows"], 1):
                verb = "type" if row["role"] == "textbox" else "press"
                result["elements"].append(dict(index=index, role=row["role"], label=row["label"],
                                               actions=[verb]))
        return result

    def _placement(self):
        return self._page.evaluate("window.skydivePlacement()")

    def _add_details(self, action, result):
        if self._view.get("placement"):
            result["placement"] = dict(self._view["placement"])
        if action == "refresh":
            result.update(refreshed=True, verified=True)
        if action == "move_text":
            result["verified"] = True

    def _refresh(self, agent):
        page = self._page
        url = page.url
        if (not self._view or self._view["url"] != url or self._document_url != url.split("#")[0]
                or (url != HOME and not public_url(url))):
            return "refresh_not_permitted"
        placement = self._placement() if url == HOME else None
        dirty = not placement["saved"] if placement is not None else page.evaluate(_DIRTY)
        if dirty:
            return "unsaved_input"
        loads = self._loads
        self._allowed = url
        self._snapshot = ""
        response = page.reload(wait_until="domcontentloaded")
        if (not response or response.status != 200 or self._loads != loads + 1
                or page.url != url or response.request.method != "GET"
                or (placement is not None and self._placement() != placement)):
            return "refresh_unverified"
        self._move(agent)
        return None if page.url == url else "refresh_unverified"

    def _move_text(self, direction, agent):
        if self._page.url != HOME or self._document_url != HOME:
            return "local_page_required"
        if direction not in MOVES:
            return "invalid_direction"
        before = self._placement()
        if not before["confirmed"] or not before["saved"]:
            return "confirm_text_first"
        control = self._page.locator(f'button[data-move="{direction}"]')
        self._move(agent, control)
        if self._page.url != HOME or self._placement() != before:
            return "stale_snapshot"
        control.click()
        if direction in ("up", "down"):
            before["vertical"] = "top" if direction == "up" else "bottom"
        else:
            before["horizontal"] = direction
        if self._placement() != before:
            return "movement_unverified"
        return None

    def _update_page(self, action, text, agent):
        # A transient failure here must not tear down the tab containing the draft.
        try:
            error = self._refresh(agent) if action == "refresh" else self._move_text(text, agent)
            return self._reply(action, error)
        except Exception:
            self._snapshot = ""
            return self._reply(action, "refresh_unverified" if action == "refresh" else "movement_unverified")

    def _navigate(self, url):
        # Use Chromium's canonical spelling for the route (including a trailing slash).
        self._allowed = self._page.evaluate("url => new URL(url).href", url)
        self._page.goto(url, wait_until="domcontentloaded")

    def _move(self, agent, control=None):
        if self._page.url not in _LOCAL and not public_url(self._page.url):
            raise ValueError("outside the approved browser session")
        if control is not None:
            control.scroll_into_view_if_needed()
            box = control.bounding_box()
            if not box:
                raise ValueError("control disappeared")
        x, y = self._page.evaluate(_POINTER, [badge(agent), color(agent)])
        if control is not None:
            x, y = box["x"] + box["width"] / 2, box["y"] + box["height"] / 2
        self._page.mouse.move(x, y, steps=18 if control is not None else 5)
        # Manual mouse movements must not drag the agent's badge around.
        self._page.evaluate("window[Symbol.for('skydive.pointer')].tracking = false")

    def perform(self, action, text="", index=None, snapshot="", agent="worker"):
        return self._perform(action, text, index, snapshot, agent, HOME)

    def open_workbench(self, agent="worker", *, temporal=False):
        """Open a fresh local visual exercise; no target value crosses this API."""
        return self._perform("open", "", None, "", agent, SEQUENCE if temporal else WORKBENCH)

    def _perform(self, action, text, index, snapshot, agent, local_page):
        if self._owner and self._owner is not current_thread():
            return dict(ok=False, app="browser", action=action, running=False, snapshot="",
                        elements=[], error="wrong_thread")
        if type(agent) is not str or not re.fullmatch(LABEL, agent):
            return self._reply("invalid", "invalid_agent")
        if (action not in ("open", "inspect", "press", "type", "back", "close", "refresh", "move_text")
                or type(text) is not str or (text and action not in ("open", "type", "move_text"))
                or (action in ("refresh", "move_text") and (index is not None or snapshot))):
            return self._reply("invalid", "invalid_action")
        try:
            if action == "close":
                self.close()
            elif action == "open":
                if text and not public_url(text):
                    return self._reply(action, "invalid_url")
                if not self.active:
                    self.close()
                    self._start()
                self._navigate(text or local_page)
            elif not self.active:
                return self._reply(action, "browser_closed")
            elif action in ("refresh", "move_text"):
                return self._update_page(action, text, agent)
            elif action == "back":
                history = self._page.context.new_cdp_session(self._page)
                try:
                    data = history.send("Page.getNavigationHistory")
                finally:
                    history.detach()
                pos = data["currentIndex"] - 1
                previous = data["entries"][pos]["url"] if pos >= 0 else ""
                if previous not in _LOCAL and not public_url(previous):
                    return self._reply(action, "no_history")
                self._allowed = previous
                self._page.go_back(wait_until="domcontentloaded")
            elif action in ("press", "type"):
                if (not snapshot or snapshot != self._snapshot or self._read() != self._view):
                    return self._reply(action, "stale_snapshot")
                if type(index) is not int or not 1 <= index <= len(self._view["rows"]):
                    return self._reply(action, "invalid_index")
                row = self._view["rows"][index - 1]
                if (action == "type") != (row["role"] == "textbox"):
                    return self._reply(action, "invalid_action")
                control = self._page.locator("button,a[href],input,textarea").nth(row["pos"])
                if action == "type" and (
                        not 0 < len(text) <= 1000 or not text.isprintable() or not text.strip()
                        or not control.evaluate(
                            "(e,t) => !e.value && (e.maxLength < 0 || e.maxLength >= t.length)", text)):
                    return self._reply(action, "invalid_text")
                self._move(agent, control)
                if self._read() != self._view:
                    return self._reply(action, "stale_snapshot")
                if action == "type":
                    control.fill(text)
                    expected = "•" * len(text) if self._page.url in (WORKBENCH, SEQUENCE) else text
                    if not control.evaluate("(e,t) => e.value === t", expected):
                        return self._reply(action, "input_not_verified")
                else:
                    self._allowed = row["href"] or None
                    control.click()
                    if row["href"] and self._page.url != self._view["url"]:
                        self._move(agent)
            if action in ("open", "inspect", "back"):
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
