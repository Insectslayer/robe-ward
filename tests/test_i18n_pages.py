"""i18n checks on templates and rendered pages (SPEC §9.1, §13):

- a linter that fails on literal user-visible text in templates outside translation calls;
- the pseudo-locale (en_XA) on the main pages: every visible string is translated (user
  data and allowlisted tokens excepted) and numbers use the decimal comma.
"""

from __future__ import annotations

import re
from html.parser import HTMLParser
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from robeward import i18n
from robeward.web.template_helpers import locale_display_name
from tests.sample_data import USER_STRINGS, populate

TEMPLATES_DIR = Path(__file__).resolve().parent.parent / "robeward" / "web" / "templates"

# Attributes whose values are shown to the user (or read out by screen readers).
VISIBLE_ATTRS = {"title", "alt", "placeholder", "aria-label", "aria-description", "label",
                 "aria-valuetext"}
# Elements whose text isn't visible, or is code/verbatim text (commands, license texts).
INVISIBLE_ELEMENTS = {"script", "style", "code", "pre", "kbd"}
# Proper names that are never translated.
PROPER_NAMES = ("Pattern Projector", "Courtney Pattison", "Mozilla Foundation", "Alpine.js",
                "PDF.js", "htmx", "Robe Ward")
# Blocks that hold CSS class names, not text.
NON_TEXT_BLOCKS = {"main_class"}
MARK = "\x00"  # stands for a Jinja expression or tag in reconstructed template text


class TextCollector(HTMLParser):
    """Visible text nodes and visible attribute values of an HTML document."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.texts: list[str] = []
        self._skip = 0

    def handle_starttag(self, tag, attrs):
        if tag in INVISIBLE_ELEMENTS:
            self._skip += 1
        for name, value in attrs:
            if name in VISIBLE_ATTRS and value:
                self.texts.append(value)
            # <input type="submit|button" value="…"> shows its value.
            if (tag == "input" and name == "value" and value
                    and dict(attrs).get("type") in ("submit", "button", "reset")):
                self.texts.append(value)

    def handle_endtag(self, tag):
        if tag in INVISIBLE_ELEMENTS and self._skip:
            self._skip -= 1

    def handle_data(self, data):
        if not self._skip and data.strip():
            self.texts.append(data)


# --- template linter -------------------------------------------------------------------------

def template_skeleton(source: str, env) -> str:
    """The template's literal text with every Jinja construct (and the whole content of
    {% trans %} blocks) replaced by MARK."""
    out: list[str] = []
    in_trans = False
    block_tokens: list[str] = []
    in_block = False
    skip_depth = 0  # inside {% block <NON_TEXT_BLOCKS> %}
    for _lineno, token, value in env.lex(source):
        if token == "block_begin":
            in_block, block_tokens = True, []
            continue
        if in_block:
            if token == "block_end":
                in_block = False
                name = block_tokens[0] if block_tokens else ""
                if name == "trans":
                    in_trans = True
                elif name == "endtrans":
                    in_trans = False
                elif name == "block" and block_tokens[1:2] and block_tokens[1] in NON_TEXT_BLOCKS:
                    skip_depth += 1
                elif name == "endblock" and skip_depth:
                    skip_depth -= 1
                out.append(MARK)
            elif token == "name":
                block_tokens.append(value)
            continue
        if token == "data" and not in_trans and not skip_depth:
            out.append(value)
        elif token in ("variable_end", "raw_end"):
            out.append(MARK)
    return "".join(out)


def literal_words(text: str) -> list[str]:
    """Fragments of `text` that contain letters, after removing allowlisted tokens."""
    found = []
    for fragment in text.split(MARK):
        for name in PROPER_NAMES:
            fragment = fragment.replace(name, "")
        if re.search(r"[^\W\d_]", fragment):
            found.append(fragment.strip())
    return found


def lint_template(path: Path, env) -> list[str]:
    skeleton = template_skeleton(path.read_text(encoding="utf-8"), env)
    collector = TextCollector()
    # Marks inside tags/attributes would confuse nothing: HTMLParser keeps them in values.
    collector.feed(skeleton)
    collector.close()
    rel = path.relative_to(TEMPLATES_DIR)
    return [f"{rel}: {w!r}" for text in collector.texts for w in literal_words(text)]


@pytest.fixture(scope="module")
def jinja_env():
    from robeward.web.render import make_templates

    return make_templates().env


def test_linter_flags_literal_text(jinja_env, tmp_path):
    bad = TEMPLATES_DIR / "__lint_probe.html"
    try:
        bad.write_text('<p>Hello {{ name }}</p><img alt="Cover" src="/x">'
                       '<p>{{ _("ok") }} · 42 ★ &amp; → {{ n|num }} cm</p>'
                       '<p>{% trans n=1 %}Fine {{ n }}{% endtrans %}</p>'
                       '<script>var notText = 1;</script><b title="{{ _("t") }}">htmx</b>')
        problems = lint_template(bad, jinja_env)
    finally:
        bad.unlink()
    assert problems == ["__lint_probe.html: 'Hello'", "__lint_probe.html: 'Cover'",
                        "__lint_probe.html: 'cm'"]


def test_templates_have_no_literal_text(jinja_env):
    problems = []
    paths = sorted(TEMPLATES_DIR.rglob("*.html"))
    assert len(paths) > 10
    for path in paths:
        problems += lint_template(path, jinja_env)
    assert problems == [], "\n".join(problems)


# --- pseudo-locale pages -----------------------------------------------------------------------

# Tokens that are the same in every language: units, paper sizes, currency, size labels…
ALLOWED_TOKENS = re.compile(
    r"\b(?:cm|mm|m|kB|MB|GB|B|EUR|A[0-4]|EU|US|UK|XXS|XS|S|M|L|XL|XXL|[2-5]XL)\b")
PSEUDO_SEGMENT = re.compile(r"\[[^\[\]]*!!\]")


def untranslated(text: str, user_strings: tuple[str, ...]) -> str | None:
    rest = text
    while True:
        new = PSEUDO_SEGMENT.sub(MARK, rest)
        if new == rest:
            break
        rest = new
    for s in sorted(user_strings, key=len, reverse=True):
        rest = rest.replace(s, MARK)
    for name in PROPER_NAMES:
        rest = rest.replace(name, MARK)
    for loc in i18n.available_locales():  # the language switcher shows native names
        rest = rest.replace(locale_display_name(loc), MARK)
    rest = ALLOWED_TOKENS.sub(MARK, rest)
    return text.strip() if re.search(r"[A-Za-z]", rest) else None


def test_untranslated_detector():
    i18n.enable_pseudo_locale(True)
    with i18n.use_locale(i18n.PSEUDO_LOCALE):
        ok = i18n.gettext("Fits %(size)s") % {"size": "40"}
        nested = i18n.gettext("Sizes: %(list)s") % {"list": i18n.gettext("Dress")}
    assert untranslated(ok, ()) is None
    assert untranslated(nested, ()) is None
    assert untranslated("Ella Wrap Dress · 92,5 cm · XL · A0", ("Ella Wrap Dress",)) is None
    assert untranslated("Edit", ()) == "Edit"
    assert untranslated(f"{ok} more", ()) is not None


@pytest.fixture
def pseudo_client(config, conn, tmp_path):
    config.pseudo_locale = True
    from robeward.web.app import create_app

    sample = populate(conn, config, tmp_path)
    with TestClient(create_app(config), base_url="http://testserver",
                    cookies={"rw_lang": i18n.PSEUDO_LOCALE}) as client:
        yield client, sample


def test_pseudo_locale_pages_fully_translated(pseudo_client):
    client, sample = pseudo_client
    problems = []
    for url in sample.pages():
        resp = client.get(url)
        assert resp.status_code == 200, url
        collector = TextCollector()
        collector.feed(resp.text)
        for text in collector.texts:
            bad = untranslated(text, USER_STRINGS)
            if bad:
                problems.append(f"{url}: {bad!r}")
    assert problems == [], "\n".join(problems)


def test_pseudo_locale_htmx_partials(pseudo_client):
    client, sample = pseudo_client
    problems = []
    for url in ("/", "/?q=ella", f"/?fit=1&m_{sample.bust}=92.5"):
        resp = client.get(url, headers={"HX-Request": "true"})
        collector = TextCollector()
        collector.feed(resp.text)
        problems += [f"{url}: {t!r}" for t in collector.texts if untranslated(t, USER_STRINGS)]
    assert problems == [], "\n".join(problems)


def test_pseudo_locale_decimal_comma(pseudo_client):
    client, sample = pseudo_client
    detail = client.get(f"/patterns/{sample.ella}").text
    assert 'lang="en-XA"' in detail or 'lang="en"' in detail
    assert "80,5" in detail  # size chart (cm)
    assert "2,75" in detail  # fabric for the largest size (m)
    assert "14,50" in detail  # price
    assert "80.5" not in detail and "2.75" not in detail
    edit = client.get(f"/patterns/{sample.ella}/edit").text
    assert "80,5" in edit and "2,75" in edit
    library = client.get(f"/?fit=1&m_{sample.bust}=92.5&tol=1.5").text
    assert "92,5" in library and "1,5" in library
