"""Final-review result validation and approval digest; no writing policy."""
from __future__ import annotations
import hashlib
import re
from typing import Any

CONTENT_REVIEW_VERSION = 1

_NON_SUBSTANTIVE_ISSUE_RE = re.compile(
    r"(?:[，,；;：:—\-]\s*(?:(?:基本[^，。；]*[，,]\s*)|(?:但|仍|基本)\s*)?"
    r"(?:可接受|符合要求|不判缺漏|不构成缺漏|不判不完整|不判未通过|属于正常排版|不要求保留[^。]*|删除可以)"
    r"[。！？!?.”\"’']*$|此条不列入)"
)


def content_review_hash(text: str) -> str:
    """Hash exact normalized body approved by final review."""
    return hashlib.sha256(text.strip().encode("utf-8")).hexdigest()


def filter_substantive_issues(issues: list[str]) -> list[str]:
    """Drop review notes that explicitly conclude an item is acceptable or excluded."""
    kept: list[str] = []
    for raw in issues:
        if not isinstance(raw, str):
            continue
        text = raw.strip()
        if not text or _NON_SUBSTANTIVE_ISSUE_RE.search(text):
            continue
        kept.append(text)
    return kept


def strict_object_verdict(result: Any) -> tuple[bool, list[str]]:
    """Accept only coherent ``{"pass": bool, "issues": list[str]}`` results."""
    if not isinstance(result, dict):
        return False, ["终审返回格式无效：必须为 JSON 对象"]
    passed = result.get("pass")
    issues = result.get("issues")
    if type(passed) is not bool or not isinstance(issues, list):
        return False, ["终审返回格式无效：pass 必须为布尔值，issues 必须为数组"]
    if any(not isinstance(issue, str) or not issue.strip() for issue in issues):
        return False, ["终审返回格式无效：issues 必须是非空字符串数组"]
    normalized = [issue.strip() for issue in issues]
    if passed and normalized:
        return False, ["终审结果矛盾：pass=true 但仍包含问题"]
    if not passed and not normalized:
        return False, ["终审拒绝但未提供问题说明"]
    return passed, normalized
