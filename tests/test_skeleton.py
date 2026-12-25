import json
import re
import sqlite3

import pytest

from robeward import czech, db, storage
from robeward.config import ConfigError, load_config
from robeward.web.render import fmt_date, fmt_filesize, fmt_num, plural


def test_migrations_and_seeds(conn):
    assert conn.execute("PRAGMA user_version").fetchone()[0] >= 1
    assert conn.execute("PRAGMA foreign_keys").fetchone()[0] == 1
    assert conn.execute("SELECT count(*) FROM colors").fetchone()[0] == 10
    kinds = dict(conn.execute("SELECT kind, count(*) FROM tags GROUP BY kind").fetchall())
    assert kinds == {"garment_type": 22, "audience": 8, "fabric": 14}
    eu = [r[0] for r in conn.execute(
        "SELECT label FROM sizes WHERE kind = 'EU' ORDER BY sort_order")]
    assert eu[0] == "30" and eu[-1] == "66" and len(eu) == 19
    us = [r[0] for r in conn.execute(
        "SELECT label FROM sizes WHERE kind = 'US' ORDER BY sort_order")]
    assert us[:3] == ["00", "0", "2"] and us[-1] == "30"
    kids = [r[0] for r in conn.execute(
        "SELECT label FROM sizes WHERE kind = 'Dětské' ORDER BY sort_order")]
    assert kids[0] == "50" and kids[-1] == "176"


def test_migrate_is_idempotent(conn):
    version = conn.execute("PRAGMA user_version").fetchone()[0]
    assert db.migrate(conn) == version


def test_one_cover_per_pattern(conn):
    now = db.now()
    conn.execute("INSERT INTO patterns (name, created_at, updated_at) VALUES ('x', ?, ?)",
                 (now, now))
    pid = conn.execute("SELECT id FROM patterns").fetchone()[0]
    insert = ("INSERT INTO pattern_files (pattern_id, kind, stored_path, added_at) "
              "VALUES (?, ?, ?, ?)")
    conn.execute(insert, (pid, "cover", "a.webp", now))
    conn.execute(insert, (pid, "pattern", "b.pdf", now))
    conn.execute(insert, (pid, "pattern", "c.pdf", now))
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute(insert, (pid, "cover", "d.webp", now))


def test_cascade_on_purge(conn):
    now = db.now()
    conn.execute("INSERT INTO patterns (name, created_at, updated_at) VALUES ('x', ?, ?)",
                 (now, now))
    pid = conn.execute("SELECT id FROM patterns").fetchone()[0]
    conn.execute("INSERT INTO pattern_tags VALUES (?, 1)", (pid,))
    conn.execute("INSERT INTO pattern_sizes VALUES (?, 1)", (pid,))
    conn.execute("DELETE FROM patterns WHERE id = ?", (pid,))
    assert conn.execute("SELECT count(*) FROM pattern_tags").fetchone()[0] == 0
    assert conn.execute("SELECT count(*) FROM pattern_sizes").fetchone()[0] == 0


def test_transaction_rolls_back(conn):
    with pytest.raises(RuntimeError), db.transaction(conn):
        conn.execute("INSERT INTO colors (slug, name, sort_order) VALUES ('x', 'X', 99)")
        raise RuntimeError
    assert conn.execute("SELECT count(*) FROM colors WHERE slug = 'x'").fetchone()[0] == 0


def test_czech_collation(conn):
    words = ["žena", "chata", "hrad", "cukr", "čaj", "Ámos", "auto", "šaty", "sukně", "ihla",
             "řeka", "rak", "10", "2"]
    ordered = [r[0] for r in conn.execute(
        "SELECT value FROM json_each(?) ORDER BY value COLLATE LOCALE", (json.dumps(words),))]
    assert ordered == ["10", "2", "Ámos", "auto", "cukr", "čaj", "hrad", "chata", "ihla", "rak",
                       "řeka", "sukně", "šaty", "žena"]
    assert czech.fold("Šaty ") == czech.fold("saty") == "saty"
    assert conn.execute("SELECT fold('Ženy')").fetchone()[0] == "zeny"


def test_sanitize_filename():
    assert storage.sanitize_filename("../../etc/passwd") == "passwd"
    assert storage.sanitize_filename('a<b>:c?.pdf') == "a_b__c_.pdf"
    assert storage.sanitize_filename("CON.txt") == "_CON.txt"
    long = storage.sanitize_filename("x" * 200 + ".pdf")
    assert len(long) == 80 and long.endswith(".pdf")
    assert storage.sanitize_filename("   ") == "soubor"


def test_formatting():
    assert fmt_num(2.4) == "2,4"
    assert fmt_num(12345) == "12 345"
    assert fmt_filesize(1536) == "1,5 kB"
    assert plural(1, "vzor", "vzory", "vzorů") == "1 vzor"
    assert plural(3, "vzor", "vzory", "vzorů") == "3 vzory"
    assert plural(5, "vzor", "vzory", "vzorů") == "5 vzorů"
    assert re.fullmatch(r"\d+\. \d+\. 2026", fmt_date("2026-11-22T10:00:00+00:00"))


def test_config_unknown_key(tmp_path):
    path = tmp_path / "config.toml"
    path.write_text('hots = "x"\n', encoding="utf-8")
    with pytest.raises(ConfigError):
        load_config(path)


def test_config_env_data_dir(tmp_path, monkeypatch):
    monkeypatch.setenv("ROBEWARD_DATA_DIR", str(tmp_path / "d"))
    cfg = load_config(tmp_path / "missing.toml")
    assert cfg.data_path == tmp_path / "d"


def test_pages_and_headers(client):
    resp = client.get("/")
    assert resp.status_code == 200
    assert "Knihovna" in resp.text
    assert "default-src 'self'" in resp.headers["content-security-policy"]
    assert resp.headers["x-content-type-options"] == "nosniff"
    assert client.get("/about").status_code == 200
    assert client.get("/nope", headers={"accept": "text/html"}).status_code == 404


def test_host_check(client):
    assert client.get("/", headers={"host": "evil.example"}).status_code == 400
    assert client.get("/", headers={"host": "192.168.1.5:8765"}).status_code == 200


def test_cross_site_post_rejected(client):
    resp = client.post("/about", headers={"origin": "http://evil.example"})
    assert resp.status_code == 403
    resp = client.post("/about", headers={"sec-fetch-site": "cross-site"})
    assert resp.status_code == 403


def test_no_external_resources(client):
    html = client.get("/").text
    for url in re.findall(r'(?:src|href)="([^"]+)"', html):
        assert not url.startswith(("http:", "https:", "//")), url


def test_static_files_are_revalidated(client):
    """An updated stylesheet must show up without a forced reload."""
    first = client.get("/static/css/app.css")
    assert first.headers["cache-control"] == "no-cache"
    again = client.get("/static/css/app.css", headers={"if-none-match": first.headers["etag"]})
    assert again.status_code == 304 and again.headers["cache-control"] == "no-cache"
