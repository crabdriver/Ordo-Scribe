"""llm 纯函数属性测试：JSON 包裹提取、任意文本容器或异常、base_url 归一化。"""
from __future__ import annotations

import json

from hypothesis import given, settings
from hypothesis import strategies as st

from shared.llm import _normalize_openai_base_url, parse_json_from_llm_text


_JSON_VALUE = st.one_of(
    st.dictionaries(st.text(), st.one_of(st.text(), st.integers(), st.booleans(), st.none()), max_size=6),
    st.lists(st.one_of(st.text(), st.integers(), st.booleans(), st.none()), max_size=6),
)


@given(_JSON_VALUE)
@settings(max_examples=150, deadline=5000)
def test_parse_json_wrapped_roundtrip(value):
    raw_json = json.dumps(value, ensure_ascii=False)
    # 前后带说明文字（说明文字不含 { } [ ]，避免截断逻辑被干扰）
    wrapped = f"以下是结果：\n{raw_json}\n请查收"
    assert parse_json_from_llm_text(wrapped) == value
    # 代码块包裹
    fenced = f"```json\n{raw_json}\n```"
    assert parse_json_from_llm_text(fenced) == value
    # 纯 JSON
    assert parse_json_from_llm_text(raw_json) == value


def _is_whole_scalar(text: str) -> bool:
    """整段文本本身是合法 JSON 标量（parse 会直接返回该标量而非容器）。"""
    s = text.strip()
    if not s:
        return False
    try:
        value = json.loads(s)
    except Exception:
        return False
    return not isinstance(value, (dict, list))


@given(st.text().filter(lambda t: not _is_whole_scalar(t)))
@settings(max_examples=150, deadline=5000)
def test_parse_json_returns_container_or_raises(raw):
    """契约：非纯标量输入，要么返回 dict/list，要么抛异常——绝不静默返回标量。"""
    try:
        out = parse_json_from_llm_text(raw)
    except Exception:
        return
    assert isinstance(out, (dict, list)), (out, raw)


@given(st.from_regex(r"https?://[A-Za-z0-9.\-]+", fullmatch=True))
@settings(max_examples=80, deadline=5000)
def test_base_url_without_path_appends_v1(base_url):
    out = _normalize_openai_base_url(base_url)
    assert out == base_url.rstrip("/") + "/v1"


@given(
    st.from_regex(r"https?://[A-Za-z0-9.\-]+/[A-Za-z0-9/._\-]+", fullmatch=True).filter(
        lambda u: not u.endswith("/")
    )
)
@settings(max_examples=80, deadline=5000)
def test_base_url_with_path_unchanged(base_url):
    assert _normalize_openai_base_url(base_url) == base_url


@given(st.from_regex(r"https?://[A-Za-z0-9.\-]+", fullmatch=True))
@settings(max_examples=50, deadline=5000)
def test_base_url_strips_surrounding_whitespace(base_url):
    padded = f"  {base_url}  "
    assert _normalize_openai_base_url(padded) == _normalize_openai_base_url(base_url)