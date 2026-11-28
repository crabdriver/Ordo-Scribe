"""Markdown to prepared WeChat HTML.

This module is deliberately pure with respect to publishing: no config globals,
browser opening, cover selection, platform code, or publisher state writes.
"""

from __future__ import annotations

import os
import re
import tempfile
from pathlib import Path

import markdown
from bs4 import BeautifulSoup

from ordo_scribe.package.frontmatter import parse_frontmatter_document

from .layouts import render_layout
from .preview import render_preview_page
from .themes import load_theme


def _title_and_body(markdown_text: str) -> tuple[str, str]:
    if markdown_text.startswith("---\n"):
        metadata, body = parse_frontmatter_document(markdown_text)
        title = str(metadata.get("title", "")).strip()
    else:
        body = markdown_text
        title = ""
    if not title:
        match = re.search(r"^#\s+(.+)$", body, re.MULTILINE)
        title = match.group(1).strip() if match else "未命名文章"
    return title, body


def _word_count(text: str) -> int:
    chinese = len(re.findall(r"[\u3400-\u4dbf\u4e00-\u9fff]", text))
    english = len(re.findall(r"[A-Za-z]+", text))
    return chinese + english


def _strip_redundant_title(soup: BeautifulSoup, title: str) -> None:
    """Remove redundant title heading/paragraph from rendered HTML.

    WeChat (and most platforms) already display the article title in their own
    header bar from frontmatter.  When the markdown body also starts with an
    H1/H2 matching that title **and/or** a plain-text paragraph repeating it,
    readers see the title 2–3 times.  This function deterministically strips
    those duplicates so the body content starts with actual prose.

    Rules (applied in order, each against the *current* first element):
      1. If first child is <h1> or <h2> and its text == title → decompose.
      2. If first remaining child is <p> and its text == title → decompose.
    """
    if not title:
        return
    # Normalize for comparison: strip whitespace/punctuation around edges.
    norm = title.strip()

    def _text_matches(tag) -> bool:
        t = tag.get_text(strip=True)
        return t == norm or t.strip("，。！？、；：""''（）【】《》") == norm

    # Step 1: strip leading h1/h2 that repeats the title.
    first = soup.find() if soup.contents else None
    if first and first.name in ("h1", "h2") and _text_matches(first):
        first.decompose()

    # Step 2: strip leading <p> that repeats the title (LLM echo).
    first = soup.find() if soup.contents else None
    if first and first.name == "p" and _text_matches(first):
        first.decompose()


def render_wechat_html(markdown_text: str, theme_id: str) -> str:
    """Render a self-contained WeChat fragment with inline styles only."""
    title, body = _title_and_body(markdown_text)
    converted = markdown.markdown(
        body,
        extensions=["tables", "fenced_code", "nl2br"],
    )
    soup = BeautifulSoup(converted, "html.parser")
    _strip_redundant_title(soup, title)
    return render_layout(soup, load_theme(theme_id))


def _write_text_atomic(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary: str | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=path.parent,
            prefix=f".{path.name}.",
            delete=False,
        ) as handle:
            temporary = handle.name
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
        temporary = None
    finally:
        if temporary is not None:
            Path(temporary).unlink(missing_ok=True)


def render_article_assets(
    markdown_text: str,
    theme_id: str,
    output_dir: Path,
) -> tuple[Path, Path]:
    """Write deterministic article and preview files below ``output_dir``."""
    output_dir = Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    if output_dir.is_symlink():
        raise ValueError("输出目录不能是符号链接")
    title, body = _title_and_body(markdown_text)
    theme = load_theme(theme_id)
    article_html = render_wechat_html(markdown_text, theme_id)
    preview_html = render_preview_page(
        article_html,
        title=title,
        theme_name=str(theme.get("name", theme_id)),
        word_count=_word_count(body),
    )
    article_path = output_dir / "article.wechat.html"
    preview_path = output_dir / "preview.html"
    _write_text_atomic(article_path, article_html)
    _write_text_atomic(preview_path, preview_html)
    return article_path, preview_path
