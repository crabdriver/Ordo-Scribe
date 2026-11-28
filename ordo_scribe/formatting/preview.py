"""Deterministic local preview rendering."""

from __future__ import annotations

from html import escape
from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parents[2]
TEMPLATE_DIR = PROJECT_ROOT / "templates"


def render_preview_page(
    article_html: str,
    *,
    title: str,
    theme_name: str,
    word_count: int,
) -> str:
    template = (TEMPLATE_DIR / "preview.html").read_text(encoding="utf-8")
    return (
        template.replace("{{TITLE}}", escape(title))
        .replace("{{THEME_NAME}}", escape(theme_name))
        .replace("{{WORD_COUNT}}", f"{word_count:,}")
        .replace("{{ARTICLE_HTML}}", article_html)
    )
