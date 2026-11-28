#!/usr/bin/env python3
"""对当前正文已有有效终审凭据的文章重新渲染和密封。

正文改动须先通过完整终审并更新审批凭据；本工具不生成或刷新审批。
已有有效凭据后：校验内容审批 → 重渲染排版资产（主题不变）→ 重新密封。

用法：
  .venv312/bin/python tools/maintenance/reseal_article.py <文章.md 路径>
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent.parent
sys.path.insert(0, str(ROOT))

from ordo_scribe.formatting.renderer import render_article_assets  # noqa: E402
from ordo_scribe.package.frontmatter import (  # noqa: E402
    parse_frontmatter_document,
    update_frontmatter_atomic,
)
from ordo_scribe.package.readiness import mark_package_ready, validate_content_approval  # noqa: E402

from ordo_scribe.delivery import register_sealed_article  # noqa: E402


def reseal(article_path: Path) -> None:
    validate_content_approval(article_path)
    text = article_path.read_text(encoding="utf-8")
    metadata, _ = parse_frontmatter_document(text)
    update_frontmatter_atomic(
        article_path,
        {
            # 先降级为未就绪，让 mark_package_ready 走「重算 package_hash」分支；
            # 否则已 ready 的文章会因旧 package_hash 不匹配被 validate_package 拦截。
            "publish_ready": False,
        },
    )
    theme = str(metadata.get("wechat_theme") or "sspai")
    article_id = str(metadata.get("article_id") or article_path.stem)
    asset_dir = article_path.parent / "assets" / article_id
    full_text = article_path.read_text(encoding="utf-8")  # 含更新后的 frontmatter
    render_article_assets(full_text, theme, asset_dir)
    package = mark_package_ready(article_path)
    prefix = package.article_id[:8]
    if len(prefix) == 8 and prefix.isdigit():
        day = f"{prefix[:4]}-{prefix[4:6]}-{prefix[6:8]}"
        document_root = article_path.parent.parent
        receipt = (
            document_root
            / ".ordo"
            / "receipts"
            / "scribe"
            / day
            / f"{package.article_id}.json"
        )
        if receipt.is_file():
            register_sealed_article(document_root, article_path, day=day)
    print(f"✅ 已重新密封：{article_path.name}（主题 {theme}）")


def main() -> int:
    parser = argparse.ArgumentParser(description="重新封存已经完整审核的指定文章。")
    parser.add_argument("path", type=Path, help="已审核文章 .md 的准确路径")
    args = parser.parse_args()
    if not args.path.is_file():
        print(f"文件不存在：{args.path}", file=sys.stderr)
        return 1
    reseal(args.path)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
