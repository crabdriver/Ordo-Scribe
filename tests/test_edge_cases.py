"""边界用例：空值 / 异常 / 极端输入（与属性测试互补的确定性回归用例）。

保留 frontmatter、审核协议、状态和 LLM 解析的确定性回归。
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from ordo_scribe.content_gate import (
    content_review_hash,
    strict_object_verdict,
)
from ordo_scribe.package.frontmatter import (
    parse_frontmatter_document,
    render_frontmatter_document,
    update_frontmatter_atomic,
)
from shared import state
from shared.llm import _normalize_openai_base_url, parse_json_from_llm_text


# ── frontmatter：空值 / 异常 / 极端输入 ─────────────────────────────


def test_parse_empty_document_raises():
    with pytest.raises(ValueError, match="起始分隔符"):
        parse_frontmatter_document("")


def test_parse_bare_delimiters_yield_empty_metadata():
    assert parse_frontmatter_document("---\n---") == ({}, "")


def test_parse_missing_end_delimiter_raises():
    with pytest.raises(ValueError, match="结束分隔符"):
        parse_frontmatter_document("---\na: 1\n")


def test_parse_indent_without_parent_raises():
    with pytest.raises(ValueError, match="父键"):
        parse_frontmatter_document("---\n  a: 1\n---\n")


def test_parse_nested_duplicate_key_raises():
    with pytest.raises(ValueError, match="重复键"):
        parse_frontmatter_document("---\nA:\n  a: 1\n  a: 2\n---\n")


def test_parse_invalid_key_chars_raises():
    with pytest.raises(ValueError, match="键无效"):
        parse_frontmatter_document("---\n中文键: 1\n---\n")
    with pytest.raises(ValueError, match="键无效"):
        parse_frontmatter_document("---\n-abc: 1\n---\n")


def test_render_unsupported_value_types_raise_type_error():
    with pytest.raises(TypeError, match="类型"):
        render_frontmatter_document({"a": 1.5}, "")
    with pytest.raises(TypeError, match="类型"):
        render_frontmatter_document({"a": [1, 2]}, "")


@pytest.mark.parametrize(
    "value",
    ["true", "false", "null", "123", "-7", "0", "", "'x'", "'", "  ", " a", "a ", '"lead', "x\x1e\t:", "x\u0085y", "x\u2028y"],
)
def test_roundtrip_collision_strings_exact(tmp_path, value):
    """2026-08-19 属性测试抓到的 bug 回归：裸值碰撞字符串必须精确往返。"""
    path = tmp_path / "a.md"
    path.write_text("---\nstable: 1\n---\n\n正文\n", encoding="utf-8")
    update_frontmatter_atomic(path, {"template_theme": value})
    metadata, body = parse_frontmatter_document(path.read_text(encoding="utf-8"))
    assert metadata["template_theme"] == value
    assert metadata["stable"] == 1
    assert body == "正文\n"
    # 再次 update 幂等
    update_frontmatter_atomic(path, {"template_theme": value})
    metadata, _ = parse_frontmatter_document(path.read_text(encoding="utf-8"))
    assert metadata["template_theme"] == value


def test_nested_collision_strings_exact(tmp_path):
    path = tmp_path / "a.md"
    path.write_text("---\nplatform_covers:\n  wechat: assets/x/cover.png\n---\n\n正文\n", encoding="utf-8")
    update_frontmatter_atomic(path, {"platform_covers": {"wechat": "true", "zhihu": "123"}})
    metadata, _ = parse_frontmatter_document(path.read_text(encoding="utf-8"))
    assert metadata["platform_covers"] == {"wechat": "true", "zhihu": "123"}


def test_huge_string_value_roundtrip():
    value = "x" * 100_000
    text = render_frontmatter_document({"note": value}, "")
    parsed, _ = parse_frontmatter_document(text)
    assert parsed["note"] == value


def test_body_containing_delimiter_lines_preserved():
    body = "前文\n---\n---\n中间\n...\n后文"
    text = render_frontmatter_document({"a": 1}, body)
    _, parsed_body = parse_frontmatter_document(text)
    assert parsed_body == body


def test_crlf_document_parses():
    metadata, body = parse_frontmatter_document("---\r\na: 1\r\n---\r\n\r\n正文\r\n")
    assert metadata == {"a": 1}
    assert body == "正文\r\n"


def test_update_frontmatter_atomic_leaves_no_temp_files(tmp_path):
    path = tmp_path / "a.md"
    path.write_text("---\na: 1\n---\n\n正文\n", encoding="utf-8")
    update_frontmatter_atomic(path, {"b": 2})
    assert sorted(p.name for p in tmp_path.iterdir()) == ["a.md"]


# ── content_gate：空值 / 异常 / 极端输入 ─────────────────────────────


@pytest.mark.parametrize(
    "result",
    [
        None,
        {"pass": 1, "issues": []},
        {"pass": True, "issues": "no"},
        {"pass": True, "issues": ["ok", 3]},
        {"pass": True, "issues": ["ok", ""]},
        {"pass": True, "issues": ["矛盾"]},
        {"pass": False, "issues": []},
        {"pass": False, "issues": ["   "]},
    ],
)
def test_strict_verdict_rejects_invalid_shapes(result):
    ok, issues = strict_object_verdict(result)
    assert ok is False
    assert issues and all(isinstance(i, str) and i.strip() for i in issues)


def test_strict_verdict_accepts_valid_shapes():
    assert strict_object_verdict({"pass": True, "issues": []}) == (True, [])
    assert strict_object_verdict({"pass": False, "issues": [" 问题 "]}) == (False, ["问题"])


def test_review_hash_empty_and_normalization():
    assert content_review_hash("") == content_review_hash("   ")
    assert len(content_review_hash("正文")) == 64


def test_resolve_unique_article_id_increments_existing_suffix(tmp_path):
    polish = tmp_path / "润色"
    polish.mkdir()
    (polish / "abc.md").write_text("1", encoding="utf-8")
    (polish / "abc-r2.md").write_text("2", encoding="utf-8")
    assert state.resolve_unique_article_id(polish, "abc") == "abc-r3"


def test_load_state_missing_file_defaults():
    assert state.load_state(Path("/nonexistent/state.json")) == {"topics": {}}


def test_load_state_corrupt_json_raises(tmp_path):
    path = tmp_path / "state.json"
    path.write_text("{not json", encoding="utf-8")
    with pytest.raises(Exception):
        state.load_state(path)


def test_load_state_non_dict_raises(tmp_path):
    path = tmp_path / "state.json"
    path.write_text(json.dumps([1, 2]), encoding="utf-8")
    with pytest.raises(ValueError, match="状态格式无效"):
        state.load_state(path)


# ── llm：空值 / 异常 / 极端输入 ──────────────────────────────────────


def test_parse_json_empty_raises():
    with pytest.raises(Exception):
        parse_json_from_llm_text("")


def test_parse_json_scalar_passthrough_documented():
    # 契约边界：整段是合法 JSON 标量时按原样返回（调用方负责校验容器）
    assert parse_json_from_llm_text("null") is None
    assert parse_json_from_llm_text("123") == 123


def test_parse_json_first_code_block_wins():
    raw = "```json\n{\"a\": 1}\n```\n```json\n{\"b\": 2}\n```"
    assert parse_json_from_llm_text(raw) == {"a": 1}


def test_normalize_base_url_trailing_slash_and_whitespace():
    assert _normalize_openai_base_url("http://api.example/") == "http://api.example/v1"
    assert _normalize_openai_base_url("  http://api.example  ") == "http://api.example/v1"
    assert _normalize_openai_base_url("http://api.example/v2") == "http://api.example/v2"
