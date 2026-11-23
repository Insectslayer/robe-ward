"""Bulk-import grouping (SPEC §6.5): tree, guessed modes, rows, edits and the overlay."""

from robeward import importer
from robeward.importer import SINGLE, SPLIT, ImportState, group_files, propose


def picked(*paths, uploads=None):
    uploads = uploads or {}
    return [{"path": p, "size": 100, "upload": uploads.get(p)} for p in paths]


def staged(sid, rel_path, type_="pdf", kind="pattern", name=None, duplicates=None,
           imported=None):
    return {"id": sid, "rel_path": rel_path, "original_name": name or rel_path.rsplit("/", 1)[-1],
            "type": type_, "suggested_kind": kind, "size_bytes": 10,
            "duplicates": duplicates or [], "imported_pattern": imported}


def uploaded(path, sid, **kw):
    """Upload result of a plain file."""
    return {"files": [staged(sid, path, **kw)], "skipped": [], "error": None}


def rows_of(proposal):
    return {r.key: r for r in proposal.rows}


def names(proposal):
    return [r.name for r in proposal.rows]


def file_paths(row):
    return [rf.file.path for rf in row.files]


# --- tree and skipping ----------------------------------------------------------------------


def test_tree_roots_loose_files_and_skipped():
    tree = group_files(picked(
        "Střihy/Named/Ella/Ella_navod.pdf",
        "Střihy/.DS_Store",
        "Střihy/Named/._Ella.pdf",
        "Střihy/Thumbs.db",
        "Střihy/.git/x.pdf",
        "Střihy/readme.exe",
        "Střihy/Prázdná/obrázek.psd",
        "volny.pdf",
        "../evil.pdf",
    ))
    assert tree.top.child_nodes()[0].kind == "root"
    assert set(tree.nodes) == {"", "Střihy", "Střihy/Named", "Střihy/Named/Ella"}
    assert [f.path for f in tree.top.files] == ["volny.pdf"]
    skipped = {s["path"]: s["reason"] for s in tree.skipped}
    assert skipped["Střihy/.DS_Store"] == importer.SKIP_HIDDEN
    assert skipped["Střihy/Named/._Ella.pdf"] == importer.SKIP_HIDDEN
    assert skipped["Střihy/Thumbs.db"] == importer.SKIP_HIDDEN
    assert skipped["Střihy/.git/x.pdf"] == importer.SKIP_HIDDEN
    assert skipped["Střihy/readme.exe"] == importer.SKIP_UNSUPPORTED
    assert skipped["Střihy/Prázdná/obrázek.psd"] == importer.SKIP_UNSUPPORTED
    assert skipped["../evil.pdf"] == importer.SKIP_UNSAFE
    # Empty folders are pruned; everything supported is to be uploaded.
    assert tree.upload == ["Střihy/Named/Ella/Ella_navod.pdf", "volny.pdf"]


def test_paths_are_normalised():
    tree = group_files(picked("/Střihy\\Ella\\a.pdf", "Stríhy/Ella/b.pdf"))
    assert "Střihy/Ella" in tree.nodes
    assert {f.path for f in tree.nodes["Střihy/Ella"].files} == {"Střihy/Ella/a.pdf"}


def test_kind_is_suggested_from_the_name_before_upload():
    tree = group_files(picked("Ella/Ella-navod-A4.pdf", "Ella/cover.jpg", "Ella/A0.pdf"))
    kinds = {f.name: (f.type, f.suggested_kind) for f in tree.nodes["Ella"].files}
    assert kinds == {"Ella-navod-A4.pdf": ("pdf", "instructions"),
                     "cover.jpg": ("jpeg", "other"), "A0.pdf": ("pdf", "pattern")}


# --- guessed modes (the spec's examples) ------------------------------------------------------


def test_spec_example_collection():
    """``Střihy/Named/Ella/…`` and ``Named/Kalle/…``: Named split, Ella and Kalle patterns."""
    tree = group_files(picked(
        "Střihy/Named/Ella/Ella_navod.pdf",
        "Střihy/Named/Ella/A0/Ella_A0.pdf",
        "Střihy/Named/Kalle/Kalle.pdf",
    ))
    assert importer.guess_mode(tree.nodes["Střihy/Named"]) == SPLIT
    assert importer.guess_mode(tree.nodes["Střihy/Named/Ella"]) == SINGLE
    assert importer.guess_mode(tree.nodes["Střihy/Named/Kalle"]) == SINGLE
    proposal = propose(tree)
    rows = rows_of(proposal)
    assert list(rows) == ["Střihy/Named/Ella", "Střihy/Named/Kalle"]
    assert file_paths(rows["Střihy/Named/Ella"]) == ["Střihy/Named/Ella/Ella_navod.pdf",
                                                     "Střihy/Named/Ella/A0/Ella_A0.pdf"]
    # Display list: roots and split nodes as heads, indented by depth.
    heads = [(i["path"], i["depth"], i["mode"]) for i in proposal.items if i["type"] == "node"]
    assert heads == [("Střihy", 0, SPLIT), ("Střihy/Named", 1, SPLIT)]
    ella = next(i for i in proposal.items if i.get("key") == "Střihy/Named/Ella")
    assert ella["depth"] == 2 and ella["switch"]["mode"] == SINGLE
    assert ella["switch"]["guessed"] == SINGLE and not ella["switch"]["chosen"]


def test_spec_example_files_plus_folder_is_one_pattern():
    tree = group_files(picked("Ella/Ella_navod.pdf", "Ella/A0/Ella_A0.pdf"))
    node = tree.nodes["Ella"]
    assert node.kind == "root"
    assert importer.guess_mode(node) == SINGLE
    # Roots still start split: the loose file and the A0 folder are rows of their own.
    assert names(propose(tree)) == ["A0", "Ella_navod"]
    # One click on the root's switch makes it one pattern named after the folder.
    state, _ = importer.switch_mode(tree, ImportState(), "Ella")
    assert names(propose(tree, state)) == ["Ella"]
    assert len(propose(tree, state).rows[0].files) == 2


def test_spec_example_a0_a4_is_guessed_split():
    tree = group_files(picked("Named/Ella/A0/a.pdf", "Named/Ella/A4/b.pdf",
                              "Named/Kalle/k.pdf"))
    assert importer.guess_mode(tree.nodes["Named/Ella"]) == SPLIT
    rows = rows_of(propose(tree))
    assert list(rows) == ["Named/Ella/A0", "Named/Ella/A4", "Named/Kalle"]
    # ... and needs one click to fix.
    state, _ = importer.switch_mode(tree, ImportState(), "Named/Ella")
    assert list(rows_of(propose(tree, state))) == ["Named/Ella", "Named/Kalle"]


def test_single_folder_chain_looks_through():
    tree = group_files(picked("R/Kolekce/2024/Ella/a.pdf", "R/Kolekce/2024/Kalle/b.pdf",
                              "R/Jen/Jedna/Slozka/x.pdf"))
    # Kolekce holds only 2024, which holds two folders: split all the way down.
    assert importer.guess_mode(tree.nodes["R/Kolekce"]) == SPLIT
    assert importer.guess_mode(tree.nodes["R/Kolekce/2024"]) == SPLIT
    # Jen → Jedna → Slozka with files: one pattern named after the outer folder.
    assert importer.guess_mode(tree.nodes["R/Jen"]) == SINGLE
    assert names(propose(tree)) == ["Jen", "Ella", "Kalle"]


def test_folders_without_files_of_their_own_but_one_file_is_single():
    tree = group_files(picked("R/Ella/a.pdf", "R/Ella/A0/b.pdf", "R/Ella/A4/c.pdf"))
    assert importer.guess_mode(tree.nodes["R/Ella"]) == SINGLE


# --- switching, edits and the overlay ---------------------------------------------------------


def collection():
    return group_files(picked(
        "Střihy/Named/Ella/Ella_navod.pdf",
        "Střihy/Named/Ella/A0/Ella_A0.pdf",
        "Střihy/Named/Ella/A4/Ella_A4.pdf",
        "Střihy/Named/Kalle/Kalle.pdf",
        "Střihy/Named/Kalle/cover.jpg",
        "Střihy/Doplňky.pdf",
    ))


def test_switch_is_its_own_undo():
    tree = collection()
    before = [r.key for r in propose(tree).rows]
    state, _ = importer.switch_mode(tree, ImportState(), "Střihy/Named/Ella")
    split = [r.key for r in propose(tree, state).rows]
    assert split == ["Střihy/Named/Ella/A0", "Střihy/Named/Ella/A4",
                     "Střihy/Named/Ella/Ella_navod.pdf", "Střihy/Named/Kalle",
                     "Střihy/Doplňky.pdf"]
    state, _ = importer.switch_mode(tree, state, "Střihy/Named/Ella")
    assert [r.key for r in propose(tree, state).rows] == before
    # Switching the root to one pattern collapses everything into one row.
    state, _ = importer.switch_mode(tree, state, "Střihy", SINGLE)
    (row,) = propose(tree, state).rows
    assert row.name == "Střihy" and len(row.files) == 6


def test_edits_survive_regrouping():
    tree = collection()
    state = ImportState(
        files={"Střihy/Named/Ella/A0/Ella_A0.pdf": {"kind": "other", "import": False}},
        rows={"Střihy/Named/Ella": {"name": "Ella šaty",
                                    "cover": "Střihy/Named/Ella/A4/Ella_A4.pdf",
                                    "tags": {"garment_type": {"add": ["Šaty"]}}}},
    )
    row = rows_of(propose(tree, state))["Střihy/Named/Ella"]
    assert row.name == "Ella šaty" and row.cover == "Střihy/Named/Ella/A4/Ella_A4.pdf"
    assert row.tags["garment_type"] == ["Šaty"]
    a0 = next(rf for rf in row.files if rf.file.name == "Ella_A0.pdf")
    assert a0.kind == "other" and not a0.included
    # Split Ella: the row disappears, the file edit travels with the file.
    state, _ = importer.switch_mode(tree, state, "Střihy/Named/Ella")
    rows = rows_of(propose(tree, state))
    assert "Střihy/Named/Ella" not in rows
    a0_row = rows["Střihy/Named/Ella/A0"]
    assert a0_row.files[0].kind == "other" and not a0_row.files[0].included
    assert a0_row.status == importer.EXCLUDED  # no ticked file
    # Back to one pattern: the row has its name, tags and cover again.
    state, _ = importer.switch_mode(tree, state, "Střihy/Named/Ella")
    row = rows_of(propose(tree, state))["Střihy/Named/Ella"]
    assert row.name == "Ella šaty" and row.tags["garment_type"] == ["Šaty"]
    assert row.cover == "Střihy/Named/Ella/A4/Ella_A4.pdf"


def test_merge_and_split_out():
    tree = collection()
    state = ImportState(merges=[{"into": "Střihy/Named/Kalle", "rows": ["Střihy/Doplňky.pdf"]}],
                        split_out=["Střihy/Named/Ella/A4/Ella_A4.pdf"])
    proposal = propose(tree, state)
    rows = rows_of(proposal)
    assert list(rows) == ["Střihy/Named/Ella", "Střihy/Named/Ella/A4/Ella_A4.pdf",
                          "Střihy/Named/Kalle"]
    assert rows["Střihy/Named/Ella/A4/Ella_A4.pdf"].origin == "split"
    assert rows["Střihy/Named/Ella/A4/Ella_A4.pdf"].name == "Ella_A4"
    assert "Střihy/Named/Ella/A4/Ella_A4.pdf" not in file_paths(rows["Střihy/Named/Ella"])
    kalle = rows["Střihy/Named/Kalle"]
    assert "Střihy/Doplňky.pdf" in file_paths(kalle) and kalle.merged == ["Střihy/Doplňky.pdf"]
    # Overlay counts are shown on the switches.
    switches = {i["path"]: i for i in proposal.items if i["type"] == "node"}
    assert switches["Střihy"]["overlays"] == 2
    assert switches["Střihy/Named"]["overlays"] == 2
    assert rows["Střihy/Named/Ella"].switch["overlays"] == 1


def test_switching_clears_the_overlay_in_its_subtree_only():
    tree = collection()
    state = ImportState(merges=[{"into": "Střihy/Named/Kalle", "rows": ["Střihy/Doplňky.pdf"]}],
                        split_out=["Střihy/Named/Ella/A4/Ella_A4.pdf"])
    cleared, removed = importer.switch_mode(tree, state, "Střihy/Named/Ella")
    assert removed == 1
    assert cleared.split_out == [] and cleared.merges == state.merges
    cleared, removed = importer.clear_overlay(state, "Střihy")
    assert removed == 2 and not cleared.merges and not cleared.split_out


def test_stale_overlay_is_ignored():
    tree = collection()
    state = ImportState(merges=[{"into": "nope", "rows": ["Střihy/Doplňky.pdf"]}],
                        split_out=["Střihy/Doplňky.pdf", "missing.pdf"])
    assert [r.key for r in propose(tree, state).rows] == [r.key for r in propose(tree).rows]


def test_defaults_and_tag_edits():
    tree = collection()
    state = ImportState(
        defaults={"audience": ["Ženy"], "general": ["import"]},
        rows={"Střihy/Named/Kalle": {"tags": {"audience": {"add": ["Muži"], "remove": ["ženy"]},
                                              "general": {"add": ["IMPORT", "léto"]}}}},
    )
    rows = rows_of(propose(tree, state))
    assert rows["Střihy/Named/Ella"].tags == {"garment_type": [], "audience": ["Ženy"],
                                              "fabric": [], "general": ["import"]}
    assert rows["Střihy/Named/Kalle"].tags["audience"] == ["Muži"]
    assert rows["Střihy/Named/Kalle"].tags["general"] == ["import", "léto"]


def test_exclude_row():
    tree = collection()
    state = ImportState(rows={"Střihy/Doplňky.pdf": {"excluded": True}})
    row = rows_of(propose(tree, state))["Střihy/Doplňky.pdf"]
    assert row.status == importer.EXCLUDED and row.excluded


# --- uploads, statuses and covers -------------------------------------------------------------


def test_status_follows_uploads_and_commit_spec():
    paths = ("Ella/navod.pdf", "Ella/A0/strih.pdf", "Ella/cover.jpg")
    uploads = {
        "Ella/navod.pdf": uploaded("Ella/navod.pdf", "a" * 32, kind="instructions"),
        "Ella/A0/strih.pdf": uploaded("Ella/A0/strih.pdf", "b" * 32),
    }
    state = ImportState(modes={"Ella": SINGLE})
    tree = group_files(picked(*paths, uploads=uploads))
    (row,) = propose(tree, state).rows
    assert row.status == importer.PENDING
    assert tree.upload == ["Ella/cover.jpg"]
    # "Jen jako náhled": the cover isn't imported but must still be uploaded.
    state.files["Ella/cover.jpg"] = {"import": False}
    (row,) = propose(tree, state).rows
    assert row.cover == "Ella/cover.jpg" and row.status == importer.PENDING
    uploads["Ella/cover.jpg"] = uploaded("Ella/cover.jpg", "c" * 32, type_="jpeg", kind="other")
    tree = group_files(picked(*paths, uploads=uploads))
    proposal = propose(tree, state)
    (row,) = proposal.rows
    assert row.status == importer.READY
    data = proposal.items[0]
    assert data["cover_only"] is True
    assert {o["path"]: o["imported"] for o in data["cover_options"]} == {
        "Ella/A0/strih.pdf": True, "Ella/cover.jpg": False, "Ella/navod.pdf": True}
    assert row.commit_spec() == {
        "key": "Ella", "name": "Ella",
        "tags": {"garment_type": [], "audience": [], "fabric": [], "general": []},
        "files": [{"staged_id": "a" * 32, "kind": "instructions"},
                  {"staged_id": "b" * 32, "kind": "pattern"}],
        "cover": {"staged_id": "c" * 32},
    }


def test_cover_choice_and_no_cover():
    tree = group_files(picked("Ella/navod.pdf", "Ella/b.png", "Ella/a.jpg", "Ella/x.txt"))
    state = ImportState(modes={"Ella": SINGLE})
    (row,) = propose(tree, state).rows
    assert row.cover == row.cover_default == "Ella/a.jpg"  # first image by name
    state.rows["Ella"] = {"cover": ""}
    assert propose(tree, state).rows[0].cover is None
    state.rows["Ella"] = {"cover": "Ella/x.txt"}  # not a cover source: falls back
    assert propose(tree, state).rows[0].cover == "Ella/a.jpg"


def test_duplicates_start_unticked_and_rejected_files():
    dup = [{"pattern_id": 3, "pattern_name": "Ella", "in_trash": False}]
    uploads = {
        "Ella/a.pdf": uploaded("Ella/a.pdf", "a" * 32, duplicates=dup),
        "Ella/b.pdf": {"files": [], "skipped": [], "error": "PDF je poškozený."},
    }
    tree = group_files(picked("Ella/a.pdf", "Ella/b.pdf", uploads=uploads))
    state = ImportState(modes={"Ella": SINGLE})
    (row,) = propose(tree, state).rows
    a, b = row.files
    assert not a.included and a.file.duplicates == dup
    assert not b.included and b.file.error == "PDF je poškozený."
    assert row.status == importer.EXCLUDED
    assert tree.upload == []
    # Ticking the duplicate makes the row importable; --allow-duplicates does it for all.
    state.files["Ella/a.pdf"] = {"import": True}
    assert propose(tree, state).rows[0].status == importer.READY
    allow = ImportState(modes={"Ella": SINGLE}, allow_duplicates=True)
    assert propose(tree, allow).rows[0].status == importer.READY


def test_invalid_kind_edit_falls_back():
    uploads = {"a.png": uploaded("a.png", "a" * 32, type_="png", kind="other")}
    tree = group_files(picked("a.png", uploads=uploads))
    state = ImportState(files={"a.png": {"kind": "pattern"}})
    (row,) = propose(tree, state).rows
    assert row.files[0].kind == "other"
    assert row.as_dict()["files"][0]["accepted_kinds"] == ["instructions", "other"]


def test_imported_files_make_the_row_done():
    uploads = {"a.pdf": uploaded("a.pdf", "a" * 32, imported=7)}
    (row,) = propose(group_files(picked("a.pdf", uploads=uploads))).rows
    assert row.status == importer.DONE and row.pattern_id == 7


# --- archives ---------------------------------------------------------------------------------


def archive_upload(path, contents, skipped=()):
    """Upload result of an archive at ``path``: contents relative to the archive."""
    folder = path.rsplit("/", 1)[0] + "/" if "/" in path else ""
    stem = importer.file_stem(path.rsplit("/", 1)[-1])
    files = [staged(f"{'d' * 32}.{n}", f"{folder}{stem}/{rel}",
                    type_="jpeg" if rel.endswith(".jpg") else "pdf")
             for n, rel in enumerate(contents, start=1)]
    return {"files": files, "skipped": [{"name": f"{folder}{stem}/{s}", "reason": "x"}
                                        for s in skipped], "error": None}


def test_archive_is_pending_until_uploaded():
    tree = group_files(picked("Named/Ella.zip", "Named/Kalle/k.pdf"))
    node = tree.nodes["Named/Ella.zip"]
    assert node.kind == "archive" and node.name == "Ella" and node.pending
    assert tree.upload == ["Named/Ella.zip", "Named/Kalle/k.pdf"]
    proposal = propose(tree)
    rows = rows_of(proposal)
    ella = rows["Named/Ella.zip"]
    assert ella.name == "Ella" and ella.status == importer.PENDING
    assert ella.files[0].file.placeholder
    assert ella.switch["pending"] and ella.switch["mode"] is None


def test_archive_contents_fill_in_with_a_guessed_mode():
    uploads = {"Named/Ella.zip": archive_upload(
        "Named/Ella.zip", ["A0/a.pdf", "A4/b.pdf"], skipped=["readme.exe"])}
    tree = group_files(picked("Named/Ella.zip", "Named/Kalle/k.pdf", uploads=uploads))
    node = tree.nodes["Named/Ella.zip"]
    assert not node.pending
    assert {f.path for f in tree.nodes["Named/Ella.zip/A0"].files} == {"Named/Ella.zip/A0/a.pdf"}
    assert importer.guess_mode(node) == SPLIT  # A0 + A4 with no files of its own
    assert {"path": "Named/Ella.zip/readme.exe", "reason": "x"} in tree.skipped
    assert tree.upload == ["Named/Kalle/k.pdf"]
    # The CLI-style override by the archive's path makes it one pattern named after the stem.
    state = ImportState(modes={"Named/Ella.zip": SINGLE})
    row = rows_of(propose(tree, state))["Named/Ella.zip"]
    assert row.name == "Ella" and len(row.files) == 2
    assert all(rf.file.source == "Named/Ella.zip" for rf in row.files)
    assert [rf.as_dict(row.node)["rel"] for rf in row.files] == ["A0/a.pdf", "A4/b.pdf"]


def test_top_level_archive_is_guessed_not_a_root():
    uploads = {"Ella.zip": archive_upload("Ella.zip", ["navod.pdf", "A0/a.pdf"])}
    tree = group_files(picked("Ella.zip", uploads=uploads))
    assert tree.nodes["Ella.zip"].kind == "archive"
    assert names(propose(tree)) == ["Ella"]


def test_rejected_archive_is_a_file_with_an_error():
    uploads = {"Ella.zip": {"files": [], "skipped": [], "error": "Archiv je zašifrovaný."}}
    tree = group_files(picked("Ella.zip", uploads=uploads))
    (row,) = propose(tree).rows
    assert row.files[0].file.error == "Archiv je zašifrovaný."
    assert row.status == importer.EXCLUDED and tree.upload == []


def test_a_file_named_like_an_archive_that_is_not_one():
    uploads = {"x.zip": uploaded("x.zip", "a" * 32)}
    tree = group_files(picked("x.zip", uploads=uploads))
    assert [f.path for f in tree.top.files] == ["x.zip"]


# --- state parsing ----------------------------------------------------------------------------


def test_state_from_json_drops_garbage():
    state = ImportState.from_json({
        "modes": {"a": "single", "b": "bogus", "c": 1},
        "files": {"a.pdf": {"kind": "pattern", "import": "yes"}, "b": "x"},
        "rows": {"a": {"name": "N", "cover": 3, "excluded": True,
                       "tags": {"general": {"add": ["x", 5, None], "remove": "y"},
                                "evil": {"add": ["z"]}}}},
        "merges": [{"into": "a", "rows": ["b"]}, {"rows": ["c"]}, "x"],
        "split_out": ["a", "a", 3],
        "defaults": {"audience": ["Ženy", "ženy", " "], "nope": ["x"]},
        "allow_duplicates": "true",
    })
    assert state.modes == {"a": "single"}
    assert state.files == {"a.pdf": {"kind": "pattern"}}
    assert state.rows == {"a": {"name": "N", "excluded": True,
                                "tags": {"general": {"add": ["x", "5"], "remove": ["y"]}}}}
    assert state.merges == [{"into": "a", "rows": ["b"]}]
    assert state.split_out == ["a", "3"]
    assert state.defaults == {"audience": ["Ženy"]}
    assert state.allow_duplicates is False
    assert ImportState.from_json(None) == ImportState()
    assert ImportState.from_json(state.to_json()) == state
