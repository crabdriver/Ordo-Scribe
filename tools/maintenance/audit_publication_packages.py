#!/usr/bin/env python3
"""Audit top-level publication packages; optionally demote unsafe pending ones."""

from __future__ import annotations

import argparse
import json
import sys
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent.parent
sys.path.insert(0, str(ROOT))

from ordo_scribe.package.frontmatter import (  # noqa: E402
    parse_frontmatter_document,
    update_frontmatter_atomic,
)
from ordo_scribe.package.readiness import validate_package  # noqa: E402


@dataclass(frozen=True)
class AuditSummary:
    scanned: int = 0
    ready: int = 0
    invalid_ready: int = 0
    demoted: int = 0
    completed_legacy: int = 0


def _load_publish_state(path: Path) -> dict:
    if not path.is_file():
        return {}
    data = json.loads(path.read_text(encoding="utf-8"))
    articles = data.get("articles", {})
    return articles if isinstance(articles, dict) else {}


def audit_packages(
    watch_dir: Path,
    publish_state_path: Path,
    *,
    demote_invalid: bool = False,
) -> tuple[AuditSummary, list[str]]:
    state = _load_publish_state(publish_state_path)
    summary = AuditSummary()
    details: list[str] = []
    for article in sorted(watch_dir.glob("*.md")):
        summary = AuditSummary(
            scanned=summary.scanned + 1,
            ready=summary.ready,
            invalid_ready=summary.invalid_ready,
            demoted=summary.demoted,
            completed_legacy=summary.completed_legacy,
        )
        try:
            metadata, body_before = parse_frontmatter_document(
                article.read_text(encoding="utf-8")
            )
        except (OSError, UnicodeError, ValueError) as exc:
            details.append(f"{article.name}: frontmatter 无效：{exc}")
            continue
        if metadata.get("publish_ready") is not True:
            continue
        summary = AuditSummary(
            scanned=summary.scanned,
            ready=summary.ready + 1,
            invalid_ready=summary.invalid_ready,
            demoted=summary.demoted,
            completed_legacy=summary.completed_legacy,
        )
        try:
            validate_package(article)
            continue
        except (OSError, ValueError) as exc:
            reason = str(exc)
        summary = AuditSummary(
            scanned=summary.scanned,
            ready=summary.ready,
            invalid_ready=summary.invalid_ready + 1,
            demoted=summary.demoted,
            completed_legacy=summary.completed_legacy,
        )
        article_id = str(metadata.get("article_id") or article.stem)
        stage = state.get(article_id, {}).get("article_stage")
        if stage == "completed":
            summary = AuditSummary(
                scanned=summary.scanned,
                ready=summary.ready,
                invalid_ready=summary.invalid_ready,
                demoted=summary.demoted,
                completed_legacy=summary.completed_legacy + 1,
            )
            details.append(f"{article.name}: 已完成历史包，保留只读状态；{reason}")
            continue
        if demote_invalid:
            update_frontmatter_atomic(
                article, {"publish_ready": False, "package_hash": ""}
            )
            _, body_after = parse_frontmatter_document(
                article.read_text(encoding="utf-8")
            )
            if body_after != body_before:
                raise RuntimeError(f"降级时正文发生变化: {article}")
            summary = AuditSummary(
                scanned=summary.scanned,
                ready=summary.ready,
                invalid_ready=summary.invalid_ready,
                demoted=summary.demoted + 1,
                completed_legacy=summary.completed_legacy,
            )
            details.append(f"{article.name}: 已降为不可发布；{reason}")
        else:
            details.append(f"{article.name}: 待降级；{reason}")
    return summary, details


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--watch-dir", type=Path, required=True)
    parser.add_argument("--publish-state", type=Path, required=True)
    parser.add_argument("--demote-invalid", action="store_true")
    args = parser.parse_args()
    summary, details = audit_packages(
        args.watch_dir,
        args.publish_state,
        demote_invalid=args.demote_invalid,
    )
    unsafe_active = summary.invalid_ready - summary.completed_legacy
    print(
        f"scanned={summary.scanned} ready={summary.ready} "
        f"invalid_ready={summary.invalid_ready} demoted={summary.demoted} "
        f"completed_legacy={summary.completed_legacy} unsafe_active={unsafe_active}"
    )
    for detail in details:
        print(detail)
    return 1 if unsafe_active and not args.demote_invalid else 0


if __name__ == "__main__":
    raise SystemExit(main())
