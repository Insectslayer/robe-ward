"""Localization: catalogs, per-request locale, formatting and the JS catalog.

The active locale lives in a context variable set per request by the web middleware
(or with `use_locale()` in CLI/tests). All gettext helpers read it, so the same
functions work in Python code and in Jinja templates.

Catalogs are `.po` files under robeward/locales/<locale>/LC_MESSAGES/messages.po and
are compiled in memory on first use, so no separate compile step is needed.
"""

from __future__ import annotations

import contextvars
import datetime as dt
import io
import re
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from decimal import Decimal, InvalidOperation
from functools import cache
from gettext import NullTranslations
from pathlib import Path

from babel import Locale, UnknownLocaleError
from babel import numbers as babel_numbers
from babel.dates import format_date as babel_format_date
from babel.dates import format_datetime as babel_format_datetime
from babel.messages.mofile import write_mo
from babel.messages.pofile import read_po
from babel.support import Translations

LOCALES_DIR = Path(__file__).parent / "locales"
DEFAULT_LOCALE = "en"
PSEUDO_LOCALE = "en_XA"
DOMAIN = "messages"

_current: contextvars.ContextVar[str] = contextvars.ContextVar("robeward_locale",
                                                               default=DEFAULT_LOCALE)
_pseudo_enabled = False


# --- marking helpers (no translation at definition time) -------------------------------

def N_(message: str) -> str:
    """Mark a string for extraction without translating it."""
    return message


def NN_(singular: str, plural: str) -> tuple[str, str]:
    """Mark a singular/plural pair for extraction (`-k NN_:1,2`)."""
    return (singular, plural)


def NP_(context: str, message: str) -> str:
    """Mark a string with a context for extraction (`-k NP_:1c,2`)."""
    return message


# --- locales & catalogs ------------------------------------------------------------------

def enable_pseudo_locale(enabled: bool = True) -> None:
    global _pseudo_enabled
    _pseudo_enabled = enabled
    available_locales.cache_clear()


@cache
def available_locales() -> tuple[str, ...]:
    """Locales with a catalog, `en` first. Includes the pseudo-locale when enabled."""
    found = {DEFAULT_LOCALE}
    if LOCALES_DIR.is_dir():
        for d in LOCALES_DIR.iterdir():
            if (d / "LC_MESSAGES" / f"{DOMAIN}.po").is_file():
                found.add(d.name)
    ordered = [DEFAULT_LOCALE] + sorted(found - {DEFAULT_LOCALE})
    if _pseudo_enabled:
        ordered.append(PSEUDO_LOCALE)
    return tuple(ordered)


@cache
def translations_for(locale: str) -> NullTranslations:
    if locale == PSEUDO_LOCALE:
        return PseudoTranslations()
    po_path = LOCALES_DIR / locale / "LC_MESSAGES" / f"{DOMAIN}.po"
    if not po_path.is_file():
        return NullTranslations()
    with po_path.open("rb") as f:
        catalog = read_po(f, locale=locale)
    buf = io.BytesIO()
    write_mo(buf, catalog)
    buf.seek(0)
    return Translations(buf, domain=DOMAIN)


def reload_catalogs() -> None:
    translations_for.cache_clear()
    available_locales.cache_clear()


def babel_locale(locale: str | None = None) -> Locale:
    """Babel Locale for formatting. The pseudo-locale formats like Czech (decimal comma)
    so that tests exercise non-English number formatting."""
    locale = locale or get_locale()
    if locale == PSEUDO_LOCALE:
        return Locale.parse("cs")
    try:
        return Locale.parse(locale)
    except (UnknownLocaleError, ValueError):
        return Locale.parse(DEFAULT_LOCALE)


# --- active locale -----------------------------------------------------------------------

def get_locale() -> str:
    return _current.get()


def set_locale(locale: str) -> contextvars.Token:
    return _current.set(locale)


@contextmanager
def use_locale(locale: str) -> Iterator[None]:
    token = _current.set(locale)
    try:
        yield
    finally:
        _current.reset(token)


def negotiate(configured: str, cookie: str | None, accept_language: str | None) -> str:
    """Pick the request locale: forced config > cookie > Accept-Language > default."""
    available = available_locales()
    if configured and configured != "auto":
        return configured if configured in available else DEFAULT_LOCALE
    if cookie and cookie in available:
        return cookie
    if accept_language:
        prefs = []
        for part in accept_language.split(","):
            lang, _, q = part.strip().partition(";q=")
            try:
                weight = float(q) if q else 1.0
            except ValueError:
                weight = 0.0
            if lang:
                prefs.append((weight, lang.strip().replace("-", "_")))
        prefs.sort(key=lambda p: -p[0])
        found = Locale.negotiate([p[1] for p in prefs], list(available), sep="_")
        if found:
            return str(found)
    return DEFAULT_LOCALE


# --- gettext API -------------------------------------------------------------------------

def _t() -> NullTranslations:
    return translations_for(get_locale())


def gettext(message: str) -> str:
    return _t().gettext(message)


def ngettext(singular: str, plural: str, n: int) -> str:
    return _t().ngettext(singular, plural, n)


def pgettext(context: str, message: str) -> str:
    return _t().pgettext(context, message)


def npgettext(context: str, singular: str, plural: str, n: int) -> str:
    return _t().npgettext(context, singular, plural, n)


_ = gettext


def install_jinja(env) -> None:
    """Install the gettext callables and formatting filters into a Jinja environment."""
    env.add_extension("jinja2.ext.i18n")
    env.install_gettext_callables(gettext, ngettext, newstyle=True,
                                  pgettext=pgettext, npgettext=npgettext)
    env.filters["num"] = format_number
    env.filters["date"] = format_date
    env.filters["datetime"] = format_datetime
    env.filters["money"] = format_money
    env.filters["si"] = format_length
    env.filters["filesize"] = format_filesize
    env.globals["get_locale"] = get_locale
    env.globals["html_lang"] = html_lang


def html_lang() -> str:
    loc = get_locale()
    return "en" if loc == PSEUDO_LOCALE else loc.replace("_", "-")


# --- formatting ----------------------------------------------------------------------------

def format_number(value, digits: int | None = None) -> str:
    if value is None or value == "":
        return ""
    if digits is not None:
        fmt = "#,##0" + ("." + "0" * digits if digits else "")
        return babel_numbers.format_decimal(value, format=fmt, locale=babel_locale())
    return babel_numbers.format_decimal(value, locale=babel_locale())


def _to_date(value) -> dt.date | dt.datetime | None:
    if value is None or value == "":
        return None
    if isinstance(value, dt.date | dt.datetime):
        return value
    text = str(value)
    try:
        return dt.datetime.fromisoformat(text)
    except ValueError:
        return dt.date.fromisoformat(text)


def format_date(value, format: str = "medium") -> str:
    d = _to_date(value)
    if d is None:
        return ""
    if isinstance(d, dt.datetime):
        d = d.date()
    return babel_format_date(d, format=format, locale=babel_locale())


def format_datetime(value, format: str = "medium") -> str:
    d = _to_date(value)
    if d is None:
        return ""
    if not isinstance(d, dt.datetime):
        return format_date(d, format)
    if d.tzinfo is not None:
        d = d.astimezone()  # display in the server's local time zone
    return babel_format_datetime(d, format=format, locale=babel_locale())


def format_money(value, currency: str | None) -> str:
    if value is None or value == "":
        return ""
    if not currency:
        return format_number(value, 2)
    return babel_numbers.format_currency(value, currency, locale=babel_locale())


def format_length(value, unit: str = "cm", digits: int | None = None) -> str:
    """Format an SI length, e.g. 92.5 → "92.5 cm" (locale decimal separator, NBSP)."""
    if value is None or value == "":
        return ""
    return f"{format_number(value, digits)} {unit}"


def format_filesize(num_bytes: int | None) -> str:
    if num_bytes is None:
        return ""
    units = ["B", "kB", "MB", "GB"]
    size = float(num_bytes)
    for unit in units:
        if size < 1000 or unit == units[-1]:
            digits = 0 if unit == "B" or size >= 100 else 1
            return f"{format_number(round(size, digits), digits)} {unit}"
        size /= 1000
    raise AssertionError("unreachable")


def parse_decimal_input(text: str | None) -> Decimal | None:
    """Parse a user-entered number. Both '.' and ',' are accepted as the decimal separator
    (whatever the locale), and spaces are ignored; thousands separators aren't supported,
    which is fine for lengths and prices. Returns None for empty input; raises ValueError
    if invalid."""
    if text is None:
        return None
    text = re.sub(r"[\s  ]", "", text)
    if not text:
        return None
    candidate = text.replace(",", ".")
    if not re.fullmatch(r"[+-]?(\d+(\.\d*)?|\.\d+)", candidate):
        raise ValueError(text)
    try:
        value = Decimal(candidate)
    except InvalidOperation as exc:
        raise ValueError(text) from exc
    if not value.is_finite():
        raise ValueError(text)
    return value


# --- JS catalog ----------------------------------------------------------------------------

def _plural_samples(locale: str) -> dict[str, int]:
    """One sample integer per CLDR plural category of the locale."""
    rule = babel_locale(locale).plural_form
    samples: dict[str, int] = {}
    for n in range(0, 1001):
        samples.setdefault(rule(n), n)
    return samples


def js_catalog(locale: str, messages: Iterable[str],
               plurals: Iterable[tuple[str, str]]) -> dict:
    """Catalog for client-side `t()`.

    Returns {"locale": …, "messages": {msgid: str}, "plurals": {singular: {category: str}}}.
    The browser picks the category with Intl.PluralRules, which uses the same CLDR rules.
    """
    with use_locale(locale):
        out_messages = {m: gettext(m) for m in messages}
        samples = _plural_samples(locale)
        out_plurals = {
            singular: {cat: ngettext(singular, plural, n) for cat, n in samples.items()}
            for singular, plural in plurals
        }
    return {"locale": html_lang() if locale != PSEUDO_LOCALE else "en",
            "number_locale": str(babel_locale(locale)).replace("_", "-"),
            "messages": out_messages, "plurals": out_plurals}


# --- pseudo-locale -------------------------------------------------------------------------

_PSEUDO_MAP = str.maketrans(
    "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ",
    "àƀçđèƒĝĥìĵķļɱñòƥʠŕšţùʋŵẋýžÀßÇĐÈƑĜĤÌĴĶĻṀÑÒƤǪŔŠŢÙṼŴẊÝŽ",
)
# Keep placeholders, HTML tags and entities intact.
_PROTECTED = re.compile(r"(%\([^)]+\)[sdif]|%[sdif]|\{[^}]*\}|<[^>]+>|&[a-zA-Z#0-9]+;)")


def pseudo(message: str) -> str:
    parts = _PROTECTED.split(message)
    out = "".join(p if i % 2 else p.translate(_PSEUDO_MAP) for i, p in enumerate(parts))
    return f"[{out} !!]"


class PseudoTranslations(NullTranslations):
    def gettext(self, message):
        return pseudo(message)

    def ngettext(self, msgid1, msgid2, n):
        return pseudo(msgid1 if n == 1 else msgid2)

    def pgettext(self, context, message):
        return pseudo(message)

    def npgettext(self, context, msgid1, msgid2, n):
        return pseudo(msgid1 if n == 1 else msgid2)
