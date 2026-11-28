"""Layout-driven WeChat HTML composition.

A theme is no longer a flat tag -> CSS paint map. It declares a "layout"
that decides *which structural containers get built* (image frames, code
chrome, list badges, section cards, lead paragraphs). "styles" paints the
semantic markdown nodes; "colors" feeds the structural chrome the layout
adds. This is what makes themes differ in *composition*, not just color.
"""

from __future__ import annotations

from typing import Any, Callable

from bs4 import BeautifulSoup

# Paint keys that map 1:1 onto markdown-emitted tags (present in every theme).
BASE_STYLE_KEYS: frozenset[str] = frozenset(
    {
        "wrapper", "h1", "h2", "h3", "h4", "h5", "h6",
        "p", "blockquote", "blockquote_p", "strong", "em", "a",
        "img", "hr", "code", "pre", "pre_code", "table", "th", "td",
    }
)

# Structural containers each layout builds, keyed by layout id.
LAYOUT_COMPOSITE_KEYS: dict[str, frozenset[str]] = {
    "essay": frozenset(),
    "newspaper": frozenset({"img_wrapper"}),
    "magazine": frozenset(
        {
            "img_wrapper", "code_block", "code_header",
            "list_wrapper", "list_item_row", "list_item_bullet",
            "list_item_text", "ol_item_bullet",
        }
    ),
    "card": frozenset(
        {
            "img_wrapper", "code_block", "code_header",
            "list_wrapper", "list_item_row", "list_item_bullet",
            "list_item_text", "ol_item_bullet",
        }
    ),
    "tech": frozenset({"code_block", "code_header"}),
}

LAYOUT_IDS: frozenset[str] = frozenset(LAYOUT_COMPOSITE_KEYS)


def reachable_style_keys(layout: str) -> frozenset[str]:
    """Style keys a theme with this layout may declare without being dead."""
    return BASE_STYLE_KEYS | LAYOUT_COMPOSITE_KEYS[layout]


def _style(properties: dict[str, Any]) -> str:
    return ";".join(
        f"{key.replace('_', '-')}:{value}" for key, value in properties.items()
    )


def _sanitize(soup: BeautifulSoup) -> None:
    for unsafe in soup.find_all(["script", "style"]):
        unsafe.decompose()
    for node in soup.find_all(True):
        for attr in tuple(node.attrs):
            if attr.lower().startswith("on"):
                del node.attrs[attr]


def _apply_paint(soup: BeautifulSoup, styles: dict[str, Any]) -> None:
    for node in soup.find_all(True):
        style_key = node.name
        if node.name == "p" and node.find_parent("blockquote") is not None:
            style_key = "blockquote_p"
        elif node.name == "code" and node.find_parent("pre") is not None:
            style_key = "pre_code"
        properties = styles.get(style_key)
        if isinstance(properties, dict):
            node["style"] = _style(properties)


_DEFAULT_LIST_STYLES: dict[str, str] = {
    "ul": "list-style-type:disc;padding-left:24px;margin-top:12px;margin-bottom:12px",
    "ol": "list-style-type:decimal;padding-left:24px;margin-top:12px;margin-bottom:12px",
    "li": "margin-bottom:6px;line-height:1.7",
}


def _apply_default_lists(soup: BeautifulSoup) -> None:
    """Give plain (non-badge) lists an inline baseline instead of browser defaults."""
    for tag, css in _DEFAULT_LIST_STYLES.items():
        for node in soup.find_all(tag):
            existing = node.get("style")
            node["style"] = f"{existing};{css}" if existing else css


def _frame_images(soup: BeautifulSoup, styles: dict[str, Any]) -> None:
    properties = styles.get("img_wrapper")
    if not isinstance(properties, dict):
        return
    for img in list(soup.find_all("img")):
        wrap = soup.new_tag("section")
        wrap["style"] = _style(properties)
        img.wrap(wrap)


def _chrome_code(soup: BeautifulSoup, styles: dict[str, Any]) -> None:
    block_props = styles.get("code_block")
    header_props = styles.get("code_header")
    for pre in list(soup.find_all("pre")):
        block = soup.new_tag("section")
        if isinstance(block_props, dict):
            block["style"] = _style(block_props)
        header = soup.new_tag("section")
        if isinstance(header_props, dict):
            header["style"] = _style(header_props)
        pre.wrap(block)
        block.insert(0, header)


def _badge_lists(soup: BeautifulSoup, styles: dict[str, Any]) -> None:
    for lst in reversed(soup.find_all(["ul", "ol"])):
        items = lst.find_all("li", recursive=False)
        if not items:
            continue
        wrap = soup.new_tag("section")
        wrapper_props = styles.get("list_wrapper")
        if isinstance(wrapper_props, dict):
            wrap["style"] = _style(wrapper_props)
        ordered = lst.name == "ol"
        for idx, li in enumerate(items):
            row = soup.new_tag("section")
            row_props = styles.get("list_item_row")
            if isinstance(row_props, dict):
                row["style"] = _style(row_props)
            bullet_key = "ol_item_bullet" if ordered else "list_item_bullet"
            bullet = soup.new_tag("span")
            bullet_props = styles.get(bullet_key)
            if isinstance(bullet_props, dict):
                bullet["style"] = _style(bullet_props)
            bullet.string = str(idx + 1) if ordered else "•"
            text = soup.new_tag("span")
            text_props = styles.get("list_item_text")
            if isinstance(text_props, dict):
                text["style"] = _style(text_props)
            for child in list(li.children):
                text.append(child.extract())
            row.append(bullet)
            row.append(text)
            wrap.append(row)
        lst.replace_with(wrap)


def _lead(soup: BeautifulSoup, colors: dict[str, Any]) -> None:
    """Enlarge the first top-level paragraph as an editorial lead."""
    accent = colors.get("accent", "#333333")
    for p in soup.find_all("p"):
        if p.parent is soup and p.find_parent("blockquote") is None:
            css = (
                f"font-size:16px;color:{accent};font-weight:600;"
                "line-height:1.8;letter-spacing:0.5px"
            )
            existing = p.get("style")
            p["style"] = f"{existing};{css}" if existing else css
            break


def _card_group(soup: BeautifulSoup, colors: dict[str, Any]) -> None:
    """Group each section into a rounded card container.

    标准文章是「## 主标题 + ### 小节」：主标题不建卡片，每个 ### 小节建一张。
    没有 ### 时退回按 ## 分节；仅有一个 ##（只有主标题）时不建卡片。
    """
    top = [c for c in soup.contents if getattr(c, "name", None) is not None]
    boundaries = [i for i, c in enumerate(top) if c.name == "h3"]
    if not boundaries:
        h2 = [i for i, c in enumerate(top) if c.name == "h2"]
        if len(h2) < 2:
            return
        boundaries = h2
    background = colors.get("blockquote_bg", "#f6f6f6")
    spans = [
        (start, boundaries[k + 1] if k + 1 < len(boundaries) else len(top))
        for k, start in enumerate(boundaries)
    ]
    for start, end in spans:
        card = soup.new_tag("section")
        card["style"] = (
            f"background:{background};border-radius:12px;padding:20px;"
            "margin-top:28px;margin-bottom:8px;box-sizing:border-box"
        )
        for element in top[start:end]:
            card.append(element.extract())
        soup.append(card)


def _finish(soup: BeautifulSoup, styles: dict[str, Any]) -> str:
    wrapper = soup.new_tag("section")
    wrapper_props = styles.get("wrapper")
    if isinstance(wrapper_props, dict):
        wrapper["style"] = _style(wrapper_props)
    for child in list(soup.contents):
        wrapper.append(child.extract())
    return str(wrapper)


def _render_essay(soup, styles, colors):
    _apply_default_lists(soup)
    _apply_paint(soup, styles)
    return _finish(soup, styles)


def _render_newspaper(soup, styles, colors):
    _frame_images(soup, styles)
    _apply_default_lists(soup)
    _apply_paint(soup, styles)
    _lead(soup, colors)
    return _finish(soup, styles)


def _render_magazine(soup, styles, colors):
    _frame_images(soup, styles)
    _chrome_code(soup, styles)
    _badge_lists(soup, styles)
    _apply_paint(soup, styles)
    return _finish(soup, styles)


def _render_card(soup, styles, colors):
    _frame_images(soup, styles)
    _chrome_code(soup, styles)
    _badge_lists(soup, styles)
    _card_group(soup, colors)
    _apply_paint(soup, styles)
    return _finish(soup, styles)


def _render_tech(soup, styles, colors):
    _chrome_code(soup, styles)
    _apply_default_lists(soup)
    _apply_paint(soup, styles)
    return _finish(soup, styles)


LAYOUTS: dict[str, Callable[[BeautifulSoup, dict[str, Any], dict[str, Any]], str]] = {
    "essay": _render_essay,
    "newspaper": _render_newspaper,
    "magazine": _render_magazine,
    "card": _render_card,
    "tech": _render_tech,
}


def render_layout(soup: BeautifulSoup, theme: dict[str, Any]) -> str:
    """Render a sanitized markdown soup into a layout-specific WeChat fragment."""
    _sanitize(soup)
    builder = LAYOUTS[theme.get("layout", "essay")]
    return builder(soup, theme.get("styles", {}), theme.get("colors", {}))
