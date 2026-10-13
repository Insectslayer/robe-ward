"""scripts/build_projector.py: arguments, source patches and the offline audit (no git/npm)."""

import importlib.util
import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture(scope="module")
def bp():
    spec = importlib.util.spec_from_file_location("build_projector",
                                                  ROOT / "scripts" / "build_projector.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules["build_projector"] = module
    spec.loader.exec_module(module)
    return module


# --- arguments -------------------------------------------------------------------------------

def test_parse_args_defaults(bp):
    args = bp.parse_args([])
    assert args.tag == "v1.3.0" == bp.DEFAULT_TAG
    assert args.output == ROOT / "robeward" / "static" / "projector"
    assert args.keep_temp is False and args.allow_host == []
    assert args.repo.startswith("https://github.com/Pattern-Projector/")


def test_parse_args_options(bp, tmp_path):
    args = bp.parse_args(["--tag", "v1.2.1", "--output", str(tmp_path / "out"), "--keep-temp",
                          "--allow-host", "Example.NET", "--allow-host", "a.org"])
    assert args.tag == "v1.2.1" and args.output == tmp_path / "out"
    assert args.keep_temp and args.allow_host == ["example.net", "a.org"]


@pytest.mark.parametrize("tag", ["--upload-pack=x", "v1 2", ""])
def test_parse_args_rejects_bad_tag(bp, tag):
    with pytest.raises(SystemExit):
        bp.parse_args(["--tag", tag])


def test_node_version(bp):
    assert bp.parse_node_version("v22.22.2\n") == (22, 22)
    with pytest.raises(bp.BuildError):
        bp.parse_node_version("nope")


def test_missing_tools_fail_cleanly(bp, monkeypatch, tmp_path, capsys):
    monkeypatch.setattr(bp.shutil, "which", lambda name: None)
    out = tmp_path / "out"
    assert bp.main(["--output", str(out)]) == 1
    assert "missing required tools: git, node" in capsys.readouterr().err
    assert not out.exists()


def test_build_env_disables_telemetry(bp):
    env = bp.build_env()
    assert env["NEXT_TELEMETRY_DISABLED"] == "1" and env["CYPRESS_INSTALL_BINARY"] == "0"


# --- source patches (on excerpts of the upstream v1.3.0 files) --------------------------------

LAYOUT = '''import "./globals.css";

import { NextIntlClientProvider, useMessages } from "next-intl";
import { Inter } from "next/font/google";

import { GoogleAnalytics } from "@next/third-parties/google";

import type { Metadata } from "next";
const inter = Inter({ subsets: ["latin"] });

const APP_TITLE = "Pattern Projector";
const APP_URL = "https://www.patternprojector.com/";

export const metadata: Metadata = {
  metadataBase: new URL(APP_URL),
  description: "Calibrate your projector for sewing patterns",
  applicationName: APP_TITLE,
  title: APP_TITLE,
  manifest: "/manifest.json",
  formatDetection: {
    telephone: false,
  },
  openGraph: {
    type: "website",
    siteName: APP_TITLE,
    url: APP_URL,
  },
  twitter: {
    card: "summary",
    title: APP_TITLE,
  },
  themeColor: "#000",
};

export default function LocaleLayout({
  children,
  params: { locale },
}: {
  children: React.ReactNode;
  params: { locale: string };
}) {
  const messages = useMessages();

  return (
    <html lang={locale}>
      <body className={inter.className}>
        <NextIntlClientProvider locale={locale} messages={messages}>
          {children}
        </NextIntlClientProvider>
      </body>
      <GoogleAnalytics gaId="G-JP1MLBQSKC" />
    </html>
  );
}
'''

PAGE = '''export default function Home() {
  return (
    <main>
      <article>
        <div className="aspect-w-16 aspect-h-9">
          <iframe
            src={t("youTubeSrc")}
            title="YouTube video player"
            allowFullScreen
          ></iframe>
        </div>
        <div className="aspect-w-16 aspect-h-9">
          <iframe
            width="560"
            src="https://www.youtube.com/embed/EonY04Uu6gI?si=KcOn05_Cx4QZtUcF"
          ></iframe>
        </div>
        <a href="https://github.com/Pattern-Projector/pattern-projector">GitHub</a>
      </article>
      <script
        data-name="BMC-Widget"
        data-cfasync="false"
        src="https://cdnjs.buymeacoffee.com/1.0.0/widget.prod.min.js"
      ></script>
    </main>
  );
}
'''

TROUBLESHOOTING = '''      <Modal open={troubleshooting}>
        <ModalSubtitle>{t("dragCorners.title")}</ModalSubtitle>
        <div className="aspect-w-16 aspect-h-9 m-4">
          <iframe
            src="https://www.youtube.com/embed/EonY04Uu6gI?si=KcOn05_Cx4QZtUcF"
          ></iframe>
        </div>
        <ModalFigure src="/correct.jpg" caption={t("dragCorners.caption")} />
'''

MIDDLEWARE = '''import createMiddleware from "next-intl/middleware";

export const localeData = {
  cs: "Čeština",
  en: "English",
};

export const locales = Object.keys(localeData);

export default createMiddleware({
  locales: locales,
  defaultLocale: "en",
});

export const config = {
  matcher: ["/", "/(cs|en)/:path*", "/calibrate"],
};
'''


@pytest.fixture
def upstream(tmp_path):
    src = tmp_path / "pattern-projector"
    files = {
        "next.config.mjs": 'import withSerwistInit from "@serwist/next";\n'
                           'import createNextIntlPlugin from "next-intl/plugin";\n',
        "middleware.ts": MIDDLEWARE,
        "i18n.ts": 'import { locales } from "middleware";\n',
        "navigation.ts": "import { locales } from 'middleware';\n",
        "app/[locale]/layout.tsx": LAYOUT,
        "app/[locale]/page.tsx": PAGE,
        "app/[locale]/opengraph-image.png": "png",
        "app/_components/troubleshooting-button.tsx": TROUBLESHOOTING,
        "app/_components/language-switcher.tsx": 'import { localeData } from "middleware";\n',
        "app/_components/modal/modal-figure.tsx": "<Image\n        src={src}\n        width={480}",
        "app/sw.ts": "installSerwist({});\n",
        "app/manifest.js": "export default function manifest() {}\n",
        "messages/en.json": json.dumps({"HomePage": {"youTubeSrc": "https://www.youtube.com/x",
                                                     "title": "Hi"}}),
        "messages/cs.json": json.dumps({"HomePage": {"title": "Ahoj"}}),
        "LICENSE": "MIT License\n",
    }
    for rel, text in files.items():
        p = src / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8")
    return src


def test_patches_apply(bp, upstream):
    bp.apply_patches(upstream)
    cfg = (upstream / "next.config.mjs").read_text()
    assert 'output: "export"' in cfg and 'basePath: "/projector"' in cfg
    assert "unoptimized: true" in cfg and "Serwist" not in cfg.replace("(Serwist)", "")

    assert not (upstream / "middleware.ts").exists()
    data = (upstream / "locale-data.ts").read_text()
    assert 'cs: "Čeština"' in data and "export const locales" in data
    assert "createMiddleware" not in data
    for rel in ("i18n.ts", "navigation.ts", "app/_components/language-switcher.tsx"):
        assert 'from "locale-data"' in (upstream / rel).read_text()

    layout = (upstream / "app/[locale]/layout.tsx").read_text()
    for gone in ("GoogleAnalytics", "metadataBase", "openGraph", "twitter", "manifest"):
        assert gone not in layout
    assert "export function generateStaticParams()" in layout
    assert "export const dynamicParams = false;" in layout
    assert "  unstable_setRequestLocale(locale);\n  const messages = useMessages();" in layout
    assert 'themeColor: "#000"' in layout  # unrelated metadata kept

    page = (upstream / "app/[locale]/page.tsx").read_text()
    assert "iframe" not in page and "BMC-Widget" not in page and "buymeacoffee" not in page
    assert 'href="https://github.com/Pattern-Projector/pattern-projector"' in page
    trouble = (upstream / "app/_components/troubleshooting-button.tsx").read_text()
    assert "iframe" not in trouble and 'src="/correct.jpg"' in trouble
    figure = (upstream / "app/_components/modal/modal-figure.tsx").read_text()
    assert 'src={src.startsWith("/") ? "/projector" + src : src}' in figure

    for rel in ("app/sw.ts", "app/manifest.js", "app/[locale]/opengraph-image.png"):
        assert not (upstream / rel).exists()
    en = json.loads((upstream / "messages/en.json").read_text())
    assert en == {"HomePage": {"title": "Hi"}}


def test_patch_failure_is_reported(bp, upstream):
    (upstream / "app/[locale]/layout.tsx").write_text("export default function X() {}\n")
    with pytest.raises(bp.BuildError, match="patch doesn't apply"):
        bp.patch_layout(upstream)


def test_leftover_embed_is_reported(bp, upstream):
    extra = upstream / "app/_components/video.tsx"
    extra.write_text('<iframe src="https://player.vimeo.com/x"></iframe>')
    with pytest.raises(bp.BuildError, match="external embeds left in"):
        bp.patch_external_embeds(upstream)


# --- offline audit ---------------------------------------------------------------------------

def write(directory: Path, rel: str, text: str) -> None:
    p = directory / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8")


def test_audit_clean_export(bp, tmp_path):
    out = tmp_path / "out"
    write(out, "en.html", '<!DOCTYPE html><html><head><link rel="stylesheet" '
          'href="/projector/_next/static/css/a.css"></head><body>'
          '<!-- see https://tracker.example.net/ -->'
          '<a href="https://github.com/Pattern-Projector/pattern-projector">GitHub</a>'
          '<a href="https://www.buymeacoffee.com/patternprojector">Donate</a>'
          '<svg xmlns="http://www.w3.org/2000/svg"></svg>'
          '<script>self.__next_f.push([1,"https://youtu.be/TH8tY9BoxfM?t=0"])</script>'
          '</body></html>')
    write(out, "_next/static/chunks/main.js",
          '/*! For license information see https://unknown-license-host.example.net */\n'
          'var u=new URL(e,"http://n");throw Error("Minified React error; visit '
          'https://reactjs.org/docs/error-decoder.html?invariant="+e)')
    write(out, "_next/static/css/a.css",
          "/*! tailwindcss v3.3.3 | MIT License | https://tailwindcss.com */"
          "@font-face{src:url(/projector/_next/static/media/inter.woff2)}")
    write(out, "en.txt", '1:["$","a",null,{"href":"https://bit.ly/onepageguidetoprojectorsewing"}]')
    write(out, "image.png", "https://not-scanned.example.net")
    assert bp.audit(out) == []


@pytest.mark.parametrize("rel,text,host,reason", [
    ("en.html", '<script async src="https://www.googletagmanager.com/gtag/js?id=G-1"></script>',
     "www.googletagmanager.com", "external resource"),
    ("a.js", 'e.src="//www.googletagmanager.com/gtag/js"', "www.googletagmanager.com",
     "analytics"),
    ("a.js", 'fetch("https://vitals.vercel-insights.com/v1/vitals")',
     "vitals.vercel-insights.com", "analytics"),
    ("a.css", "@import url(https://fonts.googleapis.com/css2?family=Inter);",
     "fonts.googleapis.com", "external resource"),
    ("a.css", "body{background:url(https://images.example.net/bg.png)}",
     "images.example.net", "external resource"),
    ("en.html", '<img src="https://github.com/logo.png">', "github.com", "external resource"),
    ("en.html", '<iframe src="https://www.youtube.com/embed/x"></iframe>', "www.youtube.com",
     "external resource"),
    ("a.js", 'const api="https://api.unknown-service.io/v1"', "api.unknown-service.io",
     "not on the allowlist"),
    ("en.txt", '{"youTubeSrc":"https://www.youtube.com/embed/videoseries"}', "www.youtube.com",
     "analytics/embed"),
])
def test_audit_findings(bp, tmp_path, rel, text, host, reason):
    out = tmp_path / "out"
    write(out, rel, text)
    findings = bp.audit(out)
    assert findings, text
    assert any(f.host == host and reason in f.reason and f.file == rel for f in findings), \
        findings


def test_audit_allow_host(bp, tmp_path):
    out = tmp_path / "out"
    write(out, "a.js", 'const link="https://docs.example.net/help"')
    assert bp.audit(out)
    assert bp.audit(out, ["example.net"]) == []
    # Deny-listed hosts can't be allowed away.
    write(out, "b.js", 'const s="https://www.google-analytics.com/analytics.js"')
    assert [f.host for f in bp.audit(out, ["example.net", "google-analytics.com"])] == \
        ["www.google-analytics.com"]


def test_classify_host(bp):
    assert bp.classify_host("beta.patternprojector.com") is None
    assert bp.classify_host("localhost") is None and bp.classify_host("127.0.0.1") is None
    assert bp.classify_host("cdnjs.buymeacoffee.com") == "analytics/embed/CDN host"
    assert bp.classify_host("evilgithub.com") == "host not on the allowlist"


def test_install_output_replaces_previous_build(bp, tmp_path):
    out = tmp_path / "build-out"
    write(out, "en.html", "<html></html>")
    src = tmp_path / "src"
    write(src, "LICENSE", "MIT License\n")
    target = tmp_path / "static" / "projector"
    write(target, "stale.html", "old")
    bp.install_output(out, src, target, {"tag": "v1.3.0", "locales": ["en"]})
    assert sorted(p.name for p in target.iterdir()) == ["LICENSE", "en.html",
                                                        "robeward-build.json"]
    assert json.loads((target / "robeward-build.json").read_text())["tag"] == "v1.3.0"
    assert not target.with_name("projector.new").exists()
    assert not target.with_name("projector.old").exists()


def test_check_export(bp, tmp_path):
    out = tmp_path / "out"
    write(out, "en.html", "x")
    write(out, "cs.html", "x")
    write(out, "404.html", "x")
    write(out, "en/calibrate.html", "x")
    write(out, "sw.js", "x")
    write(out, "_next/static/chunks/a.js.map", "x")
    assert bp.check_export(out) == ["cs", "en"]
    assert not (out / "sw.js").exists() and not (out / "_next/static/chunks/a.js.map").exists()
    (out / "en.html").unlink()
    with pytest.raises(bp.BuildError):
        bp.check_export(out)
