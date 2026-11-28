"""renderer._strip_redundant_title 标题去重逻辑的单测。"""
from __future__ import annotations

from bs4 import BeautifulSoup

from ordo_scribe.formatting.renderer import _strip_redundant_title


def _soup(html: str) -> BeautifulSoup:
    return BeautifulSoup(html, "html.parser")


def test_strips_h2_and_paragraph_both_matching():
    """H2 + <p> 都匹配标题 → 全部删掉，正文从第二段开始。"""
    s = _soup(
        "<h2>标题</h2><p>标题</p><p>正文第一段。</p><p>正文第二段。</p>"
    )
    _strip_redundant_title(s, "标题")
    tags = [t.name for t in s.find_all() if t.name not in ("[document]",)]
    assert tags == ["p", "p"]
    assert s.find("p").get_text(strip=True) == "正文第一段。"


def test_strips_h1_and_paragraph_both_matching():
    """H1 + <p> 都匹配标题 → 全部删掉。"""
    s = _soup("<h1>我的文章</h1><p>我的文章</p><p>正文内容</p>")
    _strip_redundant_title(s, "我的文章")
    assert s.get_text(strip=True) == "正文内容"


def test_strips_only_h2_when_paragraph_differs():
    """H2 匹配但 <p> 不匹配（LLM 写了导语而非纯标题）→ 只删 H2。"""
    s = _soup("<h2>标题</h2><p>这是一篇关于标题的深度分析。</p><p>正文</p>")
    _strip_redundant_title(s, "标题")
    first = s.find()
    assert first.name == "p"
    assert first.get_text(strip=True).startswith("这是一篇")


def test_strips_only_paragraph_when_no_heading():
    """没有 H1/H2 但首段 <p> 匹配标题 → 删该段落。"""
    s = _soup("<p>完全相同的标题</p><p>正文开始</p>")
    _strip_redundant_title(s, "完全相同的标题")
    assert s.find("p").get_text(strip=True) == "正文开始"


def test_noop_when_no_match():
    """H2 和首段都不匹配标题 → 原样不动。"""
    original = "<h2>另一个标题</h2><p>导语段落</p><p>正文</p>"
    s = _soup(original)
    _strip_redundant_title(s, "完全不相关的标题")
    assert s.decode() == _soup(original).decode()


def test_noop_with_empty_title():
    """title 为空字符串 → 不做任何删除。"""
    s = _soup("<h2>T</h2><p>T</p><p>body</p>")
    _strip_redundant_title(s, "")
    assert len(s.find_all(["h1", "h2", "p"])) == 3


def test_tolerates_trailing_punctuation_in_paragraph():
    """<p> 标题带句号/逗号等标点 → 仍视为匹配并删除。"""
    s = _soup("<h2>标题</h2><p>标题，</p><p>正文</p>")
    _strip_redundant_title(s, "标题")
    assert s.find("p").get_text(strip=True) == "正文"


def test_does_not_strip_h3_even_if_matches():
    """H3 即使文本匹配也不删（只有 H1/H2 视为主标题）。

    因为首元素仍是 H3（未被删除），第二步「删首段 <p>」不会跨过 H3
    去匹配后面的 <p>——这是正确的：只处理紧邻开头的重复。
    """
    s = _soup("<h3>标题</h3><p>标题</p><p>正文</p>")
    _strip_redundant_title(s, "标题")
    assert s.find("h3") is not None
    # 首元素是 h3 → 第二步不触发 → 标题 <p> 保留
    ps = s.find_all("p")
    assert len(ps) == 2
    assert ps[0].get_text(strip=True) == "标题"
    assert ps[1].get_text(strip=True) == "正文"
