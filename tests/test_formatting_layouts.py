"""布局维度护栏：主题必须声明可解析布局、不得有死样式 key、不同布局必须产出不同结构。

这些测试守护 2026 布局重构的核心契约：换主题不再只是换颜色，而是换结构。
"""
from __future__ import annotations

from collections import Counter

from bs4 import BeautifulSoup

from ordo_scribe.formatting.layouts import LAYOUT_IDS, reachable_style_keys
from ordo_scribe.formatting.renderer import render_wechat_html
from ordo_scribe.formatting.themes import THEMES_DIR, load_theme


RICH_MD = """## 标题

正文第一段。

### 小节

正文内容。

![图](http://x.com/a.png)

- 甲
- 乙

```python
print(1)
```
"""


def _tag_multiset(html: str) -> Counter[str]:
    soup = BeautifulSoup(html, "html.parser")
    return Counter(t.name for t in soup.find_all(True))


def test_every_theme_declares_valid_layout() -> None:
    for path in sorted(THEMES_DIR.glob("*.json")):
        theme = load_theme(path.stem)
        assert theme["layout"] in LAYOUT_IDS, f"{path.stem}: {theme.get('layout')}"


def test_no_theme_declares_dead_style_keys() -> None:
    """任何主题声明的 styles key 都必须能被其布局产出，否则就是死配置。"""
    for path in sorted(THEMES_DIR.glob("*.json")):
        theme = load_theme(path.stem)
        styles = set(theme["styles"])
        reachable = reachable_style_keys(theme["layout"])
        dead = styles - reachable
        assert not dead, f"{path.stem}: 死样式 key {sorted(dead)}"


def test_different_layouts_produce_different_skeletons() -> None:
    themes = {
        "essay": "minimal-gray",
        "newspaper": "newspaper",
        "magazine": "magazine",
        "card": "bold-blue",
        "tech": "github",
    }
    signatures = {layout: _tag_multiset(render_wechat_html(RICH_MD, theme_id))
                  for layout, theme_id in themes.items()}
    names = list(signatures)
    for i in range(len(names)):
        for j in range(i + 1, len(names)):
            assert signatures[names[i]] != signatures[names[j]], (
                f"{names[i]} 与 {names[j]} 骨架相同: {signatures[names[i]]}"
            )


def test_same_layout_different_colors_keep_skeleton() -> None:
    gray = render_wechat_html(RICH_MD, "minimal-gray")
    red = render_wechat_html(RICH_MD, "minimal-red")
    assert _tag_multiset(gray) == _tag_multiset(red)
    assert gray != red


def test_magazine_list_uses_badge_rows() -> None:
    html = render_wechat_html("- 甲\n- 乙\n", "magazine")
    assert "•" in html
    soup = BeautifulSoup(html, "html.parser")
    assert soup.find("ul") is None
    assert soup.find("ol") is None
    assert soup.find("li") is None


def test_card_groups_sections_into_cards() -> None:
    html = render_wechat_html(
        "## 标题\n\n导语段。\n\n### 甲\n\n内容一\n\n### 乙\n\n内容二\n", "bold-blue"
    )
    soup = BeautifulSoup(html, "html.parser")
    cards = [
        s for s in soup.find_all("section")
        if "border-radius:12px" in (s.get("style") or "")
    ]
    assert len(cards) == 2
    # 主标题（##）不进入卡片
    h2 = soup.find("h2")
    assert h2 is not None
    assert "border-radius:12px" not in (h2.find_parent("section").get("style") or "")


def test_card_group_falls_back_to_h2_and_skips_single_h2() -> None:
    # 无 ### 但有多个 ##：按 ## 分节建卡片
    html = render_wechat_html("## 甲\n\n内容一\n\n## 乙\n\n内容二\n", "bold-blue")
    soup = BeautifulSoup(html, "html.parser")
    cards = [s for s in soup.find_all("section") if "border-radius:12px" in (s.get("style") or "")]
    assert len(cards) == 2

    # 只有一个 ##（仅主标题）：不建卡片
    html2 = render_wechat_html("## 标题\n\n只有正文段落。\n", "bold-blue")
    soup2 = BeautifulSoup(html2, "html.parser")
    cards2 = [s for s in soup2.find_all("section") if "border-radius:12px" in (s.get("style") or "")]
    assert len(cards2) == 0


def test_tech_adds_code_chrome_essay_does_not() -> None:
    md = "```\nprint(1)\n```\n"
    tech = BeautifulSoup(render_wechat_html(md, "github"), "html.parser")
    essay = BeautifulSoup(render_wechat_html(md, "minimal-gray"), "html.parser")
    tech_pre = tech.find("pre")
    assert tech_pre is not None
    assert tech_pre.find_parent("section") is not None
    assert tech_pre.find_previous_sibling() is not None
    assert len(essay.find_all("section")) == 1
