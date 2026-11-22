"""Markdown -> Qt rich-text HTML with a restrained syntax theme. Raw HTML is not passed through."""
from __future__ import annotations

import html
import re

import markdown
from pygments.style import Style
from pygments.token import Comment, Error, Keyword, Name, Number, Operator, Punctuation, String, Text

from app import theme


class OrbitCodeStyle(Style):
    """Near-monochrome syntax colors: structure through weight and two soft tints, not a rainbow."""

    background_color = theme.CODE_BG
    highlight_color = theme.SURFACE_3
    styles = {
        Text: "#D2D2D7",
        Comment: "italic #65656D",
        Keyword: "bold #F2F2F4",
        Keyword.Constant: "#D2D2D7",
        Name: "#D2D2D7",
        Name.Function: "#F2F2F4",
        Name.Class: "bold #F2F2F4",
        Name.Builtin: "#B9B9C0",
        Name.Decorator: "#9A9AA2",
        String: "#AEBBA6",
        Number: "#D7B48E",
        Operator: "#8E8E96",
        Punctuation: "#8E8E96",
        Error: "#E5534B",
    }


_CSS = f"""
body {{ color: {theme.TEXT}; }}
p, li {{ line-height: 150%; }}
code {{ font-family: {theme.MONO_STACK}; font-size: 9pt; color: {theme.TEXT}; }}
pre {{ font-family: {theme.MONO_STACK}; font-size: 9pt; margin: 0; }}
a {{ color: {theme.TEXT}; text-decoration: underline; }}
h1, h2, h3, h4 {{ font-family: '{theme.DISPLAY}'; font-weight: 400; color: {theme.TEXT}; margin-top: 10px; margin-bottom: 4px; }}
h1 {{ font-size: 15pt; }} h2 {{ font-size: 13pt; }} h3 {{ font-size: 11.5pt; }}
strong, b {{ color: #FFFFFF; font-weight: 600; }}
th {{ color: {theme.TEXT_2}; font-weight: 400; padding: 5px 10px; }}
td {{ padding: 5px 10px; }}
blockquote {{ color: {theme.TEXT_2}; }}
hr {{ color: {theme.BORDER}; }}
"""

_CODE_BLOCK = re.compile(r'<div class="codehilite"[^>]*>\s*(<pre.*?</pre>)\s*</div>', re.DOTALL)
_PLAIN_PRE = re.compile(r"<pre><code[^>]*>(.*?)</code></pre>", re.DOTALL)


def stylesheet() -> str:
    return _CSS


def _md() -> markdown.Markdown:
    md = markdown.Markdown(
        extensions=["fenced_code", "codehilite", "tables", "sane_lists"],
        extension_configs={"codehilite": {"noclasses": True, "pygments_style": OrbitCodeStyle, "guess_lang": False,
                                          "css_class": "codehilite"}},
    )
    if "html_block" in md.preprocessors:
        md.preprocessors.deregister("html_block")
    if "html" in md.inlinePatterns:
        md.inlinePatterns.deregister("html")
    return md


def _wrap_code(inner: str) -> str:
    return (f'<table width="100%" cellpadding="12" cellspacing="0" bgcolor="{theme.CODE_BG}" '
            f'style="margin-top:8px; margin-bottom:8px; border: 1px solid {theme.BORDER};"><tr><td>{inner}</td></tr></table>')


def render(text: str) -> str:
    try:
        body = _md().convert(text)
    except Exception:
        return f"<pre>{html.escape(text)}</pre>"
    body = _CODE_BLOCK.sub(lambda m: _wrap_code(m.group(1)), body)
    body = _PLAIN_PRE.sub(lambda m: _wrap_code(f"<pre>{m.group(1)}</pre>"), body)
    body = body.replace("<table>", f'<table cellspacing="0" cellpadding="0" border="1" '
                                   f'style="border-color:{theme.BORDER}; border-collapse:collapse;">')
    return body
