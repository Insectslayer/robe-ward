"""A small populated library for page-level tests (no-egress, pseudo-locale)."""

from __future__ import annotations

import io
from dataclasses import dataclass
from decimal import Decimal

from robeward import sizes
from robeward.db import transaction
from robeward.models import files, patterns
from robeward.models.editor import FileEntry, PatternChanges, save_pattern
from tests.pdfs import A0, make_pdf

SOURCE_URL = "https://example.com/patterns/ella"

# User data shown on pages (never translated).
USER_STRINGS = ("Ella Wrap Dress", "Named Clothing", "Coat Nineteen", "Old Skirt",
                "summer", "viscose, linen", "invisible zip, 3 buttons", "personal use",
                "Mine", "Designer Sizes", "Ella_instructions.pdf", "Ella_A0.pdf",
                "Coat.pdf", "Skirt.pdf", "A4 with seam allowance", "Lined",
                "Notes with **bold**", "Notes with", "bold",
                "2.4 m at 140 cm width (size 40)", SOURCE_URL)


@dataclass
class Sample:
    ella: int
    coat: int
    skirt: int  # in the trash
    ella_file: int
    a0_file: int
    custom_system: int
    bust: int  # measurement type id

    def pages(self) -> list[str]:
        """URLs of the main pages, rendered with this data."""
        lists = [f"/settings/lists/{v}" for v in
                 ("garment_type", "audience", "general", "size_system", "measurement_type")]
        return ["/", "/?q=ella", f"/?sort=fabric&fit=1&m_{self.bust}=92.5&tol=2",
                f"/?nochart=1&fit=1&m_{self.bust}=92",
                f"/patterns/{self.ella}", f"/patterns/{self.coat}",
                f"/patterns/{self.ella}/edit", "/patterns/new", "/import", "/trash",
                *lists, f"/settings/lists/size_system/{self.custom_system}",
                f"/files/{self.ella_file}/preview", f"/files/{self.a0_file}/preview",
                "/about"]


def _stage(config, tmp_path, name, **kwargs) -> str:
    path = make_pdf(tmp_path / "sample" / name, **kwargs)
    return files.stage_pdf(config, io.BytesIO(path.read_bytes()), name)["upload_id"]


def populate(conn, config, tmp_path) -> Sample:
    systems = {s["slug"]: s for s in sizes.list_systems(conn)}
    eu = [s["id"] for s in systems["eu_women"]["sizes"] if 34 <= int(s["label"]) <= 44]
    letter = [s["id"] for s in systems["letter"]["sizes"]][1:5]
    mtypes = {m["slug"]: m["id"] for m in sizes.list_measurement_types(conn)}
    chart = {}
    for i, sid in enumerate(eu):
        chart[(sid, mtypes["bust"])] = 80 + 4 * i + 0.5
        chart[(sid, mtypes["waist"])] = 64 + 4 * i
        chart[(sid, mtypes["hip"])] = 88.5 + 4 * i
    with transaction(conn):
        custom = sizes.create_size_system(conn, "Designer Sizes", ["0", "1", "2"])
    ella_fields = patterns.PatternFields(
        name="Ella Wrap Dress", designer="Named Clothing", difficulty=3,
        fabrics="viscose, linen", fabric_requirement="2.4 m at 140 cm width (size 40)",
        fabric_width_cm=140.0, fabric_length_max_m=2.75, notions="invisible zip, 3 buttons",
        source_url=SOURCE_URL, purchase_date="2026-03-14", price=Decimal("14.50"),
        currency="EUR", license="personal use", is_made=True, rating=4, is_favorite=True,
        notes="Notes with **bold**")
    ella = save_pattern(conn, config, PatternChanges(
        fields=ella_fields,
        tags={"garment_type": ["dress", "Mine"], "audience": ["women"],
              "general": ["summer"]},
        files=[FileEntry(f"upload:{_stage(config, tmp_path, 'Ella_instructions.pdf', pages=3)}",
                         role="instructions"),
               FileEntry(f"upload:{_stage(config, tmp_path, 'Ella_A0.pdf', size_mm=A0)}",
                         role="copyshop", label="A4 with seam allowance")],
        size_ids=eu + letter, chart=chart))
    coat = save_pattern(conn, config, PatternChanges(
        fields=patterns.PatternFields(name="Coat Nineteen", fabric_length_max_m=1.25,
                                      notes="Lined"),
        tags={"garment_type": ["coat"], "audience": [], "general": []},
        files=[FileEntry(f"upload:{_stage(config, tmp_path, 'Coat.pdf')}")]))
    skirt = save_pattern(conn, config, PatternChanges(
        fields=patterns.PatternFields(name="Old Skirt"),
        files=[FileEntry(f"upload:{_stage(config, tmp_path, 'Skirt.pdf')}")]))
    patterns.trash_pattern(conn, skirt)
    ella_files = files.list_files(conn, ella)
    return Sample(ella=ella, coat=coat, skirt=skirt, ella_file=ella_files[0]["id"],
                  a0_file=ella_files[1]["id"], custom_system=custom,
                  bust=mtypes["bust"])
