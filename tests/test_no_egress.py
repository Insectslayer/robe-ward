"""Zero egress (SPEC §10, §12): pages and static assets load nothing from other hosts, and no
telemetry packages are installed."""

import re
import tomllib
from html.parser import HTMLParser
from importlib import metadata
from pathlib import Path

import pytest

from robeward.models import files as files_model
from tests import pdfs
from tests.helpers import create_pattern

ROOT = Path(__file__).resolve().parent.parent
STATIC = ROOT / "robeward" / "static"

#: Attributes that make the browser fetch something (``<a href>`` is a link, checked apart).
RESOURCE_ATTRS = {"src", "srcset", "poster", "data", "action", "formaction", "background",
                  "manifest", "ping", "xlink:href"}
EXTERNAL = re.compile(r"^\s*(?:[a-z][a-z0-9+.-]*:|//|\\\\)", re.I)
LOCAL_SCHEMES = re.compile(r"^\s*(?:data|blob|about):", re.I)
CSS_URL = re.compile(r"url\(\s*['\"]?([^'\")]*)", re.I)
CSS_IMPORT = re.compile(r"@import\s+(?:url\()?\s*['\"]?([^'\"); ]+)", re.I)


def is_external(url: str) -> bool:
    return bool(EXTERNAL.match(url)) and not LOCAL_SCHEMES.match(url)


class ResourceCollector(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.external: list[str] = []
        self.unsafe_links: list[str] = []
        self.styles: list[str] = []
        self._in_style = False

    def handle_starttag(self, tag, attrs):
        values = dict(attrs)
        for name, value in attrs:
            if value is None:
                continue
            if name in RESOURCE_ATTRS:
                urls = ([part.strip().split(" ")[0] for part in value.split(",")]
                        if name == "srcset" else [value])
                self.external += [f"<{tag} {name}={u}>" for u in urls if is_external(u)]
            elif name == "href" and is_external(value):
                if tag == "a":
                    # Links in user notes are allowed, but must not leak the referrer.
                    rel = (values.get("rel") or "").split()
                    if not value.startswith("mailto:") and not {"noreferrer",
                                                                "noopener"} <= set(rel):
                        self.unsafe_links.append(value)
                else:  # <link href>, <base href>, <use href> … load resources
                    self.external.append(f"<{tag} href={value}>")
            elif name == "style":
                self.styles.append(value)
            elif (name == "content" and tag == "meta" and values.get("http-equiv")
                  and "url=" in value.lower()):
                self.external.append(f"<meta {value}>")
        self._in_style = tag == "style"

    def handle_endtag(self, tag):
        self._in_style = False

    def handle_data(self, data):
        if self._in_style:
            self.styles.append(data)


def assert_no_external_resources(html: str, where: str) -> None:
    parser = ResourceCollector()
    parser.feed(html)
    css = "\n".join(parser.styles)
    external = parser.external + [u for u in CSS_URL.findall(css) + CSS_IMPORT.findall(css)
                                  if is_external(u)]
    assert not external, f"{where}: external resources {external}"
    assert not parser.unsafe_links, f"{where}: links without rel=noreferrer {parser.unsafe_links}"


@pytest.fixture
def pages(client, conn, config) -> dict[str, str]:
    """Every page that exists so far, rendered: path -> HTML."""
    pid = create_pattern(
        conn, config, "Ella",
        files={"návod.pdf": pdfs.a4_pdf(pages=2), "foto.jpg": pdfs.jpeg_bytes(),
               "poznámky.txt": pdfs.utf8_text(),
               "návod.md": b"# N\xc3\xa1vod\n\n*\xc5\xa0it\xc3\xad* <img src=\"https://x.cz/a.png\">\n"},
        cover="foto.jpg")
    paths = ["/", "/about", "/patterns/999999", "/files/999999/preview"]
    for row in files_model.list_files(conn, pid):
        paths.append(f"/files/{row['id']}/preview")
        if row["original_filename"] == "návod.md":
            paths.append(f"/files/{row['id']}/preview?source=1")
    rendered = {}
    for path in paths:
        res = client.get(path, headers={"Accept": "text/html"})
        assert res.status_code in (200, 404), (path, res.status_code)
        assert res.headers["content-type"].startswith("text/html"), path
        rendered[path] = res.text
    return rendered


def test_rendered_pages_load_nothing_external(pages):
    assert len(pages) >= 9
    for path, html in pages.items():
        assert_no_external_resources(html, path)


def test_collector_catches_external_resources():
    bad = ('<script src="https://cdn.example.com/x.js"></script>'
           '<link rel="stylesheet" href="//fonts.example.com/f.css">'
           '<img srcset="/a.png 1x, https://x.cz/b.png 2x">'
           '<div style="background: url(https://x.cz/bg.png)"></div>'
           '<a href="https://example.com">x</a>')
    parser = ResourceCollector()
    parser.feed(bad)
    assert len(parser.external) == 3
    assert parser.unsafe_links == ["https://example.com"]
    ok = ('<img src="/static/a.png"><img src="data:image/png;base64,AA">'
          '<a href="https://example.com" rel="noreferrer noopener">x</a>')
    assert_no_external_resources(ok, "ok")


def test_security_headers(client):
    res = client.get("/about")
    csp = res.headers["content-security-policy"]
    assert "default-src 'self'" in csp and "script-src 'self'" in csp
    assert "unsafe-eval" not in csp and "unsafe-inline" not in csp
    assert res.headers["x-content-type-options"] == "nosniff"


# --- static assets ------------------------------------------------------------------------------

URL_IN_CODE = re.compile(r"https?://[a-z0-9.-]+\.[a-z]{2,}[^\s\"'`)<>]*", re.I)
BLOCK_COMMENT = re.compile(r"/\*.*?\*/", re.S)

#: Absolute URLs that legitimately appear in static code (after removing /* comments */, which
#: hold the license notices) and are never fetched: XML namespace names, URL-parsing bases and
#: error-message links. Anything new must be reviewed and added here.
SVG_NAMESPACE = "http://www.w3.org/2000/svg"
ALLOWED_URLS = {
    "vendor/editor.min.js": {
        # ProseMirror error message text.
        "https://prosemirror.net/docs/guide/#generatable",
    },
    "vendor/alpine-csp.min.js": {
        # Error message text: "... first installing the plugin here: https://alpinejs.dev/plugins/…".
        "https://alpinejs.dev/plugins/${r}",
    },
    "vendor/pdfjs/pdf.min.mjs": {
        "http://example.com",  # base for URL validation
        "https://foo.bar",  # base for URL parsing
    },
    "vendor/pdfjs/pdf.worker.min.mjs": {  # XML namespace names (XFA forms, XMP metadata)
        "http://www.w3.org/1999/xhtml",
        "http://www.w3.org/1999/XSL/Transform",
        "http://www.w3.org/2000/09/xmldsig#",
        "http://ns.adobe.com/xdp/",
        "http://ns.adobe.com/xdp/pdf/",
        "http://ns.adobe.com/xfdf/",
        "http://ns.adobe.com/xmpmeta/",
        "http://www.xfa.org/schema/xci/",
        "http://www.xfa.org/schema/xfa-data/",
        "http://www.xfa.org/schema/xfa-data/1.0/",
        "http://www.xfa.org/schema/xfa-locale-set/",
        "http://www.xfa.org/schema/xfa-source-set/",
        "http://www.xfa.org/schema/xfa-template/",
        "http://www.xfa.org/schema/xdc/",
        "http://www.xfa.org/schema/xfa-connection-set/",
        "http://www.xfa.org/schema/xfa-form/",
    },
}


def static_files(*suffixes: str) -> list[Path]:
    return sorted(p for p in STATIC.rglob("*") if p.is_file() and p.suffix in suffixes)


def urls_in(text: str) -> set[str]:
    code = BLOCK_COMMENT.sub("", text)
    return {m.group(0) for m in URL_IN_CODE.finditer(code)} - {SVG_NAMESPACE}


def test_static_code_has_no_fetch_targets():
    files = static_files(".js", ".mjs", ".css", ".svg", ".html")
    assert any(p.name == "pdf.min.mjs" for p in files)
    found = {}
    for path in files:
        rel = path.relative_to(STATIC).as_posix()
        allowed = ALLOWED_URLS.get(rel, set())
        unexpected = urls_in(path.read_text(encoding="utf-8", errors="replace")) - allowed
        if unexpected:
            found[rel] = sorted(unexpected)
    assert not found, f"unexpected absolute URLs in static files: {found}"


def test_static_css_loads_nothing_external():
    for path in static_files(".css"):
        css = BLOCK_COMMENT.sub("", path.read_text(encoding="utf-8"))
        external = [u for u in CSS_URL.findall(css) + CSS_IMPORT.findall(css) if is_external(u)]
        assert not external, (path, external)


def test_templates_reference_no_external_urls():
    templates = ROOT / "robeward" / "web" / "templates"
    for path in sorted(templates.rglob("*.html")):
        text = path.read_text(encoding="utf-8")
        assert not re.search(r"(?:src|href|action)\s*=\s*['\"](?:https?:)?//", text), path


# --- dependencies -------------------------------------------------------------------------------

TELEMETRY_PACKAGES = {
    "sentry-sdk", "raven", "posthog", "mixpanel", "analytics-python", "segment-analytics-python",
    "amplitude-analytics", "rudder-sdk-python", "bugsnag", "rollbar", "honeybadger", "newrelic",
    "ddtrace", "datadog", "elastic-apm", "scout-apm", "logfire", "appsignal", "fastapi-cloud-cli",
    "opentelemetry-sdk", "opentelemetry-distro", "opentelemetry-instrumentation",
    "applicationinsights", "opencensus", "statsd", "heap-analytics", "keen", "snowplow-tracker",
    "pendo", "launchdarkly-server-sdk", "scarf-sdk",
}
#: Name prefixes of telemetry exporters (``opentelemetry-exporter-otlp-proto-http`` …).
TELEMETRY_PREFIXES = ("opentelemetry-exporter", "opentelemetry-instrumentation")
# Note: FastAPI requires ``opentelemetry-api``. The API alone is a no-op (no SDK, no exporter,
# no network); what would send data is the SDK plus an exporter, which must never be installed.


def telemetry(names: set[str]) -> set[str]:
    return {n for n in names if n in TELEMETRY_PACKAGES or n.startswith(TELEMETRY_PREFIXES)}


def _name(requirement: str) -> str:
    match = re.match(r"\s*([A-Za-z0-9][A-Za-z0-9._-]*)", requirement)
    assert match, requirement
    return re.sub(r"[-_.]+", "-", match.group(1)).lower()


def test_dependencies_have_no_telemetry():
    project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    direct = list(project["dependencies"])
    for extra in project.get("optional-dependencies", {}).values():
        direct += extra
    names = {_name(r) for r in direct}
    assert not telemetry(names), telemetry(names)

    # Also everything installed for the runtime dependencies (transitively).
    seen: set[str] = set()
    todo = [_name(r) for r in project["dependencies"]]
    while todo:
        name = todo.pop()
        if name in seen:
            continue
        seen.add(name)
        try:
            requires = metadata.requires(name) or []
        except metadata.PackageNotFoundError:
            continue
        todo += [_name(r) for r in requires if "extra ==" not in r]
    assert not telemetry(seen), telemetry(seen)
    assert "fastapi" in seen and "starlette" in seen
