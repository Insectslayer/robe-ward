"""Display names of built-in vocabulary entries and file roles.

Built-in rows are identified by slug; their display names are gettext msgids listed
here, wrapped in NP_(context, msgid), so `pybabel extract -k NP_:1c,2` picks them up
with their context; e.g. the "Print" file role doesn't collide with other uses of the word.
"""

from __future__ import annotations

from robeward.i18n import NP_

# context -> {slug: msgid}
GARMENT_TYPES = {
    "dress": NP_("garment type", "Dress"),
    "skirt": NP_("garment type", "Skirt"),
    "trousers": NP_("garment type", "Trousers"),
    "shorts": NP_("garment type", "Shorts"),
    "jumpsuit": NP_("garment type", "Jumpsuit"),
    "top": NP_("garment type", "Top"),
    "shirt": NP_("garment type", "Shirt"),
    "t_shirt": NP_("garment type", "T-shirt"),
    "blouse": NP_("garment type", "Blouse"),
    "jacket": NP_("garment type", "Jacket"),
    "coat": NP_("garment type", "Coat"),
    "vest": NP_("garment type", "Vest"),
    "cardigan": NP_("garment type", "Cardigan"),
    "sweater": NP_("garment type", "Sweater"),
    "hoodie": NP_("garment type", "Hoodie"),
    "underwear": NP_("garment type", "Underwear"),
    "swimwear": NP_("garment type", "Swimwear"),
    "sleepwear": NP_("garment type", "Sleepwear"),
    "activewear": NP_("garment type", "Activewear"),
    "accessory": NP_("garment type", "Accessory"),
    "bag": NP_("garment type", "Bag"),
    "hat": NP_("garment type", "Hat"),
}

AUDIENCES = {
    "women": NP_("audience", "Women"),
    "men": NP_("audience", "Men"),
    "unisex": NP_("audience", "Unisex"),
    "kids": NP_("audience", "Kids"),
    "teens": NP_("audience", "Teens"),
    "baby": NP_("audience", "Baby"),
    "plus_size": NP_("audience", "Plus size"),
    "maternity": NP_("audience", "Maternity"),
}

SIZE_SYSTEMS = {
    "eu_women": NP_("size system", "EU women"),
    "eu_men": NP_("size system", "EU men"),
    "letter": NP_("size system", "Letter sizes"),
    "kids_height": NP_("size system", "Kids (height in cm)"),
    "us_women": NP_("size system", "US women"),
    "uk_women": NP_("size system", "UK women"),
}

MEASUREMENT_TYPES = {
    "height": NP_("measurement", "Height"),
    "bust": NP_("measurement", "Bust"),
    "high_bust": NP_("measurement", "High bust"),
    "underbust": NP_("measurement", "Underbust"),
    "waist": NP_("measurement", "Waist"),
    "high_hip": NP_("measurement", "High hip"),
    "hip": NP_("measurement", "Hip"),
    "neck": NP_("measurement", "Neck"),
    "shoulder_width": NP_("measurement", "Shoulder width"),
    "back_length": NP_("measurement", "Back length"),
    "arm_length": NP_("measurement", "Arm length"),
    "inseam": NP_("measurement", "Inseam"),
    "thigh": NP_("measurement", "Thigh"),
}

FILE_ROLES = {
    "instructions": NP_("file role", "Instructions"),
    "print": NP_("file role", "Print (A4/Letter)"),
    "copyshop": NP_("file role", "Copyshop (large format)"),
    "projector": NP_("file role", "Projector"),
    "other": NP_("file role", "Other"),
}

TAG_KINDS = {
    "garment_type": GARMENT_TYPES,
    "audience": AUDIENCES,
    "general": {},
}

# Message contexts used with pgettext for each vocabulary.
CONTEXTS = {
    "garment_type": "garment type",
    "audience": "audience",
    "size_system": "size system",
    "measurement_type": "measurement",
    "file_role": "file role",
}

_BUILTINS = {
    "garment_type": GARMENT_TYPES,
    "audience": AUDIENCES,
    "size_system": SIZE_SYSTEMS,
    "measurement_type": MEASUREMENT_TYPES,
    "file_role": FILE_ROLES,
}


def builtin_msgid(vocab: str, slug: str) -> str | None:
    return _BUILTINS[vocab].get(slug)


def display_name(vocab: str, slug: str | None, name: str | None) -> str:
    """Display name of a vocabulary row in the active locale.

    `vocab` is one of: garment_type, audience, general, size_system, measurement_type,
    file_role. A non-NULL `name` (user entry or renamed built-in) always wins.
    """
    from robeward.i18n import pgettext

    if name:
        return name
    if slug is None:
        return ""
    msgid = _BUILTINS.get(vocab, {}).get(slug)
    if msgid is None:
        return slug
    return pgettext(CONTEXTS[vocab], msgid)


def all_locale_names(vocab: str, slug: str) -> list[str]:
    """Display names of a built-in entry in every available locale (for search)."""
    from robeward.i18n import available_locales, translations_for

    msgid = _BUILTINS.get(vocab, {}).get(slug)
    if msgid is None:
        return []
    names = {msgid}
    for loc in available_locales():
        names.add(translations_for(loc).pgettext(CONTEXTS[vocab], msgid))
    return sorted(names)
