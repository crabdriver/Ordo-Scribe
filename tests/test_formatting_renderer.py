from __future__ import annotations

from pathlib import Path

from ordo_scribe.formatting.renderer import render_article_assets, render_wechat_html


SAMPLE_MARKDOWN = """\
# 示例标题

正文含有 **重点**。

> 一段引用。

| 项目 | 状态 |
| --- | --- |
| 排版 | 完成 |
"""


def test_wechat_renderer_uses_inline_styles_only() -> None:
    html = render_wechat_html(SAMPLE_MARKDOWN, theme_id="sspai")

    assert "<style" not in html
    assert "<script" not in html
    # 标题 H1/H2 会被去重（平台已有标题栏），不再断言其存在；
    # 改为断言内联 style 确实被应用到了内容元素上。
    assert 'style="' in html
    assert "<blockquote" in html
    assert "<table" in html


def test_render_article_assets_stays_inside_output_root(tmp_path: Path) -> None:
    article_path, preview_path = render_article_assets(
        SAMPLE_MARKDOWN,
        theme_id="sspai",
        output_dir=tmp_path,
    )

    assert article_path == tmp_path / "article.wechat.html"
    assert preview_path == tmp_path / "preview.html"
    assert article_path.is_file()
    assert preview_path.is_file()
    assert article_path.resolve().is_relative_to(tmp_path.resolve())
    assert preview_path.resolve().is_relative_to(tmp_path.resolve())
