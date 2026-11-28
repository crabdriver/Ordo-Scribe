"""Publication Package V1 readiness and digest contract."""

from __future__ import annotations

import hashlib
import io
import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from PIL import Image, ImageCms, ImageFilter, ImageStat

from ordo_scribe.formatting.renderer import render_article_assets
from ordo_scribe.content_gate import (
    CONTENT_REVIEW_VERSION,
    content_review_hash,
)

from .frontmatter import parse_frontmatter_document, update_frontmatter_atomic


PACKAGE_VERSION = 1
COVER_SIZE = (2538, 1080)
COVER_MAX_BYTES = 5 * 1024 * 1024
MIN_COVER_EDGE_DETAIL = 4.0
MIN_COVER_EDGE_RMS = 3.0
MIN_COVER_TONAL_VARIATION = 12.0
PLATFORMS = ("wechat", "zhihu", "toutiao", "yidian", "bilibili", "jianshu")
_ARTICLE_ID = re.compile(
    r"[A-Za-z0-9\u3400-\u4dbf\u4e00-\u9fff]"
    r"[A-Za-z0-9_\-\u3400-\u4dbf\u4e00-\u9fff]*"
)
_HASH_EXCLUDED_KEYS = frozenset({"publish_ready", "package_hash"})


class PackageValidationError(ValueError):
    """Publication package violates a trust-boundary invariant."""


@dataclass(frozen=True)
class ValidatedPackage:
    article_path: Path
    article_id: str
    title: str
    package_hash: str
    wechat_html: Path
    preview: Path
    cover: Path
    auto_publish: bool


def _required(metadata: dict[str, Any], key: str, expected: type) -> Any:
    value = metadata.get(key)
    if not isinstance(value, expected):
        raise PackageValidationError(f"{key} 缺失或类型无效")
    return value


def _asset_path(
    article_path: Path,
    metadata: dict[str, Any],
    key: str,
    expected_relative: str,
) -> Path:
    raw = _required(metadata, key, str)
    if raw != expected_relative:
        raise PackageValidationError(f"{key} 路径必须为 {expected_relative}")
    root = article_path.parent.resolve()
    target = (article_path.parent / raw).resolve()
    try:
        target.relative_to(root)
    except ValueError as exc:
        raise PackageValidationError(f"{key} 路径越界") from exc
    if not target.is_file():
        raise PackageValidationError(f"{key} 文件不存在: {raw}")
    return target


def _validate_cover(path: Path) -> None:
    if path.stat().st_size > COVER_MAX_BYTES:
        raise PackageValidationError("cover 超过 5 MB")
    try:
        with Image.open(path) as image:
            image.verify()
        with Image.open(path) as image:
            if image.format != "PNG":
                raise PackageValidationError("cover 必须为 PNG")
            if image.size != COVER_SIZE:
                raise PackageValidationError("cover 尺寸必须为 2538x1080")
            icc = image.info.get("icc_profile")
            if not icc:
                raise PackageValidationError("cover 必须嵌入 sRGB ICC profile")
            profile = ImageCms.ImageCmsProfile(io.BytesIO(icc))
            if "srgb" not in ImageCms.getProfileDescription(profile).lower():
                raise PackageValidationError("cover 色彩空间必须是 sRGB")
            # Match the downstream publisher gate before sealing; no runtime cross-repo import.
            inset = image.convert("L").crop((50, 50, image.width - 50, image.height - 50))
            edge_stats = ImageStat.Stat(inset.filter(ImageFilter.FIND_EDGES))
            if (
                edge_stats.mean[0] < MIN_COVER_EDGE_DETAIL
                and edge_stats.rms[0] < MIN_COVER_EDGE_RMS
                and ImageStat.Stat(inset).stddev[0] < MIN_COVER_TONAL_VARIATION
            ):
                raise PackageValidationError("封面视觉细节不足，疑似占位图")
    except PackageValidationError:
        raise
    except (OSError, SyntaxError, ValueError, ImageCms.PyCMSError) as exc:
        raise PackageValidationError(f"cover 文件无效: {exc}") from exc


def _validate_content_review(metadata: dict[str, Any], body: str) -> None:
    if metadata.get("content_review_status") != "passed":
        raise PackageValidationError("内容终审未通过")
    if metadata.get("content_review_version") != CONTENT_REVIEW_VERSION:
        raise PackageValidationError("内容终审版本无效")
    approved_hash = _required(metadata, "content_review_hash", str)
    if not approved_hash or approved_hash != content_review_hash(body):
        raise PackageValidationError("内容终审摘要不匹配")


def validate_content_approval(article_path: str | Path) -> str:
    """Validate final-review proof before cover generation or asset finalization."""
    article = Path(article_path)
    try:
        metadata, body = parse_frontmatter_document(article.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, ValueError) as exc:
        raise PackageValidationError(f"文章 frontmatter 无效: {exc}") from exc
    if not body.strip():
        raise PackageValidationError("正文为空")
    _validate_content_review(metadata, body)
    return metadata["content_review_hash"]


def _snapshot(
    article_path: str | Path,
) -> tuple[dict[str, Any], str, Path, Path, Path]:
    article = Path(article_path)
    if not article.is_file():
        raise PackageValidationError(f"文章文件不存在: {article}")
    try:
        metadata, body = parse_frontmatter_document(article.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, ValueError) as exc:
        raise PackageValidationError(f"文章 frontmatter 无效: {exc}") from exc

    if metadata.get("package_version") != PACKAGE_VERSION:
        raise PackageValidationError("package_version 必须为 1")
    article_id = _required(metadata, "article_id", str)
    if not _ARTICLE_ID.fullmatch(article_id):
        raise PackageValidationError("article_id 格式无效")
    title = _required(metadata, "title", str).strip()
    if not title:
        raise PackageValidationError("title 不能为空")
    if len(title) > 30:
        raise PackageValidationError("共享 title 超过已知最严格平台上限 30 字")
    _required(metadata, "auto_publish", bool)
    asset_root = f"assets/{article_id}"
    wechat_html = _asset_path(
        article,
        metadata,
        "wechat_html",
        f"{asset_root}/article.wechat.html",
    )
    preview = _asset_path(article, metadata, "preview", f"{asset_root}/preview.html")
    cover = _asset_path(article, metadata, "cover", f"{asset_root}/cover.png")
    platform_covers = _required(metadata, "platform_covers", dict)
    if set(platform_covers) != set(PLATFORMS):
        raise PackageValidationError("platform_covers 平台集合无效")
    if any(value != metadata["cover"] for value in platform_covers.values()):
        raise PackageValidationError("platform_covers 必须全部复用 cover")
    if not body.strip():
        raise PackageValidationError("正文为空")
    _validate_content_review(metadata, body)
    if not wechat_html.read_bytes():
        raise PackageValidationError("wechat_html 为空")
    if not preview.read_bytes():
        raise PackageValidationError("preview 为空")
    _validate_cover(cover)
    return metadata, body, wechat_html, preview, cover


def _feed_digest(digest: Any, name: str, data: bytes) -> None:
    encoded_name = name.encode("utf-8")
    digest.update(len(encoded_name).to_bytes(4, "big"))
    digest.update(encoded_name)
    digest.update(len(data).to_bytes(8, "big"))
    digest.update(data)


def compute_package_hash(article_path: str | Path) -> str:
    metadata, body, wechat_html, _preview, cover = _snapshot(article_path)
    canonical_metadata = {
        key: value
        for key, value in metadata.items()
        if key not in _HASH_EXCLUDED_KEYS
    }
    digest = hashlib.sha256()
    _feed_digest(
        digest,
        "metadata",
        json.dumps(
            canonical_metadata,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8"),
    )
    _feed_digest(digest, "body", body.encode("utf-8"))
    _feed_digest(digest, "wechat_html", wechat_html.read_bytes())
    _feed_digest(digest, "cover", cover.read_bytes())
    return digest.hexdigest()


def validate_package(article_path: str | Path) -> ValidatedPackage:
    article = Path(article_path).resolve()
    metadata, _, wechat_html, preview, cover = _snapshot(article)
    if metadata.get("publish_ready") is not True:
        raise PackageValidationError("publish_ready 必须为 true")
    stored_hash = _required(metadata, "package_hash", str)
    current_hash = compute_package_hash(article)
    if not stored_hash or stored_hash != current_hash:
        raise PackageValidationError("package_hash 不匹配")
    return ValidatedPackage(
        article_path=article,
        article_id=metadata["article_id"],
        title=metadata["title"],
        package_hash=current_hash,
        wechat_html=wechat_html,
        preview=preview,
        cover=cover,
        auto_publish=metadata["auto_publish"],
    )


def mark_package_ready(article_path: str | Path) -> ValidatedPackage:
    article = Path(article_path)
    metadata, _ = parse_frontmatter_document(article.read_text(encoding="utf-8"))
    if metadata.get("publish_ready") is True:
        return validate_package(article)
    package_hash = compute_package_hash(article)
    update_frontmatter_atomic(
        article,
        {"package_hash": package_hash, "publish_ready": True},
    )
    return validate_package(article)


def prepare_package_assets(
    article_path: str | Path,
    theme_id: str | None = None,
) -> tuple[Path, Path]:
    """Render deterministic HTML assets while keeping package non-ready."""
    article = Path(article_path)
    metadata, _ = parse_frontmatter_document(article.read_text(encoding="utf-8"))
    article_id = _required(metadata, "article_id", str)
    if not _ARTICLE_ID.fullmatch(article_id):
        raise PackageValidationError("article_id 格式无效")
    if metadata.get("publish_ready") is True:
        raise PackageValidationError("ready 包禁止重新渲染")
    selected_theme = theme_id or _required(metadata, "wechat_theme", str)
    output_dir = article.parent / "assets" / article_id
    return render_article_assets(
        article.read_text(encoding="utf-8"),
        selected_theme,
        output_dir,
    )


def prepare_and_mark_ready(
    article_path: str | Path,
    theme_id: str | None = None,
) -> ValidatedPackage:
    """Render prepared assets, validate cover, then atomically mark ready."""
    validate_content_approval(article_path)
    prepare_package_assets(article_path, theme_id)
    return mark_package_ready(article_path)
