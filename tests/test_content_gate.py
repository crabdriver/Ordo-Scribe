from __future__ import annotations

from ordo_scribe.content_gate import (
    strict_object_verdict,
)


def test_strict_verdict_rejects_malformed_or_contradictory_results() -> None:
    assert strict_object_verdict({"pass": "true", "issues": []})[0] is False
    assert strict_object_verdict({"pass": True, "issues": ["仍有问题"]})[0] is False
    assert strict_object_verdict({"pass": False, "issues": []})[0] is False
    assert strict_object_verdict({"pass": True, "issues": []}) == (True, [])
