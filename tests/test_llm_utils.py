from pathlib import Path

from shared.llm import parse_json_from_llm_text, render_prompt_template


def test_parse_json_from_markdown_block():
    raw = "说明文字\n```json\n{\"articles\": [{\"title\": \"稳定\"}]}\n```\n结束"

    data = parse_json_from_llm_text(raw)

    assert data == {"articles": [{"title": "稳定"}]}


def test_parse_json_array_from_prefixed_text():
    raw = "下面是结果：\n[{\"name\": \"A\"}, {\"name\": \"B\"}]\n谢谢"

    data = parse_json_from_llm_text(raw)

    assert data == [{"name": "A"}, {"name": "B"}]


def test_render_prompt_replaces_known_placeholders_and_preserves_user_braces(tmp_path: Path):
    template = tmp_path / "prompt.md"
    template.write_text("正文：{original_article_text}\n提示：{hot_news_instruction}", encoding="utf-8")
    user_text = "这里有用户正文 {不要替换}"

    rendered = render_prompt_template(
        template,
        {
            "original_article_text": user_text,
            "hot_news_instruction": "无需热点",
        },
    )

    assert "正文：这里有用户正文 {不要替换}" in rendered
    assert "提示：无需热点" in rendered


def test_render_prompt_does_not_replace_placeholders_inside_inserted_values(tmp_path: Path):
    template = tmp_path / "prompt.md"
    template.write_text(
        "正文：{original_article_text}\n提示：{hot_news_instruction}",
        encoding="utf-8",
    )
    user_text = "这里有用户正文 {hot_news_instruction}"

    rendered = render_prompt_template(
        template,
        {
            "original_article_text": user_text,
            "hot_news_instruction": "无需热点",
        },
    )

    assert "正文：这里有用户正文 {hot_news_instruction}" in rendered
    assert "提示：无需热点" in rendered
