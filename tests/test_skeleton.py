from decimal import Decimal

import pytest

from robeward import i18n, vocab
from robeward.db import migrate, sort_key


def test_migrations_and_seeds_idempotent(conn):
    version = conn.execute("PRAGMA user_version").fetchone()[0]
    assert version >= 1
    assert migrate(conn) == version
    from robeward import seeds

    seeds.apply(conn)  # second run adds nothing
    n_garments = conn.execute("SELECT count(*) FROM tags WHERE kind='garment_type'").fetchone()[0]
    assert n_garments == len(vocab.GARMENT_TYPES)
    eu = conn.execute("SELECT label FROM sizes JOIN size_systems s ON s.id = system_id "
                      "WHERE s.slug='eu_women' ORDER BY ordinal").fetchall()
    assert eu[0][0] == "30" and eu[-1][0] == "64"


def test_locale_collation(conn):
    rows = [r[0] for r in conn.execute(
        "SELECT x FROM (SELECT 'zebra' x UNION SELECT 'Šaty' UNION SELECT 'apple') "
        "ORDER BY x COLLATE LOCALE")]
    assert rows == ["apple", "Šaty", "zebra"]
    assert sort_key("Éclair") < sort_key("f")


def test_display_names_and_pseudo():
    assert vocab.display_name("garment_type", "dress", None) == "Dress"
    assert vocab.display_name("garment_type", "dress", "Gown") == "Gown"
    i18n.enable_pseudo_locale(True)
    with i18n.use_locale(i18n.PSEUDO_LOCALE):
        name = vocab.display_name("garment_type", "dress", None)
        assert name.startswith("[") and "Dress" not in name
        assert i18n.gettext("%(count)s files").count("%(count)s") == 1
        assert i18n.format_length(92.5) == "92,5 cm"


@pytest.mark.parametrize("text,expected", [
    ("92.5", Decimal("92.5")), ("92,5", Decimal("92.5")), (" 1 000 ", Decimal("1000")),
    ("", None), (None, None),
])
def test_parse_decimal(text, expected):
    assert i18n.parse_decimal_input(text) == expected


@pytest.mark.parametrize("bad", ["abc", "1,2,3", "1.2.3", "nan", "inf"])
def test_parse_decimal_invalid(bad):
    with pytest.raises(ValueError):
        i18n.parse_decimal_input(bad)


def test_negotiate():
    assert i18n.negotiate("auto", None, "cs-CZ,cs;q=0.9,en;q=0.5") == "en"
    assert i18n.negotiate("auto", "xx", None) == "en"
    i18n.enable_pseudo_locale(True)
    assert i18n.negotiate("auto", "en_XA", "en") == "en_XA"


def test_js_catalog_plurals():
    cat = i18n.js_catalog("en", ["Remove"], [("%(count)s file", "%(count)s files")])
    assert cat["messages"]["Remove"] == "Remove"
    assert cat["plurals"]["%(count)s file"] == {"one": "%(count)s file",
                                                "other": "%(count)s files"}


def test_home_page_and_headers(client):
    r = client.get("/")
    assert r.status_code == 200
    assert "default-src 'self'" in r.headers["content-security-policy"]
    assert '<html lang="en">' in r.text


def test_bad_host_rejected(client):
    r = client.get("/", headers={"host": "evil.example.com"})
    assert r.status_code == 400
    assert client.get("/", headers={"host": "192.168.1.20:8765"}).status_code == 200


def test_cross_origin_post_rejected(client):
    r = client.post("/lang", data={"lang": "en"}, headers={"origin": "http://evil.example.com"},
                    follow_redirects=False)
    assert r.status_code == 403
    r = client.post("/lang", data={"lang": "en"}, headers={"origin": "http://testserver"},
                    follow_redirects=False)
    assert r.status_code == 303


def test_lang_redirect_is_local_only(client):
    r = client.post("/lang", data={"lang": "en", "next": "//evil.example.com"},
                    follow_redirects=False)
    assert r.headers["location"] == "/"


def test_catalog_complete():
    from robeward.i18n_check import check_catalogs

    assert check_catalogs() == []


def test_allowed_host_with_port(tmp_path):
    from robeward.config import Config
    from robeward.web.app import _local_hostnames

    cfg = Config(data_dir=str(tmp_path), allowed_hosts=["NAS.local:8765", "[::1]:80"])
    names = _local_hostnames(cfg)
    assert "nas.local" in names and "::1" in names
