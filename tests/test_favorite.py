from tests.helpers import create_pattern


def test_favorite_toggle_htmx_and_redirect(client, conn, config):
    pid = create_pattern(conn, config, "Ella")
    resp = client.post(f"/patterns/{pid}/favorite", headers={"hx-request": "true"})
    assert resp.status_code == 200 and "★" in resp.text
    resp = client.post(f"/patterns/{pid}/favorite", follow_redirects=False)
    assert resp.status_code == 303
    assert conn.execute("SELECT is_favorite FROM patterns WHERE id=?", (pid,)).fetchone()[0] == 0
    assert client.post("/patterns/9999/favorite").status_code == 404
