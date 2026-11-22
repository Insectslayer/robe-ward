"""The bundled Markdown editor: CSP/zero-egress safety of the assets and the template macro."""

import re
from html.parser import HTMLParser
from pathlib import Path

import pytest

from robeward.web.render import env

STATIC = Path(__file__).resolve().parent.parent / "robeward" / "static"
BUNDLE = STATIC / "vendor" / "editor.min.js"
LICENSES = STATIC / "vendor" / "editor.LICENSES.txt"
OWN_ASSETS = [STATIC / "js" / "editor.js", STATIC / "css" / "editor.css"]

URL = re.compile(r"https?://[^\s\"'`)]+")
# Only text in an error message of prosemirror-model, never fetched (see scripts/build_editor.py).
ALLOWED_URLS = {"https://prosemirror.net/docs/guide/#generatable"}


def render_macro(call: str, **ctx) -> str:
    template = env.from_string(
        '{% from "macros/editor.html" import md_editor, editor_assets %}' + call)
    return template.render(**ctx)


class Collector(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.tags: list[tuple[str, dict[str, str | None]]] = []
        self.textarea_text: list[str] = []
        self._in_textarea = False

    def handle_starttag(self, tag, attrs):
        self.tags.append((tag, dict(attrs)))
        self._in_textarea = tag == "textarea"

    def handle_endtag(self, tag):
        if tag == "textarea":
            self._in_textarea = False

    def handle_data(self, data):
        if self._in_textarea:
            self.textarea_text.append(data)


def parse(html: str) -> Collector:
    collector = Collector()
    collector.feed(html)
    return collector


def test_bundle_exists_with_licenses():
    assert BUNDLE.is_file() and BUNDLE.stat().st_size > 100_000
    licenses = LICENSES.read_text(encoding="utf-8")
    for package in ("@milkdown/core@", "prosemirror-view@", "remark-parse@", "micromark@"):
        assert package in licenses
    assert "RWEditor" in BUNDLE.read_text(encoding="utf-8")


@pytest.mark.parametrize("path", [BUNDLE, *OWN_ASSETS], ids=lambda p: p.name)
def test_assets_are_csp_safe_and_offline(path):
    text = path.read_text(encoding="utf-8")
    assert not re.search(r"\beval\(", text)
    assert "new Function" not in text
    urls = set(URL.findall(text)) - ALLOWED_URLS
    assert not urls, f"remote URLs in {path.name}: {sorted(urls)}"
    # No CSS/fonts pulled in from elsewhere.
    assert "@import" not in text
    assert not re.search(r"url\(\s*['\"]?(https?:)?//", text)


def test_macro_renders_textarea_with_name_and_value():
    html = render_macro('{{ md_editor("notes", value) }}', value="**tučně** a <b>_kurzíva_</b>")
    doc = parse(html)
    textareas = [attrs for tag, attrs in doc.tags if tag == "textarea"]
    assert len(textareas) == 1
    assert textareas[0]["name"] == "notes"
    assert textareas[0]["id"] == "notes"
    assert textareas[0]["rows"] == "8"
    assert "".join(doc.textarea_text) == "**tučně** a <b>_kurzíva_</b>"
    assert "&lt;b&gt;" in html  # the value is escaped
    assert ("div", {"class": "editor md-editor", "x-data": "mdEditor"}) in doc.tags
    labels = {attrs.get("aria-label") for _, attrs in doc.tags}
    assert {"Tučně", "Kurzíva", "Přeškrtnutí", "Nadpis", "Odrážkový seznam", "Číslovaný seznam",
            "Seznam úkolů", "Citace", "Odkaz", "Kód v řádku", "Blok kódu",
            "Vodorovná čára"} <= labels
    assert "Náhled" in html and "Markdown" in html
    # CSP: no inline styles or scripts, no htmx hx-on handlers.
    assert "style=" not in html
    assert "<script" not in html
    assert "hx-on" not in html


def test_macro_options_and_empty_value():
    html = render_macro('{{ md_editor("fabric_notes", None, id="fn", rows=4) }}')
    doc = parse(html)
    (textarea,) = [attrs for tag, attrs in doc.tags if tag == "textarea"]
    assert textarea == {**textarea, "name": "fabric_notes", "id": "fn", "rows": "4"}
    assert "".join(doc.textarea_text) == ""


def test_editor_assets_tags():
    doc = parse(render_macro("{{ editor_assets() }}"))
    links = [attrs["href"] for tag, attrs in doc.tags if tag == "link"]
    scripts = [attrs["src"] for tag, attrs in doc.tags if tag == "script"]
    assert [href.split("?")[0] for href in links] == ["/static/css/editor.css"]
    # The bundle must load before the component that uses it.
    assert [src.split("?")[0] for src in scripts] == [
        "/static/vendor/editor.min.js", "/static/js/editor.js"]


def test_assets_are_served(client):
    for path in ("/static/vendor/editor.min.js", "/static/js/editor.js",
                 "/static/css/editor.css"):
        assert client.get(path).status_code == 200
