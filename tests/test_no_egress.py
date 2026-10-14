"""Zero egress (SPEC §10, §13): pages and static assets reference no external resources,
and a request cycle never opens a non-loopback connection."""

from __future__ import annotations

import ipaddress
import re
import socket
from html.parser import HTMLParser
from pathlib import Path

import pytest

from tests.sample_data import SOURCE_URL, populate

STATIC_DIR = Path(__file__).resolve().parent.parent / "robeward" / "static"

# Attributes that make the browser load something (or navigate on its own).
URL_ATTRS = {"src", "href", "srcset", "action", "formaction", "poster", "data", "background",
             "manifest", "icon", "ping", "xlink:href", "hx-get", "hx-post", "hx-put",
             "hx-patch", "hx-delete", "data-pdf-url"}
CSS_URL_RE = re.compile(r"""url\(\s*['"]?([^'")\s]+)|@import\s+['"]([^'"]+)""", re.I)
LOCAL_SCHEMES = ("data:", "blob:", "#", "about:blank", "javascript:void(0)")


OWN_ORIGIN = "http://testserver/"  # the TestClient's base URL (url_for emits absolute URLs)


def is_external(url: str) -> bool:
    url = url.strip()
    if not url or url.startswith(LOCAL_SCHEMES) or url.startswith(OWN_ORIGIN):
        return False
    return url.startswith("//") or re.match(r"^[a-z][a-z0-9+.-]*:", url, re.I) is not None


def srcset_urls(value: str) -> list[str]:
    return [part.strip().split()[0] for part in value.split(",") if part.strip()]


class ResourceScanner(HTMLParser):
    """Collects external URLs in loading positions; user source links are allowed when
    they carry rel="noreferrer noopener"."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.external: list[str] = []
        self.source_links: list[str] = []
        self._in_style = False

    def handle_starttag(self, tag, attrs):
        attrs_d = {k: v or "" for k, v in attrs}
        if tag == "style":
            self._in_style = True
        for name, value in attrs_d.items():
            if name == "style":
                self._css(value, f"<{tag} style>")
            if name not in URL_ATTRS:
                continue
            urls = srcset_urls(value) if name == "srcset" else [value]
            for url in urls:
                if not is_external(url):
                    continue
                rel = set(attrs_d.get("rel", "").split())
                if tag == "a" and name == "href" and {"noreferrer", "noopener"} <= rel:
                    self.source_links.append(url)
                else:
                    self.external.append(f"<{tag} {name}={url!r}>")

    def handle_endtag(self, tag):
        if tag == "style":
            self._in_style = False

    def handle_data(self, data):
        if self._in_style:
            self._css(data, "<style>")

    def _css(self, css: str, where: str):
        for m in CSS_URL_RE.finditer(css):
            url = m.group(1) or m.group(2)
            if is_external(url):
                self.external.append(f"{where} {url!r}")


@pytest.fixture
def sample(conn, config, tmp_path):
    return populate(conn, config, tmp_path)


def test_scanner_catches_external_resources():
    s = ResourceScanner()
    s.feed('<img src="https://cdn.example/x.png"><link href="//fonts.example/css">'
           '<div style="background:url(http://x.example/a.png)"></div>'
           '<style>@import "https://x.example/s.css";</style>'
           '<img srcset="/a.webp 1x, https://x.example/b.webp 2x">'
           '<a href="https://example.com/p" rel="noreferrer noopener">src</a>'
           '<a href="https://example.com/q">bad</a>'
           '<img src="/static/x.svg"><a href="#top">top</a><img src="data:image/png;base64,">')
    assert len(s.external) == 6
    assert s.source_links == ["https://example.com/p"]


def test_pages_have_no_external_resources(client, sample):
    for url in sample.pages():
        resp = client.get(url)
        assert resp.status_code == 200, url
        scanner = ResourceScanner()
        scanner.feed(resp.text)
        assert scanner.external == [], url
        assert set(scanner.source_links) <= {SOURCE_URL}, url
    # The user's source link is shown, as a plain link.
    scanner = ResourceScanner()
    scanner.feed(client.get(f"/patterns/{sample.ella}").text)
    assert scanner.source_links == [SOURCE_URL]


def test_htmx_partials_have_no_external_resources(client, sample):
    for url in ("/", "/?q=ella", f"/?fit=1&m_{sample.bust}=92"):
        resp = client.get(url, headers={"HX-Request": "true"})
        assert resp.status_code == 200
        scanner = ResourceScanner()
        scanner.feed(resp.text)
        assert scanner.external == [], url


# --- static files ------------------------------------------------------------------------

JS_LOAD_RE = re.compile(
    r"""(?:import\s*\(?\s*|from\s+|fetch\s*\(\s*|importScripts\s*\(\s*|new\s+(?:Worker|"""
    r"""WebSocket|EventSource)\s*\(\s*|\.src\s*=\s*|\bsrc\s*:\s*|\bhref\s*=\s*)"""
    r"""['"`]((?:https?:|wss?:)?//[^'"`]+)""")


def static_files():
    for path in sorted(STATIC_DIR.rglob("*")):
        rel = path.relative_to(STATIC_DIR)
        if not path.is_file() or rel.parts[0] == "projector":
            continue  # the projector build has its own offline audit (build_projector.py)
        if path.suffix.lower() not in (".js", ".mjs", ".css", ".html", ".svg"):
            continue  # license texts, maps, images, fonts
        yield path, rel


def test_static_files_load_nothing_external():
    problems = []
    checked = 0
    for path, rel in static_files():
        checked += 1
        text = path.read_text(encoding="utf-8", errors="replace")
        if path.suffix in (".css", ".svg", ".html"):
            for m in CSS_URL_RE.finditer(text):
                url = m.group(1) or m.group(2)
                if is_external(url) and not url.startswith("http://www.w3.org/"):
                    problems.append(f"{rel}: {url}")
        if path.suffix in (".html", ".svg"):
            scanner = ResourceScanner()
            scanner.feed(text)
            problems += [f"{rel}: {e}" for e in scanner.external
                         if "http://www.w3.org/" not in e]
        if path.suffix in (".js", ".mjs"):
            problems += [f"{rel}: {m.group(1)}" for m in JS_LOAD_RE.finditer(text)]
    assert checked > 5
    assert problems == []


def test_own_code_has_no_external_urls():
    """Our own JS/CSS (not vendored) contains no external URLs at all."""
    problems = []
    for path, rel in static_files():
        if rel.parts[0] == "vendor":
            continue
        text = path.read_text(encoding="utf-8")
        for m in re.finditer(r"(?:https?:)?//[a-z0-9.-]+\.[a-z]{2,}[^\s'\")]*", text, re.I):
            if not m.group(0).startswith("http://www.w3.org/"):
                problems.append(f"{rel}: {m.group(0)}")
    assert problems == []


# --- sockets -------------------------------------------------------------------------------

@pytest.fixture
def no_network(monkeypatch):
    """Make connections to anything but loopback fail."""
    attempts = []
    real_connect = socket.socket.connect
    real_connect_ex = socket.socket.connect_ex

    def is_loopback(address) -> bool:
        host = address[0] if isinstance(address, tuple) else None
        if host is None:  # AF_UNIX
            return True
        if host == "localhost":
            return True
        try:
            return ipaddress.ip_address(host.split("%")[0]).is_loopback
        except ValueError:
            return False

    def guarded_connect(self, address):
        if not is_loopback(address):
            attempts.append(address)
            raise OSError(f"network access blocked in tests: {address!r}")
        return real_connect(self, address)

    def guarded_connect_ex(self, address):
        if not is_loopback(address):
            attempts.append(address)
            raise OSError(f"network access blocked in tests: {address!r}")
        return real_connect_ex(self, address)

    def guarded_getaddrinfo(host, *args, **kwargs):
        if host not in (None, "localhost", "testserver") and not _is_ip_loopback(host):
            attempts.append(host)
            raise socket.gaierror(f"name resolution blocked in tests: {host!r}")
        return real_getaddrinfo(host, *args, **kwargs)

    real_getaddrinfo = socket.getaddrinfo
    monkeypatch.setattr(socket.socket, "connect", guarded_connect)
    monkeypatch.setattr(socket.socket, "connect_ex", guarded_connect_ex)
    monkeypatch.setattr(socket, "getaddrinfo", guarded_getaddrinfo)
    return attempts


def _is_ip_loopback(host) -> bool:
    try:
        return ipaddress.ip_address(str(host)).is_loopback
    except ValueError:
        return False


def test_guard_blocks_external_connections(no_network):
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        with pytest.raises(OSError):
            s.connect(("192.0.2.1", 80))
    finally:
        s.close()
    assert no_network == [("192.0.2.1", 80)]


def test_request_cycle_makes_no_outbound_connections(no_network, config, conn, tmp_path):
    """Startup, every page, thumbnails, covers, PDFs and a form save, with the network
    blocked: nothing tries to connect anywhere."""
    from fastapi.testclient import TestClient

    from robeward.web.app import create_app

    sample = populate(conn, config, tmp_path)
    with TestClient(create_app(config), base_url="http://testserver") as client:
        for url in [*sample.pages(), f"/files/{sample.ella_file}/pages/1.webp?w=160",
                    f"/patterns/{sample.ella}/cover.webp", f"/files/{sample.ella_file}/raw",
                    "/i18n/en.json"]:
            assert client.get(url).status_code == 200, url
        resp = client.post(f"/patterns/{sample.coat}/favorite",
                           headers={"Origin": "http://testserver"})
        assert resp.status_code in (200, 303)
    assert no_network == []
