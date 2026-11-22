from robeward.markdown import render


def test_links_images_and_html():
    html = render("[a](https://example.com) [b](/patterns/1) ![x](https://evil/x.png) "
                  "![y](/static/img/icon.svg) <b>html</b> [js](javascript:alert(1))")
    assert 'href="https://example.com" rel="noreferrer noopener"' in html
    assert '<a href="/patterns/1">' in html
    assert "evil" not in html and "[x]" in html
    assert 'src="/static/img/icon.svg"' in html
    assert "&lt;b&gt;" in html
    assert 'href="javascript' not in html


def test_gfm_extensions():
    html = render("- [ ] úkol\n- [x] hotovo\n\n~~škrt~~\n\n| a | b |\n|---|---|\n| 1 | 2 |")
    assert "task-list-item" in html and "<s>škrt</s>" in html and "<table>" in html
