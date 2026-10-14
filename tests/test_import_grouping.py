"""Bulk import grouping (robeward.importer.group_files): pure, no DB or files."""

from robeward.importer import SKIP_HIDDEN, SKIP_NOT_PDF, SourceFile, group_files, split_path

A4 = (210, 297)
A0 = (841, 1189)


def src(path, sha=None, size=A4, root="", ref=None):
    return SourceFile(path=path, ref=ref or path, sha256=sha, page_width_mm=size[0],
                      page_height_mm=size[1], root=root)


def summary(proposal):
    return [(p.name, p.folder, [f.path for f in p.files]) for p in proposal.patterns]


def test_split_path():
    assert split_path("a/b/c.pdf") == ["a", "b", "c.pdf"]
    assert split_path("a\\b\\c.pdf") == ["a", "b", "c.pdf"]
    assert split_path("C:\\Users\\x.pdf") == ["Users", "x.pdf"]
    assert split_path("/./a//../b.pdf") == ["a", "b.pdf"]
    assert split_path("") == []


def test_loose_files_become_one_pattern_each():
    p = group_files([src("Ella_Dress_Instructions.pdf"), src("Coat_A0.pdf", size=A0)])
    assert summary(p) == [("Coat", None, ["Coat_A0.pdf"]),
                          ("Ella Dress", None, ["Ella_Dress_Instructions.pdf"])]
    roles = {f.filename: f.role for pat in p.patterns for f in pat.files}
    assert roles == {"Coat_A0.pdf": "copyshop", "Ella_Dress_Instructions.pdf": "instructions"}
    assert not any(pat.excluded for pat in p.patterns)


def test_subfolder_files_form_one_pattern():
    p = group_files([
        src("Ella/instructions.pdf"),
        src("Ella/A4.pdf"),
        src("Ella/projector.pdf", size=(900, 1200)),
        src("Wrap Top/WrapTop.pdf"),
        src("loose.pdf"),
    ])
    assert summary(p) == [
        ("Ella", "Ella", ["Ella/A4.pdf", "Ella/instructions.pdf", "Ella/projector.pdf"]),
        ("loose", None, ["loose.pdf"]),
        ("Wrap Top", "Wrap Top", ["Wrap Top/WrapTop.pdf"]),
    ]
    assert [f.role for f in p.patterns[0].files] == ["print", "instructions", "copyshop"]


def test_nested_folders_stay_in_their_top_subfolder():
    p = group_files([src("Ella/A0/ella_a0.pdf", size=A0), src("Ella/Print/a4/ella.pdf"),
                     src("Ella/ella.pdf")])
    assert summary(p) == [("Ella", "Ella", ["Ella/A0/ella_a0.pdf", "Ella/ella.pdf",
                                            "Ella/Print/a4/ella.pdf"])]


def test_windows_paths_and_mixed_case_extensions():
    p = group_files([src("Ella\\Ella.PDF"), src("Ella\\Sub\\x.Pdf"), src("Top.pDf"),
                     src("Ella\\readme.TXT")])
    assert summary(p) == [("Ella", "Ella", ["Ella/Ella.PDF", "Ella/Sub/x.Pdf"]),
                          ("Top", None, ["Top.pDf"])]
    assert [(s.path, s.reason) for s in p.skipped] == [("Ella/readme.TXT", SKIP_NOT_PDF)]


def test_non_pdf_and_hidden_files_are_skipped_and_reported():
    p = group_files([src("notes.txt"), src("Ella/cover.jpg"), src(".DS_Store"),
                     src("Ella/._ella.pdf"), src(".hidden/x.pdf"), src("Ella/Thumbs.db"),
                     src("Ella/ella.pdf")])
    assert summary(p) == [("Ella", "Ella", ["Ella/ella.pdf"])]
    assert sorted((s.path, s.reason) for s in p.skipped) == [
        (".DS_Store", SKIP_HIDDEN), (".hidden/x.pdf", SKIP_HIDDEN),
        ("Ella/._ella.pdf", SKIP_HIDDEN), ("Ella/Thumbs.db", SKIP_HIDDEN),
        ("Ella/cover.jpg", SKIP_NOT_PDF), ("notes.txt", SKIP_NOT_PDF)]


def test_folder_without_pdfs_and_empty_input():
    p = group_files([src("Empty/readme.md")])
    assert p.patterns == [] and len(p.skipped) == 1
    assert group_files([]).patterns == []
    assert group_files([src(""), src("/")]).patterns == []


def test_ordering_is_case_and_accent_insensitive():
    p = group_files([src("b.pdf"), src("Šaty/x.pdf"), src("a.pdf"), src("C/x.pdf"),
                     src("sukně.pdf")])
    assert [pat.name for pat in p.patterns] == ["a", "b", "C", "Šaty", "sukně"]


def test_roots_are_kept_apart():
    p = group_files([src("Ella/a.pdf", root="1"), src("Ella/b.pdf", root="2")])
    assert [(pat.root, pat.name, len(pat.files)) for pat in p.patterns] == [
        ("1", "Ella", 1), ("2", "Ella", 1)]


def test_duplicates_within_batch():
    p = group_files([src("Ella/a.pdf", sha="h1"), src("Ella/b.pdf", sha="h2"),
                     src("x copy of a.pdf", sha="h1"), src("Other/b-again.pdf", sha="h2")])
    by_path = {f.path: f for pat in p.patterns for f in pat.files}
    assert by_path["Ella/a.pdf"].batch_duplicate_of is None
    assert by_path["x copy of a.pdf"].batch_duplicate_of == "Ella/a.pdf"
    assert by_path["Other/b-again.pdf"].batch_duplicate_of == "Ella/b.pdf"
    assert {pat.name: pat.excluded for pat in p.patterns} == {
        "x copy of a": True, "Ella": False, "Other": True}


def test_duplicates_against_library():
    lib = {"h1": [{"pattern_id": 7, "pattern_name": "Ella"}]}
    calls = []

    def lookup(sha):
        calls.append(sha)
        return lib.get(sha, [])

    p = group_files([src("Ella/a.pdf", sha="h1"), src("Ella/b.pdf", sha="h2"),
                     src("z again.pdf", sha="h1"), src("nohash.pdf")], lookup)
    ella = next(pat for pat in p.patterns if pat.name == "Ella")
    assert ella.files[0].library_duplicates == lib["h1"] and ella.files[0].excluded
    assert not ella.files[1].excluded and not ella.excluded
    again = next(pat for pat in p.patterns if pat.name == "z again")
    assert again.excluded and again.files[0].batch_duplicate_of == "Ella/a.pdf"
    nohash = next(pat for pat in p.patterns if pat.name == "nohash")
    assert not nohash.excluded
    assert sorted(calls) == ["h1", "h2"]


def test_names_keep_balanced_brackets():
    from robeward.importer import name_from_filename

    assert name_from_filename("Wrap_Top (1).pdf") == "Wrap Top (1)"
    assert name_from_filename("Coat [v2].pdf") == "Coat [v2]"
    assert name_from_filename("Ella (A4).pdf") == "Ella"
    assert name_from_filename("(Ella) instructions.pdf") == "Ella"
    assert name_from_filename("Top (Projector).pdf") == "Top"


def test_earlier_batches_count_as_batch_duplicates():
    p = group_files([src("again.pdf", sha="h1"), src("new.pdf", sha="h2")],
                    earlier={"h1": "Ella/a.pdf"})
    by_name = {pat.name: pat for pat in p.patterns}
    assert by_name["again"].excluded
    assert by_name["again"].files[0].batch_duplicate_of == "Ella/a.pdf"
    assert not by_name["new"].excluded


def test_loose_files_with_the_same_name_are_kept_apart():
    p = group_files([src("Top.pdf", sha="a", ref="/x/Top.pdf"),
                     src("Top.pdf", sha="b", ref="/y/Top.pdf")])
    assert [(pat.name, [f.ref for f in pat.files]) for pat in p.patterns] == [
        ("Top", ["/x/Top.pdf"]), ("Top", ["/y/Top.pdf"])]
