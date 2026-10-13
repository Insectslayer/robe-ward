"""Jinja globals and filters specific to Robe Ward (beyond i18n formatting)."""

from __future__ import annotations

from functools import cache

from babel import Locale
from markdown_it import MarkdownIt
from markupsafe import Markup

from robeward import pdf, projector, storage, vocab
from robeward.i18n import PSEUDO_LOCALE


def vocab_name(row, vocab_kind: str | None = None) -> str:
    """Display name of a vocabulary row (sqlite3.Row or dict with slug/name[/kind])."""
    kind = vocab_kind or row["kind"]
    return vocab.display_name(kind, row["slug"], row["name"])


def file_role_name(role: str) -> str:
    return vocab.display_name("file_role", role, None)


def locale_display_name(locale: str) -> str:
    if locale == PSEUDO_LOCALE:
        return "Pseudo (en_XA)"
    try:
        return Locale.parse(locale).get_display_name(locale).capitalize()
    except ValueError:
        return locale


@cache
def _markdown() -> MarkdownIt:
    md = MarkdownIt("commonmark", {"html": False, "linkify": False, "typographer": False})
    md.enable(["table", "strikethrough"])

    def link_open(self, tokens, idx, options, env):
        tokens[idx].attrSet("rel", "noreferrer noopener")
        tokens[idx].attrSet("target", "_blank")
        return self.renderToken(tokens, idx, options, env)

    md.add_render_rule("link_open", link_open)
    # Images would be fetched from wherever the URL points: render them as links instead.
    md.disable("image")
    return md


def render_markdown(text: str | None) -> Markup:
    """Notes → HTML. Raw HTML in the source is escaped; links open in a new tab without
    a referrer; images are not loaded (zero egress)."""
    if not text:
        return Markup("")
    return Markup(_markdown().render(text))


def paper_size(row) -> str:
    return pdf.paper_size_name(row["page_width_mm"], row["page_height_mm"])


def file_abspath(config, row) -> str:
    """Absolute path of a stored pattern file on the server machine."""
    return str(storage.library_file(config, row["stored_path"]))


def install(env) -> None:
    env.filters["markdown"] = render_markdown
    env.filters["paper_size"] = paper_size
    env.filters["vocab_name"] = vocab_name
    env.filters["file_role"] = file_role_name
    env.globals["FILE_ROLES"] = list(vocab.FILE_ROLES)
    env.globals["locale_display_name"] = locale_display_name
    env.globals["projector_status"] = projector.status
    env.globals["file_abspath"] = file_abspath
    env.globals["projector_build_command"] = projector.BUILD_COMMAND
