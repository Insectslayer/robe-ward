"""Fill a data directory with demo patterns (and an optional folder tree for bulk import).

Usage::

    ROBEWARD_DATA_DIR=$PWD/dev-data .venv/bin/python scripts/demo_data.py \
        [--reset] [--import-tree DIR]

Everything is generated locally: PDFs and images are drawn with Pillow, nothing is downloaded.
"""

import argparse
import io
import random
import shutil
import sys
import zipfile
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

from robeward import db, staging
from robeward.config import load_config
from robeward.models import patterns
from robeward.models import tags as tags_model

MM_PER_INCH = 25.4
DPI = 36  # low resolution keeps demo files small

PALETTE = ["#c75b5b", "#d98b3a", "#c9b23c", "#5f9e5f", "#3f9b95", "#4f74c4", "#8661c1",
           "#c55e98", "#8b6a4f", "#777777"]

DEMO = [
    # name, garment types, audiences, fabrics, general tags, sizes {system: (from, to)}, made, fav
    ("Ella", ["Šaty"], ["Ženy"], ["Úplet", "Viskóza"], ["léto"], {"EU": ("34", "48")}, True, True),
    ("Kalle", ["Košile"], ["Unisex"], ["Bavlna", "Len"], [], {"Mezinárodní": ("XS", "XL")},
     False, True),
    ("Basic tee", ["Tričko"], ["Ženy", "Muži"], ["Úplet"], ["jednoduchý"],
     {"EU": ("36", "52")}, True, False),
    ("Lotta", ["Sukně"], ["Ženy"], ["Džínovina"], ["rozpracováno"], {"EU": ("34", "44")},
     False, False),
    ("Sonja", ["Kabát"], ["Ženy"], ["Vlna", "Podšívka"], ["zima"], {"EU": ("36", "46")},
     False, True),
    ("Pyžamo Luna", ["Na spaní"], ["Děti"], ["Flanel"], [], {"Dětské": ("92", "140")},
     True, False),
    ("Mikina Bruno", ["Mikina"], ["Děti", "Dospívající"], ["Teplákovina"], ["podzim"],
     {"Dětské": ("110", "164")}, False, False),
    ("Overal Mia", ["Overal"], ["Miminka"], ["Fleece"], [], {"Dětské": ("50", "86")},
     True, True),
    ("Kalhoty Otto", ["Kalhoty"], ["Muži"], ["Džínovina"], [], {"EU": ("46", "56")},
     False, False),
    ("Halenka Iris", ["Halenka", "Top"], ["Ženy"], ["Hedvábí", "Šifon"], ["léto"],
     {"EU": ("34", "44"), "Mezinárodní": ("XS", "L")}, False, False),
    ("Taška Lina", ["Taška"], ["Unisex"], ["Bavlna"], ["jednoduchý"], {}, True, False),
    ("Vesta Hugo", ["Vesta"], ["Muži"], ["Softshell"], [], {"Mezinárodní": ("S", "XXL")},
     False, False),
    ("Šortky Pia", ["Šortky"], ["Ženy"], ["Len"], ["léto", "jednoduchý"], {"EU": ("36", "44")},
     True, False),
    ("Plavky Nora", ["Plavky"], ["Ženy"], [], [], {"EU": ("34", "42")}, False, False),
    ("Kardigan Vilma", ["Kardigan"], ["Ženy"], ["Úplet"], ["podzim"], {"EU": ("38", "50")},
     False, True),
    ("Těhotenské šaty Ada", ["Šaty"], ["Těhotenské"], ["Úplet"], [], {"EU": ("36", "44")},
     False, False),
]

NOTES = """Šito ve velikosti **38**, prodloužit o 3 cm.

- [x] zkouška z mušelínu
- [ ] upravit výstřih

Postup: _nejdřív_ boční švy, pak rukávy."""


def font(size: int):
    try:
        return ImageFont.load_default(size=size)
    except TypeError:
        return ImageFont.load_default()


def page_image(w_mm: float, h_mm: float, title: str, subtitle: str, color: str) -> Image.Image:
    w = max(1, round(w_mm / MM_PER_INCH * DPI))
    h = max(1, round(h_mm / MM_PER_INCH * DPI))
    img = Image.new("RGB", (w, h), "white")
    d = ImageDraw.Draw(img)
    d.rectangle([4, 4, w - 5, h - 5], outline=color, width=3)
    for x in range(0, w, max(20, w // 12)):  # tiling grid
        d.line([(x, 0), (x, h)], fill="#e6e6e6")
    d.text((12, 12), title, fill="black", font=font(max(12, w // 14)))
    d.text((12, 12 + max(14, w // 10)), subtitle, fill="#555", font=font(max(9, w // 24)))
    d.polygon([(w * .3, h * .35), (w * .7, h * .32), (w * .75, h * .8), (w * .25, h * .82)],
              outline=color, width=2)
    return img


def pdf_bytes(pages: list[tuple[float, float]], title: str, color: str) -> bytes:
    images = [page_image(w, h, title, f"strana {i + 1}", color) for i, (w, h) in enumerate(pages)]
    buf = io.BytesIO()
    images[0].save(buf, "PDF", resolution=DPI, save_all=True, append_images=images[1:])
    return buf.getvalue()


def cover_bytes(title: str, color: str) -> bytes:
    img = Image.new("RGB", (600, 800), color)
    d = ImageDraw.Draw(img)
    d.ellipse([150, 120, 450, 420], fill="white")
    d.rectangle([200, 380, 400, 720], fill="white")
    d.text((40, 30), title, fill="white", font=font(56))
    buf = io.BytesIO()
    img.save(buf, "JPEG", quality=80)
    return buf.getvalue()


A4 = (210.0, 297.0)
A0 = (841.0, 1189.0)


def pattern_files(name: str, color: str) -> dict[str, bytes]:
    return {
        f"{name} - návod.pdf": pdf_bytes([A4] * 4, f"{name} - návod", color),
        f"{name} A4.pdf": pdf_bytes([A4] * 6, f"{name} - A4", color),
        f"{name} A0.pdf": pdf_bytes([A0], f"{name} - A0", color),
        "poznámky.md": f"# {name}\n\nSpotřeba látky: **2,4 m** při šíři 140 cm.\n".encode(),
    }


def stage(config, conn, data: bytes, name: str):
    result = staging.save_upload(config, conn, io.BytesIO(data), name)
    if result.error:
        raise SystemExit(f"{name}: {result.error}")
    return result.files[0]


def sizes_between(conn, system: str, first: str, last: str) -> list[int]:
    rows = conn.execute("SELECT id, label FROM sizes WHERE kind = ? ORDER BY sort_order",
                        (system,)).fetchall()
    labels = [r["label"] for r in rows]
    a, b = labels.index(first), labels.index(last)
    return [r["id"] for r in rows[a:b + 1]]


def create_demo(config, conn) -> None:
    rng = random.Random(7)
    for i, (name, gts, auds, fabs, general, sizes, made, fav) in enumerate(DEMO):
        color = PALETTE[i % len(PALETTE)]
        files = []
        for filename, data in pattern_files(name, color).items():
            staged = stage(config, conn, data, filename)
            files.append({"staged_id": staged.id, "kind": staged.suggested_kind})
        cover = stage(config, conn, cover_bytes(name, color), "cover.jpg")
        files.append({"staged_id": cover.id, "kind": cover.suggested_kind})
        tag_ids = [tags_model.find_or_create(conn, kind, tag)
                   for kind, names in (("garment_type", gts), ("audience", auds),
                                       ("fabric", fabs), ("general", general))
                   for tag in names]
        size_ids = [sid for system, (a, b) in sizes.items()
                    for sid in sizes_between(conn, system, a, b)]
        data = patterns.PatternInput(
            name=name, tag_ids=tag_ids, size_ids=size_ids, is_made=made, is_favorite=fav,
            fabric_notes=f"{rng.choice(['1,8', '2,4', '3,1'])} m při šířce 140 cm (velikost 40)",
            hardware=rng.choice(["skrytý zip 40 cm", "6 knoflíků 15 mm", "pruženka 2 cm", ""]),
            notes=NOTES if i % 3 == 0 else "",
        )
        pid = patterns.create(conn, config, data, files, {"staged_id": cover.id})
        print(f"  {pid:3d}  {name}")
    # One pattern in the trash.
    trashed = conn.execute("SELECT id FROM patterns WHERE name = 'Plavky Nora'").fetchone()
    if trashed:
        patterns.trash(conn, trashed["id"])


def create_import_tree(root: Path) -> None:
    """A folder tree for trying bulk import: a collection by designer, loose files and a ZIP."""
    if root.exists():
        shutil.rmtree(root)
    tree = {
        "Named/Ella/Ella návod.pdf": pdf_bytes([A4] * 3, "Ella návod", "#c75b5b"),
        "Named/Ella/A0/Ella A0.pdf": pdf_bytes([A0], "Ella A0", "#c75b5b"),
        "Named/Kalle/Kalle instructions.pdf": pdf_bytes([A4] * 2, "Kalle", "#4f74c4"),
        "Named/Kalle/Kalle A4.pdf": pdf_bytes([A4] * 5, "Kalle A4", "#4f74c4"),
        "Named/Kalle/cover.jpg": cover_bytes("Kalle", "#4f74c4"),
        "Sukně Lotta/A0/Lotta A0.pdf": pdf_bytes([A0], "Lotta A0", "#5f9e5f"),
        "Sukně Lotta/A4/Lotta A4.pdf": pdf_bytes([A4] * 4, "Lotta A4", "#5f9e5f"),
        "Basic tee.pdf": pdf_bytes([A4] * 4, "Basic tee", "#777777"),
        ".DS_Store": b"\0",
    }
    for rel, data in tree.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("Mikina Bruno/návod.pdf", pdf_bytes([A4] * 2, "Bruno návod", "#8661c1"))
        zf.writestr("Mikina Bruno/Bruno A0.pdf", pdf_bytes([A0], "Bruno A0", "#8661c1"))
    (root / "Mikina Bruno.zip").write_bytes(buf.getvalue())
    print(f"Import tree written to {root}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--reset", action="store_true", help="delete the data directory first")
    parser.add_argument("--import-tree", type=Path, help="also write a folder tree for bulk import")
    args = parser.parse_args(argv)
    config = load_config()
    if args.reset and config.data_path.exists():
        shutil.rmtree(config.data_path)
    config.ensure_dirs()
    conn = db.open_database(config.db_path)
    try:
        if conn.execute("SELECT count(*) FROM patterns").fetchone()[0]:
            print("The library already has patterns; use --reset to start over.")
        else:
            print(f"Creating demo patterns in {config.data_path}")
            create_demo(config, conn)
    finally:
        conn.close()
    if args.import_tree:
        create_import_tree(args.import_tree)
    return 0


if __name__ == "__main__":
    sys.exit(main())
