import pytest

from robeward import i18n, search, sizes, storage
from robeward.db import transaction
from robeward.models import ConflictError, NotFound, ValidationError, files, patterns, tags
from robeward.models.editor import FileEntry, PatternChanges, save_pattern
from tests.pdfs import A4, make_pdf


def _fields(name="Ella", **kw):
    return patterns.PatternFields(name=name, **kw)


def _system(conn, slug):
    return next(s for s in sizes.list_systems(conn) if s["slug"] == slug)


def _mtype(conn, slug):
    return next(m["id"] for m in sizes.list_measurement_types(conn) if m["slug"] == slug)


def _stage(config, tmp_path, name="Ella_Instructions.pdf", **kw):
    path = make_pdf(tmp_path / "src" / name, **kw)
    with path.open("rb") as f:
        return files.stage_pdf(config, f, name)


# --- tags ----------------------------------------------------------------------------------

def test_get_or_create_tag_matching(conn):
    with transaction(conn):
        dress = tags.get_or_create_tag(conn, "garment_type", "dress")
        assert tags.get_tag(conn, dress)["slug"] == "dress"
        assert tags.get_or_create_tag(conn, "garment_type", "  DRESS ") == dress
        assert tags.get_or_create_tag(conn, "garment_type", "t shirt") == \
            tags.find_tag(conn, "garment_type", "T-shirt")["id"]
        gown = tags.get_or_create_tag(conn, "garment_type", "Ballgown")
        assert tags.get_or_create_tag(conn, "garment_type", "ballgówn") == gown
        # Same name, other kind → a separate tag.
        assert tags.get_or_create_tag(conn, "general", "Ballgown") != gown
        with pytest.raises(ValidationError):
            tags.get_or_create_tag(conn, "general", "   ")


def test_builtin_matched_by_translation(conn, monkeypatch):
    # A built-in matches its display name in any available locale.
    monkeypatch.setattr("robeward.vocab.all_locale_names",
                        lambda vocab, slug: ["Dress", "Šaty"] if slug == "dress" else [])
    with transaction(conn):
        dress = tags.find_tag(conn, "garment_type", "dress")["id"]
        assert tags.get_or_create_tag(conn, "garment_type", "saty") == dress


def test_renamed_builtin_and_suggest(conn):
    with transaction(conn):
        conn.execute("UPDATE tags SET name = 'Gown' WHERE slug = 'dress'")
        gid = tags.get_or_create_tag(conn, "garment_type", "gown")
    assert tags.get_tag(conn, gid)["slug"] == "dress"
    names = [t["display_name"] for t in tags.suggest_tags(conn, "garment_type", "s")]
    assert names[0].lower().startswith("s")  # prefix matches first
    assert "Trousers" in names  # contains-matches follow


def test_resolve_and_set_pattern_tags(conn):
    with transaction(conn):
        pid = patterns.create_pattern(conn, _fields())
        audience_id = tags.find_tag(conn, "audience", "women")["id"]
        ids = tags.resolve_tag_refs(conn, "garment_type", ["Dress", "Top", "dress", audience_id])
        assert len(ids) == 2  # duplicate collapsed, wrong-kind id ignored
        tags.set_pattern_tags(conn, pid, "garment_type", ids)
        tags.set_pattern_tags(conn, pid, "audience", [audience_id])
        tags.set_pattern_tags(conn, pid, "garment_type", ids[:1])
    got = tags.pattern_tags(conn, pid)
    assert [t["display_name"] for t in got["garment_type"]] == ["Dress"]
    assert [t["display_name"] for t in got["audience"]] == ["Women"]


# --- sizes -----------------------------------------------------------------------------------

def test_expand_range(conn):
    eu = _system(conn, "eu_women")["sizes"]
    by = {s["label"]: s["id"] for s in eu}
    assert sizes.expand_range(eu, by["34"], by["40"]) == [by[x] for x in ("34", "36", "38", "40")]
    assert sizes.expand_range(eu, by["40"], by["34"]) == [by[x] for x in ("34", "36", "38", "40")]
    assert sizes.expand_range(eu, by["38"], by["38"]) == [by["38"]]
    with pytest.raises(ValueError):
        sizes.expand_range(eu, by["38"], -1)


def test_format_selection_and_summary(conn):
    eu = _system(conn, "eu_women")
    letter = _system(conn, "letter")
    ids = {s["label"]: s["id"] for s in eu["sizes"]}
    lt = {s["label"]: s["id"] for s in letter["sizes"]}
    assert sizes.format_selection(eu["sizes"], {ids[x] for x in ("34", "36", "38", "40")}) \
        == "34–40"
    assert sizes.format_selection(eu["sizes"], {ids[x] for x in ("34", "36", "40", "44", "46",
                                                                  "48")}) == "34, 36, 40, 44–48"
    with transaction(conn):
        pid = patterns.create_pattern(conn, _fields())
        other = patterns.create_pattern(conn, _fields("Empty"))
        sizes.set_pattern_sizes(conn, pid, [ids["34"], ids["36"], ids["38"], lt["S"], lt["L"]])
    summary = sizes.size_summaries(conn, [pid, other])
    assert summary[pid] == "EU women 34–38 · Letter sizes S, L"
    assert summary[other] == ""


def test_removing_size_drops_chart_rows(conn):
    eu = {s["label"]: s["id"] for s in _system(conn, "eu_women")["sizes"]}
    bust = _mtype(conn, "bust")
    with transaction(conn):
        pid = patterns.create_pattern(conn, _fields())
        sizes.set_pattern_sizes(conn, pid, [eu["36"], eu["38"]])
        sizes.set_chart(conn, pid, {(eu["36"], bust): 84.0, (eu["38"], bust): 88.0})
        with pytest.raises(ValidationError):  # not one of the pattern's sizes
            sizes.set_chart(conn, pid, {(eu["40"], bust): 92.0})
        with pytest.raises(ValidationError):
            sizes.set_chart(conn, pid, {(eu["36"], bust): 0})
        sizes.set_pattern_sizes(conn, pid, [eu["38"]])
    assert sizes.get_chart(conn, pid) == {(eu["38"], bust): 88.0}
    table = sizes.chart_table(conn, pid)
    assert [r["size"]["label"] for r in table["rows"]] == ["38"]
    assert [c["slug"] for c in table["columns"]] == ["bust"]


def test_create_size_system(conn):
    assert sizes.parse_size_labels("0, 2,4\n6;; 2") == ["0", "2", "4", "6"]
    with transaction(conn):
        sid = sizes.create_size_system(conn, " Named  Clothing ", ["0", "2", "4"])
    system = sizes.get_system(conn, sid)
    assert system["display_name"] == "Named Clothing"
    assert [s["label"] for s in system["sizes"]] == ["0", "2", "4"]
    bad = [("named clothing", ["1"], "name"), ("EU WOMEN", ["1"], "name"),
           ("X", [], "sizes"), ("Y", ["a", "A"], "sizes"), ("", ["1"], "name")]
    for name, labels, field in bad:
        with pytest.raises(ValidationError) as exc, transaction(conn):
            sizes.create_size_system(conn, name, labels)
        assert exc.value.field == field


def test_default_chart_columns(conn):
    base = [_mtype(conn, s) for s in ("bust", "waist", "hip")]
    assert sizes.default_chart_columns(conn, ["eu_women"]) == base
    assert sizes.default_chart_columns(conn, ["kids_height"]) == [_mtype(conn, "height"), *base]


# --- save_pattern, files, covers ---------------------------------------------------------------

def test_save_pattern_full(conn, config, tmp_path):
    meta = _stage(config, tmp_path)
    eu = {s["label"]: s["id"] for s in _system(conn, "eu_women")["sizes"]}
    bust = _mtype(conn, "bust")
    key = f"upload:{meta['upload_id']}"
    pid = save_pattern(conn, config, PatternChanges(
        fields=_fields(designer="Named", notes="lovely *linen*"),
        tags={"garment_type": ["Dress"], "audience": [], "general": ["Summer"]},
        files=[FileEntry(key, role=None, label="Booklet")],
        size_ids=[eu["36"], eu["38"]],
        chart={(eu["36"], bust): 84.0, (eu["40"], bust): 92.0},  # 40 isn't selected: dropped
        cover_source="auto", cover_file_key=key))
    row = patterns.get_pattern(conn, pid)
    fl = files.list_files(conn, pid)
    assert len(fl) == 1 and fl[0]["role"] == "instructions" and fl[0]["label"] == "Booklet"
    assert row["cover_file_id"] == fl[0]["id"]
    stored = storage.library_file(config, fl[0]["stored_path"])
    assert stored.is_file() and stored.name.startswith(f"{fl[0]['id']}-Ella_Instructions")
    assert stored.parent == storage.pattern_files_dir(config, pid)
    assert not storage.staging_dir(config, meta["upload_id"]).exists()
    assert sizes.get_chart(conn, pid) == {(eu["36"], bust): 84.0}
    assert files.find_duplicates(conn, meta["sha256"])[0]["pattern_id"] == pid


def test_save_rolls_back_files_on_error(conn, config, tmp_path):
    meta = _stage(config, tmp_path)
    with pytest.raises(ValidationError):
        save_pattern(conn, config, PatternChanges(
            fields=_fields(), files=[FileEntry(f"upload:{meta['upload_id']}", role="bogus")]))
    assert conn.execute("SELECT count(*) FROM patterns").fetchone()[0] == 0
    assert not any(p.is_file() for p in config.library_path.rglob("*"))
    # The staged upload is kept so the user can retry.
    assert files.staged_pdf_info(config, meta["upload_id"])["page_count"] == 1


def test_update_concurrency_and_file_ops(conn, config, tmp_path):
    a = _stage(config, tmp_path, "a.pdf", size_mm=A4)
    b = _stage(config, tmp_path, "b.pdf", size_mm=A4, pages=2)
    pid = save_pattern(conn, config, PatternChanges(
        fields=_fields(), files=[FileEntry(f"upload:{a['upload_id']}"),
                                 FileEntry(f"upload:{b['upload_id']}")]))
    stamp = patterns.get_pattern(conn, pid)["updated_at"]
    fa, fb = [r["id"] for r in files.list_files(conn, pid)]
    path_a = storage.library_file(config, files.get_file(conn, fa)["stored_path"])
    # Reorder, relabel b, remove a.
    save_pattern(conn, config, PatternChanges(
        fields=_fields("Renamed"), files=[FileEntry(f"file:{fb}", role="print", label="x")],
        remove_file_ids=[fa]), pattern_id=pid, expected_updated_at=stamp)
    rows = files.list_files(conn, pid)
    assert [(r["id"], r["role"], r["label"]) for r in rows] == [(fb, "print", "x")]
    assert not path_a.exists()
    new_stamp = patterns.get_pattern(conn, pid)["updated_at"]
    assert new_stamp > stamp
    with pytest.raises(ConflictError):
        save_pattern(conn, config, PatternChanges(fields=_fields("Stale")), pattern_id=pid,
                     expected_updated_at=stamp)
    assert patterns.get_pattern(conn, pid)["name"] == "Renamed"


def test_trash_restore_purge(conn, config, tmp_path):
    meta = _stage(config, tmp_path)
    pid = save_pattern(conn, config, PatternChanges(
        fields=_fields(), files=[FileEntry(f"upload:{meta['upload_id']}")]))
    patterns.trash_pattern(conn, pid)
    assert patterns.get_pattern(conn, pid) is None
    assert patterns.list_patterns(conn) == []
    assert [r["id"] for r in patterns.list_patterns(conn, deleted=True)] == [pid]
    assert conn.execute("SELECT count(*) FROM patterns_fts").fetchone()[0] == 0
    patterns.restore_pattern(conn, pid)
    assert patterns.get_pattern(conn, pid) is not None
    assert storage.pattern_dir(config, pid).is_dir()
    with pytest.raises(NotFound):  # only patterns in the trash can be purged
        patterns.purge_pattern(conn, config, pid)
    assert patterns.get_pattern(conn, pid) is not None
    patterns.trash_pattern(conn, pid)
    patterns.purge_pattern(conn, config, pid)
    assert patterns.get_pattern(conn, pid, include_deleted=True) is None
    assert not storage.pattern_dir(config, pid).exists()
    assert conn.execute("SELECT count(*) FROM pattern_files").fetchone()[0] == 0


def test_purge_trash_keeps_patterns_restored_meanwhile(conn, config, monkeypatch):
    a = save_pattern(conn, config, PatternChanges(fields=_fields("A")))
    b = save_pattern(conn, config, PatternChanges(fields=_fields("B")))
    patterns.trash_pattern(conn, a)
    patterns.trash_pattern(conn, b)
    real = patterns.purge_pattern

    def restore_b_first(conn, config, pid):  # B is restored on another device meanwhile
        patterns.restore_pattern(conn, b)
        return real(conn, config, pid)

    monkeypatch.setattr(patterns, "purge_pattern", restore_b_first)
    assert patterns.purge_trash(conn, config) == 1
    assert patterns.get_pattern(conn, a, include_deleted=True) is None
    assert patterns.get_pattern(conn, b)["name"] == "B"


def test_ids_are_never_reused(conn, config, tmp_path):
    """Pattern and file ids name directories and immutable-cached URLs, so ids of
    purged patterns and removed files must not come back (SQLite would reuse them)."""
    def add(name):
        meta = _stage(config, tmp_path, name)
        return save_pattern(conn, config, PatternChanges(
            fields=_fields(), files=[FileEntry(f"upload:{meta['upload_id']}")]))

    pid = add("a.pdf")
    fid = files.list_files(conn, pid)[0]["id"]
    patterns.trash_pattern(conn, pid)
    patterns.purge_pattern(conn, config, pid)
    pid2 = add("b.pdf")
    fid2 = files.list_files(conn, pid2)[0]["id"]
    assert pid2 > pid and fid2 > fid
    meta = _stage(config, tmp_path, "c.pdf")
    save_pattern(conn, config, PatternChanges(
        fields=_fields(), files=[FileEntry(f"upload:{meta['upload_id']}")],
        remove_file_ids=[fid2]), pattern_id=pid2)
    assert [r["id"] for r in files.list_files(conn, pid2)] == [fid2 + 1]


# --- search index ------------------------------------------------------------------------------

def _fts(conn, query):
    return [r[0] for r in conn.execute(
        "SELECT rowid FROM patterns_fts WHERE patterns_fts MATCH ? ORDER BY rowid", (query,))]


def test_fts_sync(conn, config):
    pid = save_pattern(conn, config, PatternChanges(
        fields=_fields("Šaty Ella", designer="Named", fabrics="linen", notes="easy sew"),
        tags={"garment_type": ["Dress"], "general": ["Vintage"]}))
    assert _fts(conn, "saty") == [pid]  # diacritics removed
    assert _fts(conn, "linen") == [pid]
    assert _fts(conn, "tag_names:dress") == [pid]
    assert _fts(conn, "vintage") == [pid]
    save_pattern(conn, config, PatternChanges(fields=_fields("Coat"), tags={"general": []}),
                 pattern_id=pid)
    assert _fts(conn, "saty") == [] and _fts(conn, "vintage") == []
    assert _fts(conn, "dress") == [pid]  # kinds not in `tags` are left unchanged
    conn.execute("DELETE FROM patterns_fts")
    assert search.reindex_all(conn) == 1
    assert _fts(conn, "coat") == [pid]


def test_index_locale_sync(conn, config):
    assert search.sync_index_locale(conn, config) is True  # first run records the locale
    assert search.sync_index_locale(conn, config) is False
    assert search.index_locale(conn) == i18n.available_locales()[0]


def test_reindex_cli(config, conn, monkeypatch, capsys):
    from robeward.__main__ import main

    save_pattern(conn, config, PatternChanges(fields=_fields("Coat")))
    conn.execute("DELETE FROM patterns_fts")
    monkeypatch.setenv("ROBEWARD_DATA_DIR", str(config.data_path))
    monkeypatch.setenv("ROBEWARD_CONFIG", str(config.data_path / "none.toml"))
    assert main(["reindex"]) == 0
    assert "Indexed 1 patterns" in capsys.readouterr().out
    assert _fts(conn, "coat")
