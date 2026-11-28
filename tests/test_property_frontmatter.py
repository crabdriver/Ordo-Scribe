"""frontmatter 解析/渲染 round-trip 属性测试。

契约：对任意合法 metadata（支持的值类型）+ 任意正文：
  render → parse 必须精确还原；二次 render 幂等。
2026-08-19：本文件首个版本抓到真实 bug —— 嵌套/裸值键的字符串
"true"、"123"、"" 等被裸渲染后会被 _parse_scalar 误读为 bool/int/空映射，
导致 update_frontmatter_atomic 往返后类型静默错乱。
"""
from __future__ import annotations

import re
import string

from hypothesis import given, settings
from hypothesis import strategies as st

from ordo_scribe.package.frontmatter import (
    _PLAIN_STRING_KEYS,
    parse_frontmatter_document,
    render_frontmatter_document,
)


_KEY = st.from_regex(r"[A-Za-z_][A-Za-z0-9_-]*", fullmatch=True)
_STRING = st.text()
_TOP_VALUE = st.one_of(st.booleans(), st.none(), st.integers(), _STRING)
_NESTED_VALUE = st.text().filter(lambda s: "\n" not in s and "\r" not in s)
_METADATA = st.dictionaries(_KEY, _TOP_VALUE, min_size=0, max_size=8)
_NESTED_METADATA = st.dictionaries(
    _KEY, st.dictionaries(_KEY, _NESTED_VALUE, min_size=0, max_size=6), min_size=0, max_size=4
)
_BODY = st.text()


def _normalized_body(body: str) -> str:
    """render/parse 双方都剥掉正文开头的第一个换行（既有归一化契约）。"""
    if body.startswith("\r\n"):
        return body[2:]
    if body.startswith("\n"):
        return body[1:]
    return body


@given(_METADATA, _BODY)
@settings(max_examples=150, deadline=5000)
def test_roundtrip_top_level_scalars(metadata, body):
    text = render_frontmatter_document(metadata, body)
    parsed, parsed_body = parse_frontmatter_document(text)
    assert parsed == metadata
    assert parsed_body == _normalized_body(body)


@given(_NESTED_METADATA, _BODY)
@settings(max_examples=150, deadline=5000)
def test_roundtrip_nested_strings(metadata, body):
    text = render_frontmatter_document(metadata, body)
    parsed, parsed_body = parse_frontmatter_document(text)
    assert parsed == metadata, (parsed, text)
    assert parsed_body == _normalized_body(body)


@given(st.dictionaries(_KEY, _NESTED_VALUE, min_size=0, max_size=8), _BODY)
@settings(max_examples=150, deadline=5000)
def test_roundtrip_plain_string_keys(metadata, body):
    """裸渲染键（_PLAIN_STRING_KEYS 语义）的字符串必须精确往返。"""
    plain = {key: value for key, value in metadata.items() if key in _PLAIN_STRING_KEYS}
    text = render_frontmatter_document(plain, body)
    parsed, parsed_body = parse_frontmatter_document(text)
    assert parsed == plain, (parsed, text)
    assert parsed_body == _normalized_body(body)


@given(_NESTED_METADATA, _BODY)
@settings(max_examples=100, deadline=5000)
def test_render_is_idempotent(metadata, body):
    first = render_frontmatter_document(metadata, body)
    parsed, _ = parse_frontmatter_document(first)
    second = render_frontmatter_document(parsed, body)
    assert second == first


@given(_BODY)
@settings(max_examples=100, deadline=5000)
def test_body_with_arbitrary_content_survives(body):
    text = render_frontmatter_document({"a": 1}, body)
    _, parsed_body = parse_frontmatter_document(text)
    assert parsed_body == _normalized_body(body)