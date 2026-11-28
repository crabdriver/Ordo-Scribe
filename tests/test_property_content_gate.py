"""content_gate 终审协议属性测试：判定一致性、verdict 契约、hash 契约。"""
from __future__ import annotations

import re

from hypothesis import given, settings
from hypothesis import strategies as st

from ordo_scribe.content_gate import (
    content_review_hash,
    strict_object_verdict,
)


@given(
    st.dictionaries(
        st.text(),
        st.one_of(st.booleans(), st.none(), st.integers(), st.text(), st.lists(st.text())),
        min_size=0,
        max_size=8,
    )
)
@settings(max_examples=150, deadline=5000)
def test_strict_verdict_never_accepts_garbage(result):
    ok, issues = strict_object_verdict(result)
    if ok:
        # 通过必须满足：pass 为 True 且 issues 中没有任何非空问题
        assert result.get("pass") is True
        assert isinstance(result.get("issues"), list)
        assert all(not isinstance(issue, str) or not issue.strip() for issue in result["issues"])
    else:
        # 拒绝必须给出非空、非空白的说明
        assert issues
        assert all(isinstance(issue, str) and issue.strip() for issue in issues)


@given(st.text(), st.text())
@settings(max_examples=120, deadline=5000)
def test_content_review_hash_contract(a, b):
    digest = content_review_hash(a)
    assert re.fullmatch(r"[0-9a-f]{64}", digest)
    # strip 归一化：正文先 strip 再哈希
    assert content_review_hash(a.strip()) == digest
    # 不同正文（去空白后）必不同摘要
    if a.strip() != b.strip():
        assert digest != content_review_hash(b)
