"""``robeward import`` (SPEC §6.5 CLI)."""

import pytest

from robeward import db
from robeward.__main__ import main
from robeward.models import ValidationError
from robeward.models import patterns as patterns_model
from tests import pdfs


@pytest.fixture
def env(tmp_path, monkeypatch):
    data = tmp_path / "data"
    monkeypatch.setenv("ROBEWARD_DATA_DIR", str(data))
    monkeypatch.setenv("ROBEWARD_CONFIG", str(tmp_path / "config.toml"))
    return data


@pytest.fixture
def collection(tmp_path):
    root = tmp_path / "src" / "Střihy"
    files = {
        "Named/Ella/Ella_navod.pdf": pdfs.a4_pdf(),
        "Named/Ella/A0/Ella_A0.pdf": pdfs.a0_pdf(),
        "Named/Kalle/Kalle.pdf": pdfs.a4_pdf(pages=2),
        "Named/Kalle/cover.jpg": pdfs.jpeg_bytes(),
        "Ella2/A0/a.pdf": pdfs.a0_pdf(pages=2),
        "Ella2/A4/b.pdf": pdfs.a4_pdf(pages=3),
        "Doplňky.pdf": pdfs.letter_pdf(),
        ".DS_Store": b"x",
        ".git/config.pdf": b"x",
        "readme.exe": b"MZ",
    }
    for rel, data in files.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
    (root / "Balík.zip").write_bytes(pdfs.zip_bytes({
        "Jana/navod.pdf": pdfs.a4_pdf(pages=4), "Jana/strih.pdf": pdfs.letter_pdf(pages=2),
        "Petr/p.pdf": pdfs.a4_pdf(pages=5)}))
    return root


def connect(data_dir):
    return db.open_database(data_dir / "robeward.sqlite3")


def pattern_names(data_dir):
    conn = connect(data_dir)
    try:
        return sorted(r[0] for r in conn.execute("SELECT name FROM patterns"))
    finally:
        conn.close()


def test_dry_run(env, collection, capsys):
    assert main(["import", str(collection), "--dry-run"]) == 0
    out = capsys.readouterr().out
    assert "Střihy/  rozdělit podle složek (výchozí)" in out
    assert "Named/  rozdělit podle složek (odhad)" in out
    assert "Ella/  jeden střih (odhad) → „Ella“" in out
    assert "Ella2/  rozdělit podle složek (odhad)" in out
    assert "Balík.zip/  rozdělit podle složek (odhad)" in out
    assert "náhled: cover.jpg" in out
    assert "Střihy/.DS_Store: skrytý nebo systémový soubor" in out
    assert "Střihy/.git: skrytý nebo systémový soubor" in out
    assert "Střihy/readme.exe: nepodporovaný typ souboru" in out
    assert "nic se neimportovalo: 7 střihů k importu" in out
    assert pattern_names(env) == []
    assert not any((env / "staging").iterdir())


def test_overrides(env, collection, capsys):
    args = ["import", str(collection), "--dry-run", "--single", "Ella2", "--split",
            "Named/Ella", "--single", "Balík.zip"]
    assert main(args) == 0
    out = capsys.readouterr().out
    assert "Ella2/  jeden střih → „Ella2“" in out
    assert "Ella/  rozdělit podle složek" in out
    assert "Balík.zip/  jeden střih → „Balík“" in out
    assert main(["import", str(collection), "--dry-run", "--single", "."]) == 0
    assert "Střihy/  jeden střih → „Střihy“  (10 souborů" in capsys.readouterr().out
    assert main(["import", str(collection), "--dry-run", "--single", "Nic"]) == 2
    assert "„Nic“ v importu není" in capsys.readouterr().err
    assert main(["import", str(collection / "nope")]) == 2


def test_import_and_rerun(env, collection, capsys, monkeypatch):
    real_create = patterns_model.create

    def flaky(conn, config, data, *args, **kwargs):
        if data.name == "Kalle":
            raise ValidationError({"name": "Simulovaná chyba."})
        return real_create(conn, config, data, *args, **kwargs)

    monkeypatch.setattr(patterns_model, "create", flaky)
    args = ["import", str(collection), "--single", "Ella2", "--audience", "ženy",
            "--garment-type", "dress", "--tag", "Import"]
    assert main(args) == 1
    out = capsys.readouterr().out
    assert "✗ Kalle: Simulovaná chyba." in out
    assert "5 importováno, 1 selhal" in out
    assert pattern_names(env) == ["Doplňky", "Ella", "Ella2", "Jana", "Petr"]
    conn = connect(env)
    try:
        ella = conn.execute("SELECT id FROM patterns WHERE name = 'Ella'").fetchone()[0]
        detail = patterns_model.detail(conn, ella)
    finally:
        conn.close()
    assert {k: [t["name"] for t in v] for k, v in detail["tags"].items() if v} == {
        "garment_type": ["Šaty"], "audience": ["Ženy"], "general": ["Import"]}
    assert detail["cover"] is not None
    assert not any((env / "staging").iterdir())

    # Running the same command again imports only the failed row.
    monkeypatch.setattr(patterns_model, "create", real_create)
    assert main(args) == 0
    out = capsys.readouterr().out
    assert "✓ Kalle → střih č." in out
    assert "1 importován, 0 selhalo, 5 přeskočeno" in out
    assert len(pattern_names(env)) == 6


def test_no_cover_and_duplicates(env, collection, capsys):
    folder = collection / "Named" / "Kalle"
    assert main(["import", str(folder), "--no-cover", "--single", "."]) == 0
    conn = connect(env)
    try:
        (pid,) = [r[0] for r in conn.execute("SELECT id FROM patterns")]
        assert patterns_model.detail(conn, pid)["cover"] is None
    finally:
        conn.close()
    capsys.readouterr()
    assert main(["import", str(folder), "--single", ".", "--dry-run"]) == 0
    assert "duplicitní (Kalle), přeskočí se" in capsys.readouterr().out
    assert main(["import", str(folder), "--single", ".", "--allow-duplicates"]) == 0
    assert pattern_names(env) == ["Kalle", "Kalle"]
