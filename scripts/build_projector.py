#!/usr/bin/env python3
"""Build a local, offline copy of Pattern Projector for Robe Ward (SPEC §8).

Pattern Projector (https://github.com/Pattern-Projector/pattern-projector, MIT License,
© Courtney Pattison) is a Next.js app. This script:

1. clones the pinned tag (default ``v1.3.0``) into a temporary directory and checks the
   commit against the known one for that tag;
2. patches the sources for a static export served by Robe Ward under ``/projector``:
   ``output: "export"``, ``basePath: "/projector"``, unoptimized images; the next-intl
   middleware (not possible in a static export) is replaced by ``generateStaticParams`` and
   ``unstable_setRequestLocale`` (Robe Ward redirects locale-less URLs itself);
3. removes everything that would contact other hosts at runtime: Google Analytics, the
   Buy Me a Coffee widget, YouTube embeds, the service worker (Serwist), the web manifest
   and Open Graph metadata pointing at patternprojector.com; links to other sites stay;
4. installs the locked dependencies (upstream's vendored Yarn 1, run with ``node``) and runs
   ``next build`` with Next.js telemetry disabled;
5. audits the export: any ``http(s)://`` reference to a host that isn't on the allowlist of
   link/namespace hosts fails the build, and so does any external URL in a resource-loading
   position (``src=``, ``<link href=``, CSS ``url()``/``@import``) or a known analytics/
   embed host anywhere. License comments (``/*! … */``, ``@license``) and HTML comments are
   ignored;
6. copies the export, upstream's ``LICENSE`` and ``robeward-build.json`` (tag, commit,
   locales) into ``robeward/static/projector/`` (git-ignored), replacing a previous build.

Running Robe Ward never needs Node or the network; only this script does.

Requirements: git, Node.js 18 or newer (npm is used only if upstream stops shipping its
Yarn release), and internet access to GitHub, the npm registry and Google Fonts (the
upstream font is downloaded at build time and served locally).

Usage (from the repository root):

    python scripts/build_projector.py [--tag v1.3.0] [--output DIR] [--keep-temp]

Options:

    --tag TAG          upstream git tag to build (default: v1.3.0). Other tags may need the
                       source patches in this script to be updated; the script stops with a
                       clear message when a patch no longer applies.
    --output DIR       where to put the build (default: robeward/static/projector). Robe Ward
                       serves it from there, or from the ``projector_dir`` config setting.
    --keep-temp        keep the temporary clone/build directory (its path is printed).
    --repo URL         clone from another URL or a local mirror (default: upstream GitHub).
    --allow-host HOST  accept references to HOST in the audit (repeatable); only for hosts
                       you've checked are plain links, never for scripts, fonts or frames.

Exit status: 0 on success, 1 on any failure (nothing is copied when the build or the audit
fails, and an existing build is left untouched).
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path

REPO_URL = "https://github.com/Pattern-Projector/pattern-projector.git"
DEFAULT_TAG = "v1.3.0"
# Known commits of tags this script was written against (tags can be moved upstream).
KNOWN_COMMITS = {
    "v1.3.0": "5bb196efa295fdbe2229be0a6ea3cce83960cb52",
}
BASE_PATH = "/projector"
ROOT = Path(__file__).resolve().parent.parent
DEFAULT_OUTPUT = ROOT / "robeward" / "static" / "projector"
BUILD_INFO_FILE = "robeward-build.json"
MIN_NODE = (18, 0)


class BuildError(Exception):
    """A step failed; the message says what to do."""


def log(msg: str) -> None:
    print(f"[build_projector] {msg}", flush=True)


# --- arguments -------------------------------------------------------------------------------

def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="build_projector.py",
        description="Build a local, offline copy of Pattern Projector for Robe Ward.")
    parser.add_argument("--tag", default=DEFAULT_TAG,
                        help=f"upstream git tag to build (default: {DEFAULT_TAG})")
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT,
                        help="output directory (default: robeward/static/projector)")
    parser.add_argument("--keep-temp", action="store_true",
                        help="keep the temporary clone/build directory")
    parser.add_argument("--repo", default=REPO_URL, help="git URL to clone from")
    parser.add_argument("--allow-host", action="append", default=[], metavar="HOST",
                        help="extra host the offline audit accepts (repeatable)")
    args = parser.parse_args(argv)
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._/-]*", args.tag):
        parser.error(f"invalid tag: {args.tag!r}")
    args.output = args.output.expanduser().resolve()
    args.allow_host = [h.lower().strip() for h in args.allow_host if h.strip()]
    return args


# --- prerequisites & commands ---------------------------------------------------------------

def run(cmd: list[str], cwd: Path | None = None, env: dict | None = None) -> str:
    log("$ " + " ".join(cmd))
    try:
        proc = subprocess.run(cmd, cwd=cwd, env=env, check=True, text=True,
                              stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    except FileNotFoundError as exc:
        raise BuildError(f"command not found: {cmd[0]}") from exc
    except subprocess.CalledProcessError as exc:
        tail = "\n".join((exc.stdout or "").splitlines()[-40:])
        raise BuildError(f"command failed ({exc.returncode}): {' '.join(cmd)}\n{tail}") from exc
    return proc.stdout


def parse_node_version(text: str) -> tuple[int, int]:
    m = re.search(r"v?(\d+)\.(\d+)", text)
    if not m:
        raise BuildError(f"can't parse the Node.js version: {text.strip()!r}")
    return int(m.group(1)), int(m.group(2))


def check_prerequisites() -> None:
    missing = [tool for tool in ("git", "node") if shutil.which(tool) is None]
    if missing:
        raise BuildError("missing required tools: " + ", ".join(missing)
                         + ". Install git and Node.js (18 or newer) and try again.")
    version = parse_node_version(run(["node", "--version"]))
    if version < MIN_NODE:
        raise BuildError(f"Node.js {MIN_NODE[0]} or newer is required "
                         f"(found {version[0]}.{version[1]}).")


def build_env() -> dict:
    env = dict(os.environ)
    env.update({
        "NEXT_TELEMETRY_DISABLED": "1",   # Next.js anonymous build telemetry
        "NODE_ENV": "production",
        "CYPRESS_INSTALL_BINARY": "0",    # dev dependency; don't download the test browser
        "PUPPETEER_SKIP_DOWNLOAD": "1",
        "DISABLE_OPENCOLLECTIVE": "1",
        "ADBLOCK": "1",
        "YARN_ENABLE_TELEMETRY": "0",
        "CI": "1",
    })
    return env


# --- source patches --------------------------------------------------------------------------

def _read(path: Path) -> str:
    if not path.is_file():
        raise BuildError(f"upstream file missing: {path.name}. The patches in this script "
                         "match the default tag; update them for this tag.")
    return path.read_text(encoding="utf-8")


def _replace(path: Path, old: str, new: str, count: int = 1) -> None:
    text = _read(path)
    found = text.count(old)
    if found != count:
        raise BuildError(f"patch doesn't apply to {path}: expected {count} occurrence(s) of "
                         f"{old[:60]!r}, found {found}. Update the patches for this tag.")
    path.write_text(text.replace(old, new), encoding="utf-8")


def _sub(path: Path, pattern: str, repl: str, min_count: int = 1, flags: int = 0) -> int:
    text = _read(path)
    new, n = re.subn(pattern, repl, text, flags=flags)
    if n < min_count:
        raise BuildError(f"patch doesn't apply to {path}: pattern {pattern[:60]!r} not found. "
                         "Update the patches for this tag.")
    path.write_text(new, encoding="utf-8")
    return n


NEXT_CONFIG = """\
// Written by Robe Ward's scripts/build_projector.py: static export under {base_path},
// no service worker (Serwist), no image optimization server.
import createNextIntlPlugin from "next-intl/plugin";

const withNextIntl = createNextIntlPlugin();

/** @type {{import('next').NextConfig}} */
const nextConfig = {{
  output: "export",
  basePath: "{base_path}",
  images: {{ unoptimized: true }},
  eslint: {{ ignoreDuringBuilds: true }},
  webpack: (config) => {{
    config.resolve.alias.canvas = false;
    config.resolve.fallback = {{ fs: false }};
    return config;
  }},
}};

export default withNextIntl(nextConfig);
"""

_IFRAME_BLOCK = (r'\s*<div className="aspect-w-16 aspect-h-9[^"]*">\s*<iframe\b[\s\S]*?'
                 r'</iframe>\s*</div>')


def patch_next_config(src: Path) -> None:
    cfg = src / "next.config.mjs"
    text = _read(cfg)
    if "createNextIntlPlugin" not in text:
        raise BuildError("next.config.mjs no longer uses next-intl's plugin; update the "
                         "patches for this tag.")
    cfg.write_text(NEXT_CONFIG.format(base_path=BASE_PATH), encoding="utf-8")


def patch_middleware(src: Path) -> None:
    """next-intl's middleware can't run in a static export. Keep its locale list in
    `locale-data.ts` and point the imports there."""
    mw = src / "middleware.ts"
    text = _read(mw)
    m = re.search(r"export const localeData = \{[\s\S]*?\n\};", text)
    if not m:
        raise BuildError("middleware.ts: localeData not found; update the patches.")
    (src / "locale-data.ts").write_text(
        "// Locale list from upstream's middleware.ts (removed for the static export).\n"
        + m.group(0) + "\n\nexport const locales = Object.keys(localeData);\n",
        encoding="utf-8")
    mw.unlink()
    changed = 0
    for path in _source_files(src):
        text = path.read_text(encoding="utf-8")
        new = re.sub(r"""from\s+["']middleware["']""", 'from "locale-data"', text)
        if new != text:
            path.write_text(new, encoding="utf-8")
            changed += 1
    if not changed:
        raise BuildError("no imports of 'middleware' found; update the patches.")


def patch_layout(src: Path) -> None:
    layout = src / "app" / "[locale]" / "layout.tsx"
    _replace(layout, 'import { GoogleAnalytics } from "@next/third-parties/google";\n', "")
    _sub(layout, r"\s*<GoogleAnalytics\b[^>]*/>", "")
    _replace(layout, "  metadataBase: new URL(APP_URL),\n", "")
    _replace(layout, '  manifest: "/manifest.json",\n', "")
    _sub(layout, r"\n  openGraph: \{[\s\S]*?\n  \},", "")
    _sub(layout, r"\n  twitter: \{[\s\S]*?\n  \},", "")
    _replace(layout, 'import { NextIntlClientProvider, useMessages } from "next-intl";\n',
             'import { NextIntlClientProvider, useMessages } from "next-intl";\n'
             'import { unstable_setRequestLocale } from "next-intl/server";\n'
             'import { locales } from "locale-data";\n')
    _replace(layout, "export default function LocaleLayout(",
             "export function generateStaticParams() {\n"
             "  return locales.map((locale) => ({ locale }));\n"
             "}\n\n"
             "export const dynamicParams = false;\n\n"
             "export default function LocaleLayout(")
    _replace(layout, "  const messages = useMessages();",
             "  unstable_setRequestLocale(locale);\n  const messages = useMessages();")


def patch_external_embeds(src: Path) -> None:
    page = src / "app" / "[locale]" / "page.tsx"
    _sub(page, _IFRAME_BLOCK, "", min_count=2)
    _sub(page, r'\s*<script\s+data-name="BMC-Widget"[\s\S]*?</script>', "")
    _sub(src / "app" / "_components" / "troubleshooting-button.tsx", _IFRAME_BLOCK, "")
    leftovers = [str(p.relative_to(src)) for p in _source_files(src)
                 if re.search(r"<iframe\b|<script\b[^>]*\bsrc=", p.read_text(encoding="utf-8"))]
    if leftovers:
        raise BuildError("external embeds left in: " + ", ".join(leftovers))


def patch_images(src: Path) -> None:
    """next/image doesn't add the base path to string sources ("/correct.jpg")."""
    _replace(src / "app" / "_components" / "modal" / "modal-figure.tsx",
             "src={src}",
             f'src={{src.startsWith("/") ? "{BASE_PATH}" + src : src}}')


def patch_metadata_files(src: Path) -> None:
    """Service worker, web manifest (absolute paths, file handler) and Open Graph images
    (absolute URLs on patternprojector.com) aren't needed locally."""
    for rel in ("app/sw.ts", "app/manifest.js", "app/[locale]/opengraph-image.png",
                "app/[locale]/twitter-image.png"):
        (src / rel).unlink(missing_ok=True)


def patch_messages(src: Path) -> None:
    """Drop the YouTube embed URL (its iframe is removed) from every catalog."""
    count = 0
    for path in sorted((src / "messages").glob("*.json")):
        data = json.loads(path.read_text(encoding="utf-8"))
        home = data.get("HomePage")
        if isinstance(home, dict) and "youTubeSrc" in home:
            del home["youTubeSrc"]
            path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n",
                            encoding="utf-8")
            count += 1
    if not count:
        log("note: no youTubeSrc message found")


PATCHES = [patch_next_config, patch_middleware, patch_layout, patch_external_embeds,
           patch_images, patch_metadata_files, patch_messages]


def _source_files(src: Path):
    for path in src.rglob("*"):
        if "node_modules" in path.parts or ".next" in path.parts or "cypress" in path.parts:
            continue
        if path.is_file() and path.suffix in (".ts", ".tsx", ".js", ".jsx", ".mjs"):
            yield path


def apply_patches(src: Path) -> None:
    for patch in PATCHES:
        log(f"patch: {patch.__name__}")
        patch(src)


# --- offline audit ---------------------------------------------------------------------------

# Hosts whose appearance anywhere fails the audit: analytics, telemetry, embeds, CDNs.
DENY_HOSTS = (
    "googletagmanager.com", "google-analytics.com", "analytics.google.com", "doubleclick.net",
    "vercel-insights.com", "vercel-scripts.com", "vitals.vercel-insights.com",
    "cdnjs.buymeacoffee.com", "youtube.com", "youtube-nocookie.com", "ytimg.com",
    "fonts.googleapis.com", "fonts.gstatic.com", "unpkg.com", "cdn.jsdelivr.net",
    "cdnjs.cloudflare.com", "sentry.io", "segment.io", "segment.com", "plausible.io",
    "hotjar.com", "clarity.ms", "mixpanel.com", "amplitude.com", "posthog.com",
)

# Hosts that may appear as plain links (user-clicked) or namespace/documentation strings
# (XML namespaces, React/Next.js error-message links). Subdomains are included.
ALLOWED_HOSTS = (
    # namespaces and library error/documentation links
    "w3.org", "reactjs.org", "react.dev", "fb.me", "nextjs.org", "github.com",
    "developer.mozilla.org", "mozilla.github.io", "npmjs.com", "nodejs.org",
    "example.com", "example.org",
    # upstream's links (about, donations, community, help pages)
    "patternprojector.com", "courtneypattison.com", "buymeacoffee.com", "paypal.com",
    "weblate.org", "youtu.be", "facebook.com", "bit.ly", "support.google.com",
    "learn.microsoft.com", "mathed.page", "mathbits.com",
)

SCANNED_SUFFIXES = {".html", ".htm", ".js", ".mjs", ".cjs", ".css", ".json", ".txt",
                    ".webmanifest", ".svg", ".xml"}

_URL_RE = re.compile(r"""(?:https?:)?//([A-Za-z0-9](?:[A-Za-z0-9.-]*[A-Za-z0-9])?)"""
                     r"""(?::\d+)?(?=[/"'`\s)?#\\]|$)""")
_HTTP_URL_RE = re.compile(r"""https?://([A-Za-z0-9](?:[A-Za-z0-9.-]*[A-Za-z0-9])?)""")
_LICENSE_COMMENT_RE = re.compile(r"/\*(?:!|\*?\s*@(?:license|preserve))[\s\S]*?\*/")
_HTML_COMMENT_RE = re.compile(r"<!--[\s\S]*?-->")
# Resource-loading positions: these may never point at another host.
_RESOURCE_RES = [
    re.compile(r"""<(?:script|img|iframe|frame|embed|object|source|audio|video|track|input)"""
               r"""\b[^>]*?\b(?:src|data|poster|srcset)\s*=\s*["']?\s*((?:https?:)?//[^"'\s>]+)""",
               re.IGNORECASE),
    re.compile(r"""<link\b[^>]*?\bhref\s*=\s*["']?\s*((?:https?:)?//[^"'\s>]+)""",
               re.IGNORECASE),
    re.compile(r"""url\(\s*["']?\s*((?:https?:)?//[^"')\s]+)""", re.IGNORECASE),
    re.compile(r"""@import\s+(?:url\()?\s*["']?\s*((?:https?:)?//[^"')\s;]+)""",
               re.IGNORECASE),
]


@dataclass(frozen=True, order=True)
class Finding:
    file: str
    host: str
    reason: str
    excerpt: str


def _host_matches(host: str, entries) -> bool:
    return any(host == e or host.endswith("." + e) for e in entries)


def _is_local_host(host: str) -> bool:
    # Single-label names ("localhost", Next.js's dummy URL base "http://n") and loopback.
    return "." not in host or host.startswith("127.") or host == "0.0.0.0"


def classify_host(host: str, extra_allowed=()) -> str | None:
    """None if `host` is acceptable, else the reason it isn't."""
    host = host.lower().rstrip(".")
    if _host_matches(host, DENY_HOSTS):
        return "analytics/embed/CDN host"
    if _is_local_host(host) or _host_matches(host, ALLOWED_HOSTS) \
            or _host_matches(host, extra_allowed):
        return None
    return "host not on the allowlist"


def strip_comments(text: str, suffix: str) -> str:
    if suffix in (".js", ".mjs", ".cjs", ".css"):
        text = _LICENSE_COMMENT_RE.sub("", text)
    if suffix in (".html", ".htm", ".svg", ".xml"):
        text = _HTML_COMMENT_RE.sub("", text)
    return text


def _excerpt(text: str, start: int) -> str:
    return text[max(0, start - 40):start + 80].replace("\n", " ")


def audit_text(text: str, suffix: str, name: str, extra_allowed=()) -> list[Finding]:
    """Findings for one file's content (see audit())."""
    text = strip_comments(text, suffix)
    findings: set[Finding] = set()
    for rx in _RESOURCE_RES:
        for m in rx.finditer(text):
            url = m.group(1)
            hm = re.match(r"(?:https?:)?//([^/:?#\"'\s]+)", url)
            host = hm.group(1).lower() if hm else url
            if _is_local_host(host):
                continue
            findings.add(Finding(name, host, "external resource (loaded, not linked)",
                                 _excerpt(text, m.start())))
    for m in _HTTP_URL_RE.finditer(text):
        host = m.group(1).lower()
        reason = classify_host(host, extra_allowed)
        if reason:
            findings.add(Finding(name, host, reason, _excerpt(text, m.start())))
    # Protocol-relative URLs to deny-listed hosts ("//www.googletagmanager.com/gtag/js").
    for m in _URL_RE.finditer(text):
        host = m.group(1).lower()
        if _host_matches(host, DENY_HOSTS):
            findings.add(Finding(name, host, "analytics/embed/CDN host",
                                 _excerpt(text, m.start())))
    return sorted(findings)


def audit(directory: Path, extra_allowed=()) -> list[Finding]:
    """Scan the emitted HTML/JS/CSS (and JSON/RSC payloads) for references to other hosts.
    Returns the findings; an empty list means the export passes."""
    findings: list[Finding] = []
    for path in sorted(directory.rglob("*")):
        if not path.is_file() or path.suffix.lower() not in SCANNED_SUFFIXES:
            continue
        text = path.read_text(encoding="utf-8", errors="replace")
        rel = path.relative_to(directory).as_posix()
        findings.extend(audit_text(text, path.suffix.lower(), rel, extra_allowed))
    return findings


def format_findings(findings: list[Finding], limit: int = 50) -> str:
    lines = [f"  {f.file}: {f.host} ({f.reason}) …{f.excerpt}…" for f in findings[:limit]]
    if len(findings) > limit:
        lines.append(f"  … and {len(findings) - limit} more")
    return "\n".join(lines)


# --- build steps -----------------------------------------------------------------------------

def clone(repo: str, tag: str, dest: Path) -> str:
    run(["git", "-c", "advice.detachedHead=false", "clone", "--depth", "1", "--branch", tag,
         "--", repo, str(dest)])
    commit = run(["git", "-C", str(dest), "rev-parse", "HEAD"]).strip()
    known = KNOWN_COMMITS.get(tag)
    if known and commit != known:
        raise BuildError(f"tag {tag} points to {commit}, expected {known}. The tag was moved "
                         "upstream; check the changes before building.")
    if not known:
        log(f"warning: tag {tag} isn't the one this script was written for "
            f"({DEFAULT_TAG}); patches may fail")
    return commit


def install_and_build(src: Path) -> Path:
    env = build_env()
    yarn = sorted((src / ".yarn" / "releases").glob("yarn-*.cjs"))
    if yarn:
        run(["node", str(yarn[-1]), "install", "--frozen-lockfile", "--non-interactive",
             "--ignore-engines", "--network-timeout", "600000"], cwd=src, env=env)
    else:
        npm = shutil.which("npm")
        if not npm:
            raise BuildError("upstream has no vendored Yarn release and npm isn't installed")
        run([npm, "install", "--no-audit", "--no-fund"], cwd=src, env=env)
    next_bin = src / "node_modules" / "next" / "dist" / "bin" / "next"
    if not next_bin.is_file():
        raise BuildError("next isn't installed in node_modules")
    run(["node", str(next_bin), "build"], cwd=src, env=env)
    out = src / "out"
    if not out.is_dir():
        raise BuildError("the build produced no 'out' directory (static export failed)")
    return out


def export_locales(out: Path) -> list[str]:
    return sorted(p.stem for p in out.glob("*.html")
                  if re.fullmatch(r"[a-z]{2,3}(?:-[A-Za-z0-9]{2,8})?", p.stem))


def check_export(out: Path) -> list[str]:
    locales = export_locales(out)
    if "en" not in locales:
        raise BuildError("the export has no en.html page; the static export didn't work")
    if not (out / "en" / "calibrate.html").is_file():
        raise BuildError("the export has no en/calibrate.html page")
    # Leftovers that must not be served.
    for name in ("sw.js", "manifest.json", "manifest.webmanifest"):
        (out / name).unlink(missing_ok=True)
    for path in out.rglob("*.map"):
        path.unlink()
    return locales


def install_output(out: Path, src: Path, output: Path, info: dict) -> None:
    output.parent.mkdir(parents=True, exist_ok=True)
    staging = output.with_name(output.name + ".new")
    old = output.with_name(output.name + ".old")
    for p in (staging, old):
        if p.exists():
            shutil.rmtree(p)
    shutil.copytree(out, staging)
    license_src = src / "LICENSE"
    if not license_src.is_file():
        raise BuildError("upstream LICENSE file missing")
    shutil.copy2(license_src, staging / "LICENSE")
    (staging / BUILD_INFO_FILE).write_text(json.dumps(info, indent=2) + "\n",
                                           encoding="utf-8")
    if output.exists():
        output.rename(old)
    staging.rename(output)
    if old.exists():
        shutil.rmtree(old)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    tmp = Path(tempfile.mkdtemp(prefix="robeward-projector-"))
    try:
        check_prerequisites()
        src = tmp / "pattern-projector"
        log(f"cloning {args.repo} at {args.tag} into {src}")
        commit = clone(args.repo, args.tag, src)
        apply_patches(src)
        out = install_and_build(src)
        locales = check_export(out)
        log("auditing the export for external references")
        findings = audit(out, args.allow_host)
        if findings:
            raise BuildError(f"offline audit failed: {len(findings)} external reference(s):\n"
                             + format_findings(findings))
        info = {
            "name": "Pattern Projector",
            "repo": args.repo,
            "tag": args.tag,
            "commit": commit,
            "license": "MIT",
            "base_path": BASE_PATH,
            "locales": locales,
            "built_at": dt.datetime.now(dt.UTC).isoformat(timespec="seconds"),
        }
        install_output(out, src, args.output, info)
        log(f"done: {args.output} ({len(locales)} locales). Restarting Robe Ward isn't needed.")
        return 0
    except BuildError as exc:
        print(f"[build_projector] ERROR: {exc}", file=sys.stderr)
        return 1
    finally:
        if args.keep_temp:
            log(f"kept the temporary directory: {tmp}")
        else:
            shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    sys.exit(main())
