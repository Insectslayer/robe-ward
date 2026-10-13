"""Preview page, the Project dialog and serving the local Pattern Projector build."""

import base64
import hashlib
import json
import re

import pytest

from robeward import projector, storage
from robeward.models import files as files_model
from tests.pdfs import A0
from tests.test_pattern_routes import create, upload

INLINE = 'self.__next_f.push([1,"hello"])'


def sha(text: str) -> str:
    return "'sha256-" + base64.b64encode(hashlib.sha256(text.encode()).digest()).decode() + "'"


@pytest.fixture
def export_dir(tmp_path, config):
    """A fake Pattern Projector static export, as scripts/build_projector.py leaves it."""
    d = tmp_path / "projector"
    (d / "en").mkdir(parents=True)
    (d / "cs").mkdir()
    (d / "_next" / "static" / "chunks").mkdir(parents=True)
    page = ('<!DOCTYPE html><html><head><script src="/projector/_next/static/chunks/app.js" '
            f'async></script></head><body><script>{INLINE}</script></body></html>')
    for rel in ("en.html", "cs.html", "en/calibrate.html", "cs/calibrate.html"):
        (d / rel).write_text(page.replace("hello", rel), encoding="utf-8")
    (d / "404.html").write_text("<html><body>Not found</body></html>", encoding="utf-8")
    (d / "_next/static/chunks/app.js").write_text("console.log(1)", encoding="utf-8")
    (d / "LICENSE").write_text("MIT License\n\nCopyright (c) 2024 Courtney Pattison\n",
                               encoding="utf-8")
    (d / projector.BUILD_INFO_FILE).write_text(json.dumps(
        {"tag": "v1.3.0", "locales": ["cs", "en"]}), encoding="utf-8")
    (tmp_path / "secret.txt").write_text("secret", encoding="utf-8")
    config.projector_dir = str(d)
    return d


@pytest.fixture
def no_projector(tmp_path, config):
    config.projector_dir = str(tmp_path / "not-built")


def file_id_of(conn, pid):
    return files_model.list_files(conn, pid)[0]["id"]


# --- preview -----------------------------------------------------------------------------

def test_preview_page(client, conn, config, tmp_path, no_projector):
    pid, _ = create(client, tmp_path, conn)
    fid = file_id_of(conn, pid)
    r = client.get(f"/files/{fid}/preview")
    assert r.status_code == 200
    html = r.text
    assert re.search(r'<script type="module" src="[^"]*/static/js/preview\.js">', html)
    assert f'data-pdf-url="/files/{fid}/raw"' in html
    assert 'data-page-count="1"' in html
    assert f'src="/files/{fid}/pages/1.webp?w=160"' in html and 'loading="lazy"' in html
    assert f'href="/patterns/{pid}"' in html
    assert f'href="/files/{fid}/raw?download=1"' in html
    assert 'class="small js-project' in html and f'data-file-id="{fid}"' in html
    assert "<dialog" in html and "/static/js/projector.js" in html
    # The page's own scripts are external; the CSP stays strict.
    assert "'unsafe-eval'" not in r.headers["content-security-policy"]
    assert re.search(r"<script(?![^>]*\bsrc=)(?![^>]*application/json)[^>]*>", html) is None


def test_preview_multi_page_a0(client, conn, tmp_path, no_projector):
    up = upload(client, tmp_path, "Coat_A0.pdf", size_mm=A0, pages=3)
    r = client.post("/patterns", data={"name": "Coat", "file_key": [up["key"]],
                                       f"file_role:{up['key']}": "copyshop",
                                       "cover_source": "auto"}, follow_redirects=False)
    pid = int(r.headers["location"].rsplit("/", 1)[1])
    fid = file_id_of(conn, pid)
    html = client.get(f"/files/{fid}/preview").text
    assert 'data-page-count="3"' in html
    for n in (1, 2, 3):
        assert f"/files/{fid}/pages/{n}.webp?w=160" in html
    # Thumbnail size from the A0 aspect ratio.
    assert 'width="160" height="226"' in html
    assert "js-project primary" in html  # highlighted for copyshop files
    thumb = client.get(f"/files/{fid}/pages/3.webp?w=160")
    assert thumb.status_code == 200 and thumb.headers["content-type"] == "image/webp"


def test_preview_404(client):
    assert client.get("/files/999/preview").status_code == 404


def test_vendored_pdfjs_served(client):
    for name in ("pdf.min.mjs", "pdf.worker.min.mjs"):
        r = client.get(f"/static/vendor/pdfjs/{name}")
        assert r.status_code == 200
        assert "javascript" in r.headers["content-type"]


# --- Project dialog ------------------------------------------------------------------------

def test_project_dialog_not_built(client, conn, config, tmp_path, no_projector):
    pid, _ = create(client, tmp_path, conn)
    row = files_model.list_files(conn, pid)[0]
    html = client.get(f"/patterns/{pid}").text
    path = str(storage.library_file(config, row["stored_path"]))
    assert f'data-file-path="{path}"' in html
    assert 'data-file-role="Instructions"' in html
    assert 'data-built="false"' in html
    assert projector.BUILD_COMMAND in html
    assert "Open Pattern Projector" not in html
    assert client.get("/projector/").status_code == 404
    assert projector.BUILD_COMMAND in client.get("/projector/en/calibrate").text
    assert "Pattern Projector" not in client.get("/about").text


def test_project_dialog_built(client, conn, tmp_path, export_dir):
    pid, _ = create(client, tmp_path, conn)
    html = client.get(f"/patterns/{pid}").text
    assert 'data-built="true"' in html
    assert 'data-projector-url="/projector/en/calibrate"' in html
    assert "Open Pattern Projector" in html
    assert projector.BUILD_COMMAND not in html
    # The upstream locale follows Robe Ward's (cs isn't a Robe Ward locale yet, so "en").
    st = projector.status(client.app.state.config)
    assert st.url("cs_CZ") == "/projector/cs/calibrate"
    assert st.url("de") == "/projector/en/calibrate"


def test_about_attribution(client, export_dir):
    html = client.get("/about").text
    assert "Pattern Projector" in html and "v1.3.0" in html
    assert "Copyright (c) 2024 Courtney Pattison" in html


# --- serving /projector/ ------------------------------------------------------------------

def test_projector_redirects(client, export_dir):
    r = client.get("/projector", follow_redirects=False)
    assert r.status_code == 307 and r.headers["location"] == "/projector/"
    r = client.get("/projector/", follow_redirects=False)
    assert r.status_code == 307 and r.headers["location"] == "/projector/en"
    # Upstream links to /calibrate without a locale (its middleware used to redirect).
    r = client.get("/projector/calibrate?x=1", follow_redirects=False)
    assert r.headers["location"] == "/projector/en/calibrate?x=1"


def test_projector_pages_and_csp(client, export_dir):
    r = client.get("/projector/en/calibrate")
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/html")
    csp = r.headers["content-security-policy"]
    script_src = next(d for d in csp.split("; ") if d.startswith("script-src"))
    assert sha(INLINE.replace("hello", "en/calibrate.html")) in script_src
    assert "'unsafe-inline'" not in script_src and "'unsafe-eval'" not in csp
    assert "connect-src 'self'" in csp and "default-src 'self'" in csp
    assert "frame-src 'none'" in csp
    assert "http" not in csp  # no external hosts
    assert r.headers["cache-control"] == "no-cache"
    # The app's own pages keep their strict policy.
    assert "sha256" not in client.get("/").headers["content-security-policy"]

    assert client.get("/projector/cs").status_code == 200
    assert client.get("/projector/en/").status_code == 200
    js = client.get("/projector/_next/static/chunks/app.js")
    assert js.status_code == 200 and "javascript" in js.headers["content-type"]
    assert "immutable" in js.headers["cache-control"]
    assert "sha256" not in js.headers["content-security-policy"]


def test_projector_not_found_and_traversal(client, export_dir):
    r = client.get("/projector/en/nothing")
    assert r.status_code == 404 and "Not found" in r.text
    assert client.get("/projector/en/missing.js").status_code == 404
    for bad in ("/projector/../secret.txt", "/projector/%2e%2e/secret.txt",
                "/projector/en/..%2F..%2Fsecret.txt"):
        r = client.get(bad)
        assert "secret" not in r.text


def test_resolve_refuses_symlink_escape(tmp_path):
    root = tmp_path / "root"
    root.mkdir()
    (tmp_path / "outside.html").write_text("x")
    (root / "link.html").symlink_to(tmp_path / "outside.html")
    (root / "ok.html").write_text("ok")
    assert projector.resolve(root, "link") is None
    assert projector.resolve(root, "ok") == (root / "ok.html").resolve()
    assert projector.resolve(root, "../outside.html") is None


def test_inline_script_hashes():
    html = ('<script src="/a.js"></script><script>a()</script>\n'
            '<SCRIPT type="text/javascript">b()</SCRIPT><script>a()</script>')
    assert projector.inline_script_hashes(html) == [sha("a()"), sha("b()")]


def test_status_scans_locales_without_build_info(tmp_path, config):
    d = tmp_path / "p"
    (d / "de").mkdir(parents=True)
    (d / "de" / "index.html").write_text("x")
    (d / "en.html").write_text("x")
    (d / "_next").mkdir()
    config.projector_dir = str(d)
    st = projector.status(config)
    assert st.built and st.locales == ("de", "en")
    config.projector_dir = str(tmp_path / "missing")
    assert not projector.status(config).built
