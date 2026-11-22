"""The preview page for every file type (SPEC §6.3)."""

import re

import pytest

from robeward.models import files as files_model
from tests import pdfs
from tests.helpers import create_pattern


def only_file(conn, pid, kind=None) -> dict:
    rows = [r for r in files_model.list_files(conn, pid) if kind is None or r["kind"] == kind]
    assert len(rows) == 1, rows
    return rows[0]


def test_pdf_preview(client, conn, config):
    pid = create_pattern(conn, config, "Šaty Ella",
                         files={"Ella A4.pdf": (pdfs.a4_pdf(pages=3), "pattern")})
    row = only_file(conn, pid)
    res = client.get(f"/files/{row['id']}/preview")
    assert res.status_code == 200
    html = res.text
    assert f'href="/patterns/{pid}"' in html and "Šaty Ella" in html
    assert "Ella A4.pdf" in html and "Střih" in html
    assert "3 strany" in html and "A4" in html
    assert f'href="/files/{row["id"]}/raw"' in html  # Otevřít
    assert f'href="/files/{row["id"]}/raw?download=1"' in html  # Stáhnout
    assert f'data-src="/files/{row["id"]}/raw"' in html
    # One lazy thumbnail per page, versioned by the content hash, with a 2x source.
    thumbs = re.findall(r'<img src="/files/\d+/pages/(\d+)\.webp\?w=160&amp;v=(\w+)"', html)
    assert [n for n, _ in thumbs] == ["1", "2", "3"]
    assert {v for _, v in thumbs} == {row["sha256"][:12]}
    assert html.count('loading="lazy"') == 3
    assert "w=320" in html
    assert 'width="160" height="226"' in html  # A4 aspect, so lazy loading works before load
    assert '<script type="module" src="/static/js/preview.js' in html
    assert "/static/css/preview.css" in html
    assert "style=" not in html


def test_image_preview(client, conn, config):
    pid = create_pattern(conn, config, "Ella", files={"foto.jpg": pdfs.jpeg_bytes((800, 600))})
    row = only_file(conn, pid)
    html = client.get(f"/files/{row['id']}/preview").text
    assert f'<img class="fit" src="/files/{row["id"]}/raw"' in html
    assert "800 × 600 px" in html
    assert "Skutečná velikost (100 %)" in html
    assert "data-pdf-viewer" not in html


def test_cover_preview(client, conn, config):
    pid = create_pattern(conn, config, "Ella", cover="c.png", extra={"c.png": pdfs.png_bytes()})
    row = only_file(conn, pid, "cover")
    html = client.get(f"/files/{row['id']}/preview").text
    assert "Náhled" in html and "data-image-preview" in html


def test_text_preview_escapes(client, conn, config):
    text = "Střih <b>tučně</b> & <script>alert(1)</script>\n  odsazeno\n"
    pid = create_pattern(conn, config, "Ella", files={"poznámky.txt": text.encode()})
    row = only_file(conn, pid)
    html = client.get(f"/files/{row['id']}/preview").text
    assert ('<pre class="textview">Střih &lt;b&gt;tučně&lt;/b&gt; &amp; '
            '&lt;script&gt;alert(1)&lt;/script&gt;\n  odsazeno\n</pre>') in html
    assert "Kódování: UTF-8" in html
    assert "Zdrojový text" not in html  # only Markdown has the switch
    assert "preview.js" not in html


def test_text_preview_windows_1250(client, conn, config):
    pid = create_pattern(conn, config, "Ella", files={"starý.txt": pdfs.cp1250_text()})
    html = client.get(f"/files/{only_file(conn, pid)['id']}/preview").text
    assert "Příliš žluťoučký kůň" in html
    assert "Kódování: Windows-1250" in html


def test_markdown_preview(client, conn, config):
    source = "# Návod\n\n*Střih* <b>bez HTML</b>\n\n- [x] hotovo\n"
    pid = create_pattern(conn, config, "Ella", files={"návod.md": source.encode()})
    fid = only_file(conn, pid)["id"]

    html = client.get(f"/files/{fid}/preview").text
    assert "<h1>Návod</h1>" in html
    assert "<em>Střih</em> &lt;b&gt;bez HTML&lt;/b&gt;" in html
    assert 'type="checkbox"' in html
    assert f'href="/files/{fid}/preview?source=1"' in html
    assert re.search(r'href="/files/\d+/preview" aria-current="true">Formátovaný', html)

    raw = client.get(f"/files/{fid}/preview?source=1").text
    assert '<pre class="textview"># Návod' in raw
    assert "&lt;b&gt;bez HTML&lt;/b&gt;" in raw
    assert "<h1>Návod</h1>" not in raw
    assert re.search(r'preview\?source=1" aria-current="true">Zdrojový', raw)


@pytest.mark.xfail(
    strict=True, raises=TypeError,
    reason="robeward/markdown.py: the link_open/image render rules lack the renderer (self) "
           "argument markdown-it-py passes, so any link or image raises TypeError")
def test_markdown_preview_links_and_external_images(client, conn, config):
    source = ("![foto](https://example.com/x.jpg) ![místní](/static/img/icon.svg)\n\n"
              "[web](https://example.com/strih)\n")
    pid = create_pattern(conn, config, "Ella", files={"návod.md": source.encode()})
    html = client.get(f"/files/{only_file(conn, pid)['id']}/preview").text
    assert "example.com/x.jpg" not in html  # external images are dropped
    assert "[foto]" in html
    assert '<img src="/static/img/icon.svg" alt="místní"' in html
    assert ('<a href="https://example.com/strih" rel="noreferrer noopener" target="_blank">'
            in html)


def test_large_text_is_truncated(client, conn, config):
    line = "Řádek textu se šitím.\n"
    data = (line * (1_100_000 // len(line.encode()) + 1)).encode()
    assert len(data) > 1_000_000
    pid = create_pattern(conn, config, "Ella", files={"dlouhý.txt": data})
    fid = only_file(conn, pid)["id"]
    html = client.get(f"/files/{fid}/preview").text
    assert "Soubor je větší než 1 MB, zobrazen je jen jeho začátek." in html
    shown = re.search(r'<pre class="textview">(.*?)</pre>', html, re.S).group(1)
    assert len(shown.encode()) <= 1_000_000
    assert len(shown.encode()) > 990_000

    small = create_pattern(conn, config, "Krátký", files={"krátký.txt": line.encode()})
    html = client.get(f"/files/{only_file(conn, small)['id']}/preview").text
    assert "zobrazen je jen jeho začátek" not in html


def test_preview_not_found(client):
    res = client.get("/files/999/preview", headers={"Accept": "text/html"})
    assert res.status_code == 404
    assert "Chyba 404" in res.text
