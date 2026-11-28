from __future__ import annotations

import json
from pathlib import Path

from ordo_scribe.package.frontmatter import parse_frontmatter_document
from tools.maintenance.audit_publication_packages import audit_packages


def _legacy_package(path: Path, article_id: str) -> None:
    path.write_text(
        f"---\narticle_id: {article_id}\npublish_ready: true\n---\n\n## 标题\n\n正文不变。\n",
        encoding="utf-8",
    )


def test_audit_demotes_only_unfinished_invalid_packages(tmp_path: Path) -> None:
    watch = tmp_path / "润色"
    watch.mkdir()
    pending = watch / "pending.md"
    completed = watch / "completed.md"
    _legacy_package(pending, "pending")
    _legacy_package(completed, "completed")
    state = tmp_path / "state.json"
    state.write_text(
        json.dumps(
            {
                "articles": {
                    "pending": {"article_stage": "pending"},
                    "completed": {"article_stage": "completed"},
                }
            }
        ),
        encoding="utf-8",
    )

    summary, _ = audit_packages(watch, state, demote_invalid=True)

    pending_meta, pending_body = parse_frontmatter_document(
        pending.read_text(encoding="utf-8")
    )
    completed_meta, _ = parse_frontmatter_document(
        completed.read_text(encoding="utf-8")
    )
    assert summary.demoted == 1
    assert summary.completed_legacy == 1
    assert pending_meta["publish_ready"] is False
    assert completed_meta["publish_ready"] is True
    assert pending_body == "## 标题\n\n正文不变。\n"
