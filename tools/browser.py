"""Browser control through Playwright: ORBIT's own visible Chrome window with a persistent profile.

Reading, scrolling and opening links run automatically. Actions visible on the user's accounts
(like, subscribe, comment, buy, ...) and typing outside search boxes require approval.
Typing into password fields is never allowed.
"""
from __future__ import annotations

import asyncio
import logging
import re
from pathlib import Path
from typing import Any, Literal
from urllib.parse import urlparse

from pydantic import BaseModel, Field

from tools.base import Decision, PermissionRequest, Risk, Tool, ToolContext, ToolResult

log = logging.getLogger(__name__)

SENSITIVE = re.compile(
    r"\b(like|dislike|subscribe|unsubscribe|join|buy|purchase|order|pay|checkout|donate|delete|remove|post|"
    r"publish|send|submit|comment|reply|share|follow|unfollow|sign out|log ?out|report|block|confirm|accept|"
    r"save|add to cart|install|download|upload|rate|vote)\b", re.IGNORECASE)
VIDEO_HREF = re.compile(r"(/watch\?v=|youtu\.be/|/shorts/[\w-]+|vimeo\.com/\d+)", re.IGNORECASE)
ALLOWED_KEYS = {"Enter", "Escape", "Tab", "Space", "ArrowUp", "ArrowDown", "ArrowLeft", "ArrowRight", "PageUp",
                "PageDown", "Home", "End", "Backspace", "k", "j", "l", "m", "f", "c", "t", "i", "n", "p", "0", "1",
                "2", "3", "4", "5", "6", "7", "8", "9", "Shift+N", "Shift+P", "Shift+>", "Shift+<"}

COLLECT_JS = r"""
(maxItems) => {
  document.querySelectorAll('[data-orbit-id]').forEach(e => e.removeAttribute('data-orbit-id'));
  const sel = 'a[href], button, input:not([type=hidden]), textarea, select, [role=button], [role=link], [role=tab],'
            + '[role=menuitem], [role=checkbox], [role=switch], [role=option], [contenteditable=true], summary';
  const vh = window.innerHeight;
  const items = [];
  const seen = new Map();
  for (const el of document.querySelectorAll(sel)) {
    const r = el.getBoundingClientRect();
    if (r.width < 4 || r.height < 4) continue;
    if (r.bottom < -vh * 0.5 || r.top > vh * 3) continue;
    const st = getComputedStyle(el);
    if (st.visibility === 'hidden' || st.display === 'none' || Number(st.opacity) === 0) continue;
    let text = (el.getAttribute('aria-label') || el.getAttribute('title') || el.innerText || el.value ||
                el.getAttribute('placeholder') || el.getAttribute('alt') || '').replace(/\s+/g, ' ').trim();
    if (!text) { const img = el.querySelector('img[alt]'); if (img) text = img.alt.trim(); }
    if (!text) continue;
    const href = el.href ? String(el.href) : '';
    const key = href ? 'h:' + href : null;
    if (key && seen.has(key)) {           // thumbnail + title linking to the same video: keep the longer label
      const prev = seen.get(key);
      if (text.length > prev.text.length) prev.text = text.slice(0, 100);
      continue;
    }
    const item = {
      el, tag: el.tagName.toLowerCase(), role: el.getAttribute('role') || '', type: (el.type || '').toLowerCase(),
      text: text.slice(0, 100), href: href.slice(0, 140), inView: r.top < vh && r.bottom > 0,
      pressed: el.getAttribute('aria-pressed') || '', top: r.top,
      search: /search|query|^q$/i.test((el.name || '') + ' ' + (el.id || '') + ' ' + (el.getAttribute('aria-label') || '')
              + ' ' + (el.getAttribute('placeholder') || '')) || el.type === 'search' || el.getAttribute('role') === 'searchbox',
    };
    items.push(item);
    if (key) seen.set(key, item);
  }
  items.sort((a, b) => (b.inView - a.inView) || (a.top - b.top));
  const out = [];
  for (const it of items.slice(0, maxItems)) {
    const id = out.length + 1;
    it.el.setAttribute('data-orbit-id', String(id));
    delete it.el; out.push({ id, ...it });
  }
  const main = document.querySelector('main, #content, [role=main]') || document.body;
  const heads = [...document.querySelectorAll('h1, h2')].map(h => h.innerText.trim()).filter(Boolean).slice(0, 6);
  const video = document.querySelector('video');
  return {
    items: out, total: items.length, headings: heads,
    text: (main.innerText || '').replace(/\n{2,}/g, '\n').slice(0, 900),
    scroll: Math.round(100 * window.scrollY / Math.max(1, document.body.scrollHeight - vh)),
    video: video ? { paused: video.paused, time: Math.round(video.currentTime), duration: Math.round(video.duration || 0),
                     muted: video.muted } : null,
  };
}
"""


class BrowserSession:
    """One persistent, visible browser context shared by all browser tools."""

    def __init__(self, profile_dir: Path, headless: bool = False) -> None:
        self.profile_dir = profile_dir
        self.headless = headless
        self._pw = None
        self._ctx = None
        self._page = None
        self._lock = asyncio.Lock()
        self.last_items: list[dict] = []

    async def _start(self) -> None:
        try:
            from playwright.async_api import async_playwright
        except ImportError as exc:
            raise RuntimeError("Browser control needs Playwright: pip install playwright") from exc
        self.profile_dir.mkdir(parents=True, exist_ok=True)
        self._pw = await async_playwright().start()
        opts: dict[str, Any] = dict(
            user_data_dir=str(self.profile_dir), headless=self.headless, no_viewport=True,
            args=["--start-maximized", "--disable-blink-features=AutomationControlled",
                  "--autoplay-policy=no-user-gesture-required"],
            ignore_default_args=["--enable-automation"],
        )
        errors = []
        for channel in ("chrome", "msedge", None):
            try:
                kwargs = dict(opts, channel=channel) if channel else opts
                self._ctx = await self._pw.chromium.launch_persistent_context(**kwargs)
                break
            except Exception as exc:  # try the next installed browser
                errors.append(f"{channel or 'bundled chromium'}: {str(exc).splitlines()[0]}")
        if self._ctx is None:
            await self._pw.stop()
            self._pw = None
            raise RuntimeError("Could not start a browser. Close any ORBIT browser window and retry. " + "; ".join(errors))
        self._ctx.on("page", self._on_page)
        self._ctx.on("close", lambda *_: self._reset())
        self._page = self._ctx.pages[0] if self._ctx.pages else await self._ctx.new_page()

    def _on_page(self, page) -> None:
        self._page = page

    def _reset(self) -> None:
        self._ctx = None
        self._page = None
        self.last_items = []

    async def page(self):
        async with self._lock:
            if self._ctx is None:
                if self._pw is not None:
                    try:
                        await self._pw.stop()
                    except Exception:
                        pass
                    self._pw = None
                await self._start()
            if self._page is None or self._page.is_closed():
                open_pages = [p for p in self._ctx.pages if not p.is_closed()]
                self._page = open_pages[-1] if open_pages else await self._ctx.new_page()
            return self._page

    @property
    def active(self) -> bool:
        return self._ctx is not None

    async def snapshot(self, max_items: int = 35) -> dict:
        page = await self.page()
        data = await page.evaluate(COLLECT_JS, max_items)
        data["title"] = await page.title()
        data["url"] = page.url
        self.last_items = data["items"]
        return data

    async def settle(self, page) -> None:
        try:
            await page.wait_for_load_state("domcontentloaded", timeout=8000)
        except Exception:
            pass
        await asyncio.sleep(1.0)

    async def close(self) -> None:
        try:
            if self._ctx is not None:
                await self._ctx.close()
        finally:
            if self._pw is not None:
                await self._pw.stop()
            self._pw = None
            self._reset()


def format_snapshot(data: dict, max_items: int = 35) -> str:
    lines = [f"Page: {data.get('title') or '(untitled)'}", f"URL: {data.get('url')}",
             f"Scrolled: {data.get('scroll', 0)}%"]
    v = data.get("video")
    if v:
        dur = f"{v['duration']}s" if v["duration"] else "live/unknown length"
        lines.append(f"Video player: {'PAUSED' if v['paused'] else 'PLAYING'} at {v['time']}s of {dur}"
                     f"{' (muted)' if v['muted'] else ''}")
    else:
        lines.append("Video player: none on this page")
    if data.get("headings"):
        lines.append("Headings: " + " | ".join(data["headings"]))
    lines.append(f"Interactive elements (use the number with browser_click / browser_type; "
                 f"{data.get('total', 0)} found, showing {min(max_items, len(data['items']))}):")
    for it in data["items"][:max_items]:
        kind = "video" if VIDEO_HREF.search(it.get("href", "")) else (
            "input" if it["tag"] in ("input", "textarea") else "link" if it["tag"] == "a" else "button")
        extra = " [search box]" if it.get("search") and kind == "input" else ""
        extra += f" [pressed={it['pressed']}]" if it.get("pressed") else ""
        extra += "" if it.get("inView") else " (below)"
        lines.append(f"  [{it['id']}] {kind}: {it['text']}{extra}")
    if data.get("text"):
        lines.append("Visible text (excerpt):\n" + data["text"][:350])
    return "\n".join(lines)


def _host(url: str) -> str:
    return urlparse(url).hostname or ""


def _session(ctx: ToolContext) -> BrowserSession:
    session = ctx.extra.get("browser")
    if session is None:
        raise RuntimeError("Browser session unavailable.")
    return session


def _find(session: BrowserSession, element_id: int | None, text: str | None) -> dict | None:
    if element_id is not None:
        return next((i for i in session.last_items if i["id"] == element_id), None)
    if text:
        t = text.lower().strip()
        exact = [i for i in session.last_items if i["text"].lower() == t]
        partial = [i for i in session.last_items if t in i["text"].lower()]
        return (exact or partial or [None])[0]
    return None


async def _after_action(session: BrowserSession, note: str) -> ToolResult:
    page = await session.page()
    await session.settle(page)
    for _ in range(10):  # give a just-opened video up to ~5s to start, so the reported state is real
        try:
            state = await page.evaluate("(() => { const v = document.querySelector('video');"
                                        " return v ? !v.paused : null; })()")
        except Exception:
            break
        if state is None or state:
            break
        await asyncio.sleep(0.5)
    data = await session.snapshot()
    return ToolResult(ok=True, output=f"{note}\n\n{format_snapshot(data)}", data={"url": data["url"]})


class _BrowserTool(Tool):
    risk = Risk.EXECUTE

    async def authorize(self, args, ctx) -> Decision:
        return Decision.allow()


# ------------------------------------------------------------------- tools

class BrowserOpenArgs(BaseModel):
    url: str = Field(..., description="Website address, e.g. 'youtube.com' or "
                                      "'https://www.youtube.com/results?search_query=lofi'.")


class BrowserOpenTool(_BrowserTool):
    name = "browser_open"
    description = ("Open a website in ORBIT's controllable browser window (visible to the user) and return the page "
                   "with numbered interactive elements. Use this for any website the user wants to use, read or "
                   "interact with (YouTube, search, articles), then browser_click / browser_scroll / browser_type.")
    Args = BrowserOpenArgs

    def label(self, args: BrowserOpenArgs) -> str:
        return f"Opening {_host(self._norm(args.url)) or args.url}"

    @staticmethod
    def _norm(url: str) -> str:
        url = url.strip()
        if re.match(r"^(localhost|127\.0\.0\.1|[\w-]+(\.[\w-]+)+):\d+", url, re.IGNORECASE):
            return "http://" + url
        return url if re.match(r"^[a-z][a-z0-9+.-]*:", url, re.IGNORECASE) else "https://" + url

    async def authorize(self, args: BrowserOpenArgs, ctx: ToolContext) -> Decision:
        url = self._norm(args.url)
        parsed = urlparse(url)
        if parsed.scheme not in ("http", "https") or not parsed.hostname:
            return Decision.deny("Only http(s) websites can be opened.")
        return Decision.allow()

    async def run(self, args: BrowserOpenArgs, ctx: ToolContext) -> ToolResult:
        session = _session(ctx)
        page = await session.page()
        await page.goto(self._norm(args.url), wait_until="domcontentloaded", timeout=30000)
        await page.bring_to_front()
        return await _after_action(session, f"Opened {page.url}")


class BrowserReadArgs(BaseModel):
    pass


class BrowserReadTool(_BrowserTool):
    name = "browser_read_page"
    description = ("Read the current page in ORBIT's browser: title, URL, video player state, and a fresh numbered "
                   "list of clickable elements. Call it again whenever element numbers may be out of date.")
    Args = BrowserReadArgs
    risk = Risk.READ

    def label(self, args) -> str:
        return "Reading the page"

    async def run(self, args, ctx: ToolContext) -> ToolResult:
        session = _session(ctx)
        if not session.active:
            return ToolResult.fail("The browser is not open. Use browser_open first.")
        data = await session.snapshot()
        return ToolResult(ok=True, output=format_snapshot(data), data={"url": data["url"]})


class BrowserClickArgs(BaseModel):
    element_id: int | None = Field(None, description="Number of the element from the latest page listing.")
    text: str | None = Field(None, description="Alternatively, the visible text of the element to click.")


class BrowserClickTool(_BrowserTool):
    name = "browser_click"
    description = ("Click an element on the current page by its number (preferred) or visible text, e.g. a video "
                   "title to play it. Likes, subscribes, comments, purchases and similar account actions ask the "
                   "user for approval first.")
    Args = BrowserClickArgs

    def label(self, args: BrowserClickArgs) -> str:
        return f"Clicking {'#' + str(args.element_id) if args.element_id is not None else repr(args.text)}"

    async def authorize(self, args: BrowserClickArgs, ctx: ToolContext) -> Decision:
        session = _session(ctx)
        if args.element_id is None and not args.text:
            return Decision.deny("Give element_id or text.")
        if not session.active or not session.last_items:
            return Decision.deny("No page has been read yet. Use browser_open or browser_read_page first.")
        item = _find(session, args.element_id, args.text)
        if item is None:
            return Decision.deny("That element is not in the latest page listing. Call browser_read_page and use a "
                                 "current number.")
        if VIDEO_HREF.search(item.get("href", "")) or not SENSITIVE.search(item["text"]):
            return Decision.allow()
        page = await session.page()
        host = _host(page.url)
        grant = f"browser_account:{host}"
        if ctx.state.has_grant(grant):
            return Decision.allow()
        return Decision.ask(PermissionRequest(
            tool=self.name, action=f"Click “{item['text']}” on {host}", risk=self.risk,
            resources=[page.url], grant_key=grant,
            reason="This button may change something on your account that other people can see "
                   "(for example like, subscribe, comment, share or buy)."))

    async def run(self, args: BrowserClickArgs, ctx: ToolContext) -> ToolResult:
        session = _session(ctx)
        item = _find(session, args.element_id, args.text)
        if item is None:
            return ToolResult.fail("Element not found; read the page again.")
        page = await session.page()
        locator = page.locator(f'[data-orbit-id="{item["id"]}"]').first
        try:
            await locator.scroll_into_view_if_needed(timeout=5000)
            await locator.click(timeout=8000)
        except Exception as exc:
            return ToolResult.fail(f"Could not click “{item['text']}”: {str(exc).splitlines()[0]}. "
                                   "The page may have changed; read it again.")
        return await _after_action(session, f"Clicked “{item['text']}”.")


class BrowserTypeArgs(BaseModel):
    element_id: int = Field(..., description="Number of the input field from the latest page listing.")
    text: str = Field(..., max_length=2000)
    submit: bool = Field(True, description="Press Enter after typing (e.g. to run a search).")


class BrowserTypeTool(_BrowserTool):
    name = "browser_type"
    description = ("Type text into an input on the current page (e.g. the YouTube search box) and optionally press "
                   "Enter. Search boxes run directly; other fields ask the user first; password fields are refused.")
    Args = BrowserTypeArgs

    def label(self, args: BrowserTypeArgs) -> str:
        return f"Typing “{args.text[:40]}”"

    async def authorize(self, args: BrowserTypeArgs, ctx: ToolContext) -> Decision:
        session = _session(ctx)
        item = _find(session, args.element_id, None) if session.active else None
        if item is None:
            return Decision.deny("That input is not in the latest page listing. Call browser_read_page first.")
        if item.get("type") == "password" or "password" in item["text"].lower():
            return Decision.deny("ORBIT never types into password fields. Please enter passwords yourself.")
        if item.get("search"):
            return Decision.allow()
        page = await session.page()
        grant = f"browser_type:{_host(page.url)}"
        if ctx.state.has_grant(grant):
            return Decision.allow()
        return Decision.ask(PermissionRequest(
            tool=self.name, action=f"Type into “{item['text']}” on {_host(page.url)}", risk=self.risk,
            resources=[page.url], command=args.text, grant_key=grant,
            reason="Text typed into this field may be submitted or posted."))

    async def run(self, args: BrowserTypeArgs, ctx: ToolContext) -> ToolResult:
        session = _session(ctx)
        item = _find(session, args.element_id, None)
        page = await session.page()
        locator = page.locator(f'[data-orbit-id="{item["id"]}"]').first  # type: ignore[index]
        try:
            await locator.click(timeout=5000)
            await locator.fill(args.text, timeout=5000)
            if args.submit:
                await locator.press("Enter")
        except Exception as exc:
            return ToolResult.fail(f"Could not type into the field: {str(exc).splitlines()[0]}")
        return await _after_action(session, f"Typed “{args.text}”" + (" and pressed Enter." if args.submit else "."))


class BrowserScrollArgs(BaseModel):
    direction: Literal["down", "up", "top", "bottom"] = "down"
    amount: Literal["page", "half"] = "page"


class BrowserScrollTool(_BrowserTool):
    name = "browser_scroll"
    description = "Scroll the current page down/up by a page or half a page, or jump to the top/bottom."
    Args = BrowserScrollArgs
    risk = Risk.READ

    def label(self, args: BrowserScrollArgs) -> str:
        return f"Scrolling {args.direction}"

    async def run(self, args: BrowserScrollArgs, ctx: ToolContext) -> ToolResult:
        session = _session(ctx)
        if not session.active:
            return ToolResult.fail("The browser is not open. Use browser_open first.")
        page = await session.page()
        if args.direction == "top":
            await page.evaluate("window.scrollTo({top: 0, behavior: 'smooth'})")
        elif args.direction == "bottom":
            await page.evaluate("window.scrollTo({top: document.body.scrollHeight, behavior: 'smooth'})")
        else:
            factor = (0.85 if args.amount == "page" else 0.45) * (1 if args.direction == "down" else -1)
            await page.evaluate(f"window.scrollBy({{top: window.innerHeight * {factor}, behavior: 'smooth'}})")
        await asyncio.sleep(1.2)  # let lazy-loaded content appear
        data = await session.snapshot()
        return ToolResult(ok=True, output=f"Scrolled {args.direction}.\n\n{format_snapshot(data)}")


class BrowserKeyArgs(BaseModel):
    key: str = Field(..., description="Key to press, e.g. 'k' (YouTube play/pause), 'f' (fullscreen), 'm' (mute), "
                                      "'Shift+N' (next video), 'ArrowRight', 'Space', 'Escape'.")


class BrowserKeyTool(_BrowserTool):
    name = "browser_press_key"
    description = ("Press a keyboard key in ORBIT's browser, e.g. YouTube shortcuts: k = play/pause, m = mute, "
                   "f = fullscreen, Shift+N = next video, ArrowRight = skip 5s.")
    Args = BrowserKeyArgs

    def label(self, args: BrowserKeyArgs) -> str:
        return f"Pressing {args.key}"

    async def authorize(self, args: BrowserKeyArgs, ctx: ToolContext) -> Decision:
        if args.key not in ALLOWED_KEYS:
            return Decision.deny(f"Key '{args.key}' is not allowed. Allowed: {', '.join(sorted(ALLOWED_KEYS))}")
        return Decision.allow()

    async def run(self, args: BrowserKeyArgs, ctx: ToolContext) -> ToolResult:
        session = _session(ctx)
        if not session.active:
            return ToolResult.fail("The browser is not open. Use browser_open first.")
        page = await session.page()
        key = "Space" if args.key == "Space" else args.key
        if await page.evaluate("document.activeElement && ['INPUT','TEXTAREA'].includes(document.activeElement.tagName)"):
            await page.evaluate("document.activeElement.blur()")
        await page.keyboard.press(key)
        await asyncio.sleep(0.6)
        data = await session.snapshot()
        return ToolResult(ok=True, output=f"Pressed {args.key}.\n\n{format_snapshot(data, max_items=15)}")


class BrowserBackArgs(BaseModel):
    pass


class BrowserBackTool(_BrowserTool):
    name = "browser_back"
    description = "Go back to the previous page in ORBIT's browser."
    Args = BrowserBackArgs
    risk = Risk.READ

    def label(self, args) -> str:
        return "Going back"

    async def run(self, args, ctx: ToolContext) -> ToolResult:
        session = _session(ctx)
        if not session.active:
            return ToolResult.fail("The browser is not open.")
        page = await session.page()
        await page.go_back(wait_until="domcontentloaded", timeout=15000)
        return await _after_action(session, "Went back.")


BROWSER_TOOLS: list[type[Tool]] = [BrowserOpenTool, BrowserReadTool, BrowserClickTool, BrowserTypeTool,
                                   BrowserScrollTool, BrowserKeyTool, BrowserBackTool]
