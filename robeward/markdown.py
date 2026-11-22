"""Safe Markdown rendering for notes, fabric notes and ``.md`` previews.

Raw HTML is disabled (escaped), GFM extensions match the browser editor, links open safely and
images that point outside the app are dropped (zero egress).
"""

from functools import lru_cache
from urllib.parse import urlsplit

from markdown_it import MarkdownIt
from markupsafe import Markup
from mdit_py_plugins.tasklists import tasklists_plugin


def _is_local(url: str) -> bool:
    parts = urlsplit(url)
    return not parts.scheme and not parts.netloc and not url.startswith("//")


@lru_cache(maxsize=1)
def _renderer() -> MarkdownIt:
    md = MarkdownIt("commonmark", {"html": False, "linkify": False, "typographer": False})
    md.enable(["table", "strikethrough"])
    md.use(tasklists_plugin)

    default_link_open = md.renderer.rules.get("link_open")
    default_image = md.renderer.rules.get("image")

    def link_open(_renderer, tokens, idx, options, env):
        token = tokens[idx]
        href = token.attrGet("href") or ""
        if not _is_local(href):
            token.attrSet("rel", "noreferrer noopener")
            token.attrSet("target", "_blank")
        if default_link_open:
            return default_link_open(tokens, idx, options, env)
        return md.renderer.renderToken(tokens, idx, options, env)

    def image(_renderer, tokens, idx, options, env):
        token = tokens[idx]
        src = token.attrGet("src") or ""
        if not _is_local(src):
            alt = "".join(child.content for child in (token.children or []))
            return md.utils.escapeHtml(f"[{alt or 'obrázek'}]")
        if default_image:
            return default_image(tokens, idx, options, env)
        return md.renderer.renderToken(tokens, idx, options, env)

    md.add_render_rule("link_open", link_open)
    md.add_render_rule("image", image)
    md.validateLink = lambda url: not url.strip().lower().startswith(("javascript:", "vbscript:",
                                                                      "data:", "file:"))
    return md


def render(text: str | None) -> Markup:
    """Render Markdown to safe HTML."""
    if not text:
        return Markup("")
    return Markup(_renderer().render(text))
