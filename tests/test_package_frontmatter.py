from pathlib import Path

import pytest

from ordo_scribe.package.frontmatter import (
    parse_frontmatter_document,
    update_frontmatter_atomic,
)


def test_update_changes_only_frontmatter_keys(tmp_path: Path):
    article = tmp_path / "article.md"
    article.write_text(
        "---\n"
        "article_id: stable-id\n"
        "publish_ready: false\n"
        'cover_status: "pending"\n'
        "platform_covers:\n"
        "  wechat: assets/stable-id/cover.png\n"
        "---\n\n"
        "正文出现 publish_ready: false 不应被修改\n",
        encoding="utf-8",
    )

    update_frontmatter_atomic(
        article,
        {
            "publish_ready": True,
            "cover_status": "ready",
        },
    )

    text = article.read_text(encoding="utf-8")
    metadata, body = parse_frontmatter_document(text)
    assert metadata["publish_ready"] is True
    assert metadata["cover_status"] == "ready"
    assert metadata["platform_covers"] == {
        "wechat": "assets/stable-id/cover.png"
    }
    assert "正文出现 publish_ready: false 不应被修改" in body
    assert text.count("publish_ready: true") == 1


def test_update_refuses_document_without_frontmatter(tmp_path: Path):
    article = tmp_path / "article.md"
    article.write_text("# 标题\n", encoding="utf-8")

    with pytest.raises(ValueError, match="frontmatter"):
        update_frontmatter_atomic(article, {"publish_ready": True})

    assert article.read_text(encoding="utf-8") == "# 标题\n"




def test_parse_rejects_duplicate_keys():
    with pytest.raises(ValueError, match="重复"):
        parse_frontmatter_document(
            "---\n"
            "publish_ready: false\n"
            "publish_ready: true\n"
            "---\n\n"
            "正文\n"
        )
