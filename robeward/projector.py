"""The local Pattern Projector build (SPEC §8): where it lives, whether it's built, which
upstream locales it has, safe file lookup, and the Content-Security-Policy it is served with.

The build is a static Next.js export made by `scripts/build_projector.py` with the base
path `/projector`, and contains `robeward-build.json` (tag, commit, locales) and the
upstream `LICENSE`.
"""

from __future__ import annotations

import base64
import hashlib
import json
import logging
import re
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path

from robeward.config import Config

log = logging.getLogger(__name__)

PACKAGE_DIR = Path(__file__).resolve().parent
DEFAULT_DIR = PACKAGE_DIR / "static" / "projector"
BASE_PATH = "/projector"
BUILD_INFO_FILE = "robeward-build.json"
LICENSE_FILE = "LICENSE"
BUILD_COMMAND = "python scripts/build_projector.py"
DEFAULT_LOCALE = "en"
# The upstream page that shows the projection and its file picker.
START_PAGE = "calibrate"

_LOCALE_RE = re.compile(r"^[a-z]{2,3}(?:-[A-Za-z0-9]{2,8})?$")


def projector_dir(config: Config) -> Path:
    return Path(config.projector_dir).expanduser() if config.projector_dir else DEFAULT_DIR


@dataclass(frozen=True)
class ProjectorStatus:
    built: bool
    directory: Path
    locales: tuple[str, ...] = ()
    info: dict = field(default_factory=dict, compare=False, hash=False)

    @property
    def version(self) -> str:
        return str(self.info.get("tag") or "")

    @property
    def has_license(self) -> bool:
        return (self.directory / LICENSE_FILE).is_file()

    def url(self, locale: str | None = None) -> str:
        """URL of the projector page in the upstream locale closest to `locale`."""
        if not self.locales:
            return BASE_PATH + "/"
        return f"{BASE_PATH}/{self.pick_locale(locale)}/{START_PAGE}"

    def pick_locale(self, locale: str | None) -> str:
        """Upstream locale for a Robe Ward locale ("cs_CZ" → "cs"), else "en" (or the
        first available one)."""
        if locale:
            lang = re.split(r"[_-]", locale)[0].lower()
            if locale.replace("_", "-") in self.locales:
                return locale.replace("_", "-")
            if lang in self.locales:
                return lang
        if DEFAULT_LOCALE in self.locales or not self.locales:
            return DEFAULT_LOCALE
        return self.locales[0]


def _read_info(directory: Path) -> dict:
    try:
        data = json.loads((directory / BUILD_INFO_FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _scan_locales(directory: Path) -> list[str]:
    """Locales of a Next.js export: `<locale>.html` pages or `<locale>/index.html`."""
    found = set()
    try:
        entries = list(directory.iterdir())
    except OSError:
        return []
    for p in entries:
        if p.is_file() and p.suffix == ".html" and _LOCALE_RE.match(p.stem):
            found.add(p.stem)
        elif p.is_dir() and _LOCALE_RE.match(p.name) and (p / "index.html").is_file():
            found.add(p.name)
    return sorted(found)


def status(config: Config) -> ProjectorStatus:
    directory = projector_dir(config)
    if not directory.is_dir():
        return ProjectorStatus(False, directory)
    info = _read_info(directory)
    locales = info.get("locales")
    if not (isinstance(locales, list) and all(isinstance(x, str) and _LOCALE_RE.match(x)
                                              for x in locales)):
        locales = _scan_locales(directory)
    built = bool(info) or bool(locales) or (directory / "index.html").is_file()
    return ProjectorStatus(built, directory, tuple(locales), info)


# --- serving -----------------------------------------------------------------------------

def resolve(directory: Path, subpath: str) -> Path | None:
    """The file to serve for `/projector/<subpath>`, or None. Tries the path itself,
    `<path>.html` (Next.js exports pages without a trailing slash as `x.html`) and
    `<path>/index.html`. Never returns anything outside `directory`."""
    parts = [p for p in subpath.split("/") if p]
    if any(p in (".", "..") or "\\" in p or "\x00" in p for p in parts):
        return None
    root = directory.resolve()
    base = root.joinpath(*parts) if parts else root
    candidates = [base] if parts and not subpath.endswith("/") else []
    if parts:
        candidates.append(base.with_name(base.name + ".html"))
    candidates.append(base / "index.html")
    for c in candidates:
        try:
            real = c.resolve()
        except OSError:
            continue
        if real.is_file() and real.is_relative_to(root):
            return real
    return None


# Next.js renders inline <script> tags (the RSC payload) and style="" attributes, and has
# no nonce support in a static export. Inline scripts are allowed by their hashes (computed
# per page), so injected markup — e.g. text from a PDF that ends up in innerHTML — can't run
# script. Inline styles are allowed. Everything else stays same-origin only.
_CSP_BASE = [
    "default-src 'self'",
    "style-src 'self' 'unsafe-inline'",
    "img-src 'self' data: blob:",
    "font-src 'self' data:",
    "connect-src 'self' blob: data:",
    "worker-src 'self' blob:",
    "media-src 'self' blob:",
    "manifest-src 'self'",
    "frame-src 'none'",
    "object-src 'none'",
    "base-uri 'self'",
    "form-action 'self'",
    "frame-ancestors 'self'",
]

_SCRIPT_RE = re.compile(r"<script\b([^>]*)>(.*?)</script\s*>", re.DOTALL | re.IGNORECASE)
_SRC_ATTR_RE = re.compile(r"\bsrc\s*=", re.IGNORECASE)


def inline_script_hashes(html: str) -> list[str]:
    """CSP source expressions ('sha256-…') for every inline <script> in `html`."""
    out: list[str] = []
    for attrs, body in _SCRIPT_RE.findall(html):
        if _SRC_ATTR_RE.search(attrs):
            continue
        digest = hashlib.sha256(body.encode("utf-8")).digest()
        expr = "'sha256-" + base64.b64encode(digest).decode("ascii") + "'"
        if expr not in out:
            out.append(expr)
    return out


def csp(script_hashes: list[str] | tuple[str, ...] = ()) -> str:
    script_src = " ".join(["script-src 'self'", *script_hashes])
    return "; ".join([_CSP_BASE[0], script_src, *_CSP_BASE[1:]])


@lru_cache(maxsize=256)
def _html_csp(path: str, mtime_ns: int, size: int) -> str:
    try:
        html = Path(path).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return csp()
    return csp(inline_script_hashes(html))


def csp_for(path: Path) -> str:
    """The CSP header for a served projector file (HTML pages get their script hashes)."""
    if path.suffix.lower() not in (".html", ".htm"):
        return csp()
    try:
        st = path.stat()
    except OSError:
        return csp()
    return _html_csp(str(path), st.st_mtime_ns, st.st_size)
