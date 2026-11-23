from robeward.models import patterns
from tests.helpers import create_pattern, sample_pattern

HTML = {"accept": "text/html"}


def _deleted_at(conn, pid):
    row = conn.execute("SELECT deleted_at FROM patterns WHERE id = ?", (pid,)).fetchone()
    return row[0] if row else "gone"


def test_delete_redirects_to_library_with_undo(client, conn, config):
    pid = create_pattern(conn, config, "Ella")
    resp = client.post(f"/patterns/{pid}/delete", follow_redirects=False)
    assert resp.status_code == 303 and resp.headers["location"] == "/"
    assert resp.cookies.get("rw_flash") == f"trashed:{pid}"
    assert _deleted_at(conn, pid) is not None
    page = client.get("/")
    assert "Střih byl přesunut do koše." in page.text
    assert f'action="/patterns/{pid}/restore"' in page.text
    # Already in the trash: nothing to delete.
    assert client.post(f"/patterns/{pid}/delete").status_code == 404
    assert client.post("/patterns/999/delete").status_code == 404


def test_undo_restores_and_returns_to_referer(client, conn, config):
    pid = create_pattern(conn, config, "Ella")
    client.post(f"/patterns/{pid}/delete")
    resp = client.post(f"/patterns/{pid}/restore", headers={"referer": "http://localhost/?q=ella"},
                       follow_redirects=False)
    assert resp.status_code == 303 and resp.headers["location"] == "/?q=ella"
    assert resp.cookies.get("rw_flash") == "restored"
    assert _deleted_at(conn, pid) is None
    # Without a (local) referer: back to the detail page; restoring twice is harmless.
    resp = client.post(f"/patterns/{pid}/restore", headers={"referer": "http://evil.example/x"},
                       follow_redirects=False)
    assert resp.headers["location"] == f"/patterns/{pid}"
    assert client.post("/patterns/999/restore").status_code == 404


def test_purge_only_from_trash(client, conn, config):
    pid = sample_pattern(conn, config)
    pattern_dir = config.library_dir / str(pid)
    assert pattern_dir.is_dir()
    assert client.post(f"/patterns/{pid}/purge").status_code == 404
    assert _deleted_at(conn, pid) is None
    client.post(f"/patterns/{pid}/delete")
    resp = client.post(f"/patterns/{pid}/purge", follow_redirects=False)
    assert resp.status_code == 303 and resp.headers["location"] == "/trash"
    assert resp.cookies.get("rw_flash") == "purged"
    assert _deleted_at(conn, pid) == "gone"
    assert not pattern_dir.exists()
    assert client.post(f"/patterns/{pid}/purge").status_code == 404


def test_trash_page_lists_deleted_patterns(client, conn, config):
    page = client.get("/trash")
    assert page.status_code == 200 and "Koš je prázdný." in page.text
    first = sample_pattern(conn, config, "Ella")
    second = create_pattern(conn, config, "Bára")
    active = create_pattern(conn, config, "Aktivní")
    patterns.trash(conn, first)
    patterns.trash(conn, second)
    page = client.get("/trash")
    assert "Ella" in page.text and "Bára" in page.text and "Aktivní" not in page.text
    assert "2\xa0střihy" in page.text
    assert "3\xa0soubory" in page.text  # Ella's files without the cover
    assert f"/patterns/{first}/cover.webp?w=160" in page.text
    assert f'action="/patterns/{first}/restore"' in page.text
    assert f'action="/patterns/{second}/purge"' in page.text
    assert '<details class="confirm">' in page.text
    assert f'action="/patterns/{active}/purge"' not in page.text


def test_empty_trash(client, conn, config):
    keep = create_pattern(conn, config, "Zůstane")
    gone = [create_pattern(conn, config, name) for name in ("A", "B")]
    for pid in gone:
        patterns.trash(conn, pid)
    resp = client.post("/trash/empty", follow_redirects=False)
    assert resp.status_code == 303 and resp.headers["location"] == "/trash"
    assert resp.cookies.get("rw_flash") == "trash_emptied"
    assert [_deleted_at(conn, pid) for pid in gone] == ["gone", "gone"]
    assert _deleted_at(conn, keep) is None


def test_detail_of_trashed_pattern_shows_banner(client, conn, config):
    pid = sample_pattern(conn, config)
    patterns.trash(conn, pid)
    page = client.get(f"/patterns/{pid}", headers=HTML)
    assert page.status_code == 200
    assert "Tento střih je v koši" in page.text
    assert f'action="/patterns/{pid}/restore"' in page.text
    assert f'action="/patterns/{pid}/purge"' in page.text
    assert f'href="/patterns/{pid}/edit"' not in page.text
    assert client.get(f"/patterns/{pid}/edit", headers=HTML).status_code == 404
