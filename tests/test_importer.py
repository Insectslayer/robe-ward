import pytest

from robeward import importer
from robeward.filetypes import FileType


@pytest.mark.parametrize(
    ("name", "type_", "size", "kind"),
    [
        ("Ella-navod-A4.pdf", FileType.PDF, (210, 297), "instructions"),
        ("Ella_NÁVOD.pdf", FileType.PDF, (210, 297), "instructions"),
        ("Postup šití.txt", FileType.TXT, None, "instructions"),
        ("sewing.guide.png", FileType.PNG, None, "instructions"),
        ("Anleitung.md", FileType.MD, None, "instructions"),
        ("navodka.pdf", FileType.PDF, (210, 297), "pattern"),  # whole words only
        ("guidelines.pdf", FileType.PDF, (210, 297), "pattern"),
        ("cover.jpg", FileType.JPEG, None, "other"),
        ("license.txt", FileType.TXT, None, "other"),
        ("Ella A0.pdf", FileType.PDF, (841, 1189), "pattern"),
        ("Ella A4.pdf", FileType.PDF, (210, 297), "pattern"),
        ("Ella.pdf", FileType.PDF, None, "pattern"),
    ],
)
def test_suggest_kind(name, type_, size, kind):
    width, height = size or (None, None)
    assert importer.suggest_kind(name, type_, width, height) == kind


def files(*items):
    return [{"name": n, "type": t, "kind": k} for n, t, k in items]


def test_suggest_cover_prefers_first_image_by_czech_name():
    items = files(
        ("navod.pdf", "pdf", "instructions"),
        ("čepice.png", "png", "other"),
        ("hotovo.jpg", "jpeg", "other"),
        ("chobot.webp", "webp", "other"),
    )
    # Czech order: čepice < hotovo < chobot
    assert importer.suggest_cover(items)["name"] == "čepice.png"


def test_suggest_cover_falls_back_to_instructions_then_pattern():
    items = files(
        ("b-navod.pdf", "pdf", "instructions"),
        ("a-strih.pdf", "pdf", "pattern"),
        ("poznamky.txt", "txt", "instructions"),
    )
    assert importer.suggest_cover(items)["name"] == "b-navod.pdf"
    items = files(("z.pdf", "pdf", "pattern"), ("a.pdf", "pdf", "pattern"),
                  ("a.txt", "txt", "other"))
    assert importer.suggest_cover(items)["name"] == "a.pdf"
    assert importer.suggest_cover(files(("a.txt", "txt", "other"))) is None
    assert importer.suggest_cover([]) is None


def test_suggest_cover_with_objects_and_accessors():
    class F:
        def __init__(self, original_name, type, suggested_kind):
            self.original_name, self.type, self.suggested_kind = original_name, type, suggested_kind

    a, b = F("b.pdf", "pdf", "pattern"), F("a.pdf", "pdf", "instructions")
    assert importer.suggest_cover([a, b]) is b
    picked = importer.suggest_cover([a, b], kind_of=lambda f: "pattern")
    assert picked is b  # both patterns now; "a.pdf" is first by name
