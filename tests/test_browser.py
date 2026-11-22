"""Drives a real (headless) browser against a local test page."""
import http.server
import threading

import pytest

from tools.browser import (
    BrowserClickTool, BrowserKeyTool, BrowserOpenTool, BrowserReadTool, BrowserScrollTool, BrowserSession, BrowserTypeTool,
)

PAGE = """<!doctype html><html><head><title>Test Tube</title></head><body>
<h1>Recommended</h1>
<input id="search" name="search_query" placeholder="Search">
<input type="password" aria-label="Password">
<input id="comment" aria-label="Add a comment">
<a href="/watch?v=aaa"><img alt="thumb"></a><a href="/watch?v=aaa">First video title</a>
<a href="/watch?v=bbb">Second video title</a>
<button id="like" aria-pressed="false" aria-label="Like this video"
        onclick="this.setAttribute('aria-pressed', this.getAttribute('aria-pressed') === 'true' ? 'false' : 'true')">Like</button>
<div style="height:3000px"></div><a href="/watch?v=zzz">Far away video</a>
<div id="log"></div>
<script>document.addEventListener('keydown', e => document.getElementById('log').innerText = 'key:' + e.key);</script>
</body></html>"""

WATCH = "<!doctype html><title>Watching {v}</title><h1>Now playing {v}</h1>"


class Handler(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        body = (WATCH.format(v=self.path.split("=")[-1]) if self.path.startswith("/watch") else PAGE).encode()
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *a):
        pass


@pytest.fixture(scope="module")
def server():
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{srv.server_address[1]}"
    srv.shutdown()


@pytest.fixture
async def bctx(ctx, tmp_path):
    session = BrowserSession(tmp_path / "profile", headless=True)
    ctx.extra["browser"] = session
    yield ctx
    await session.close()


async def call(tool, ctx, **kw):
    args = tool.Args(**kw)
    d = await tool.authorize(args, ctx)
    return d, (await tool.run(args, ctx) if d.kind == "allow" else None)


def ids_for(session, text):
    return [i["id"] for i in session.last_items if text in i["text"]]


async def test_open_lists_elements_and_click_video(bctx, server):
    d, r = await call(BrowserOpenTool(), bctx, url=server)
    assert r.ok and "Test Tube" in r.output and "video: First video title" in r.output
    session = bctx.extra["browser"]
    assert len([i for i in session.last_items if "watch?v=aaa" in i["href"]]) == 1  # thumbnail + title deduped
    first = ids_for(session, "First video title")[0]
    d, r = await call(BrowserClickTool(), bctx, element_id=first)
    assert d.kind == "allow" and "Watching aaa" in r.output
    d, r = await call(BrowserClickTool(), bctx, text="nonexistent thing")
    assert d.kind == "deny"


async def test_like_requires_approval_and_toggles(bctx, server):
    await call(BrowserOpenTool(), bctx, url=server)
    session = bctx.extra["browser"]
    tool = BrowserClickTool()
    args = tool.Args(element_id=ids_for(session, "Like")[0])
    d = await tool.authorize(args, bctx)
    assert d.kind == "ask" and d.request.grant_key.startswith("browser_account:")
    r = await tool.run(args, bctx)
    assert "pressed=true" in r.output


async def test_typing_rules(bctx, server):
    await call(BrowserOpenTool(), bctx, url=server)
    session = bctx.extra["browser"]
    tool = BrowserTypeTool()
    search = next(i["id"] for i in session.last_items if i.get("search"))
    d, r = await call(tool, bctx, element_id=search, text="lofi", submit=False)
    assert d.kind == "allow" and r.ok
    pw = next(i["id"] for i in session.last_items if i.get("type") == "password")
    assert (await tool.authorize(tool.Args(element_id=pw, text="x"), bctx)).kind == "deny"
    comment = ids_for(session, "Add a comment")[0]
    assert (await tool.authorize(tool.Args(element_id=comment, text="hi"), bctx)).kind == "ask"


async def test_scroll_and_keys(bctx, server):
    await call(BrowserOpenTool(), bctx, url=server)
    d, r = await call(BrowserScrollTool(), bctx, direction="bottom")
    assert "Far away video" in r.output and "Scrolled:" in r.output
    d, r = await call(BrowserKeyTool(), bctx, key="k")
    assert r.ok
    assert (await BrowserKeyTool().authorize(BrowserKeyTool.Args(key="Control+W"), bctx)).kind == "deny"
    d, r = await call(BrowserReadTool(), bctx)
    assert "key:k" in r.output


async def test_only_http_urls(bctx):
    assert (await BrowserOpenTool().authorize(BrowserOpenTool.Args(url="file:///C:/Windows/win.ini"), bctx)).kind == "deny"
