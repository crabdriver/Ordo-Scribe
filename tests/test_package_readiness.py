from __future__ import annotations

import json
from pathlib import Path

import pytest
from PIL import Image, ImageCms, ImageDraw

from ordo_scribe.content_gate import CONTENT_REVIEW_VERSION, content_review_hash
from ordo_scribe.package.frontmatter import parse_frontmatter_document, render_frontmatter_document
from ordo_scribe.package.readiness import (
    PLATFORMS,
    PackageValidationError,
    compute_package_hash,
    mark_package_ready,
    prepare_and_mark_ready,
    validate_package,
)


def _package_markdown(body: str, *, article_id: str) -> str:
    assets = f"assets/{article_id}"
    return render_frontmatter_document(
        {
            "package_version": 1,
            "article_id": article_id,
            "title": "标题",
            "publish_ready": False,
            "auto_publish": True,
            "content_review_status": "passed",
            "content_review_version": CONTENT_REVIEW_VERSION,
            "content_review_hash": content_review_hash(body),
            "wechat_theme": "minimal-navy",
            "wechat_html": f"{assets}/article.wechat.html",
            "preview": f"{assets}/preview.html",
            "cover": f"{assets}/cover.png",
            "platform_covers": {platform: f"{assets}/cover.png" for platform in PLATFORMS},
        },
        body,
    )


@pytest.fixture
def valid_package(tmp_path: Path):
    article = tmp_path / "润色" / "article.md"
    article.parent.mkdir()
    article.write_text(
        _package_markdown(
            "# 标题\n\n**正文**",
            article_id="20260724-test",
        )
        + "\n",
        encoding="utf-8",
    )
    assets = article.parent / "assets" / "20260724-test"
    assets.mkdir(parents=True)
    (assets / "article.wechat.html").write_text(
        '<section style="color:#333"><h1 style="font-size:20px">标题</h1><strong>正文</strong></section>',
        encoding="utf-8",
    )
    (assets / "preview.html").write_text(
        "<!doctype html><title>标题</title>",
        encoding="utf-8",
    )
    profile = ImageCms.ImageCmsProfile(ImageCms.createProfile("sRGB")).tobytes()
    Image.new("RGB", (2538, 1080), "white").save(
        assets / "cover.png",
        format="PNG",
        icc_profile=profile,
    )
    return article


def test_ready_requires_all_assets(valid_package: Path) -> None:
    (valid_package.parent / "assets/20260724-test/preview.html").unlink()

    with pytest.raises(PackageValidationError, match="preview"):
        mark_package_ready(valid_package)


def test_digest_changes_when_any_asset_changes(valid_package: Path) -> None:
    first = compute_package_hash(valid_package)
    cover = valid_package.parent / "assets/20260724-test/cover.png"
    cover.write_bytes(cover.read_bytes() + b"x")

    assert compute_package_hash(valid_package) != first


def test_mark_ready_writes_digest_last(valid_package: Path) -> None:
    package = mark_package_ready(valid_package)
    metadata, _ = parse_frontmatter_document(valid_package.read_text(encoding="utf-8"))

    assert metadata["publish_ready"] is True
    assert metadata["package_version"] == 1
    assert validate_package(valid_package).package_hash == metadata["package_hash"]
    assert package.package_hash == metadata["package_hash"]


def test_cover_contract_rejects_wrong_dimensions(valid_package: Path) -> None:
    cover = valid_package.parent / "assets/20260724-test/cover.png"
    Image.new("RGB", (1200, 628), "white").save(cover, format="PNG")

    with pytest.raises(PackageValidationError, match="2538x1080"):
        mark_package_ready(valid_package)


@pytest.fixture
def publisher_contract(monkeypatch):
    # Exercise the real downstream gate without importing a publisher or using platforms.
    publish = Path(__file__).resolve().parents[2] / "ordo-publish"
    if not (publish / "ordo_engine/assignment").exists():
        pytest.skip("跨仓回归需要在同级目录检出 ordo-publish")
    monkeypatch.syspath_prepend(str(publish))
    from ordo_engine.assignment import cover_contract

    return cover_contract


@pytest.mark.parametrize("defect", ["low_detail", "invalid_icc", "non_srgb"])
def test_scribe_rejects_cover_that_publisher_rejects(valid_package, publisher_contract, defect):
    cover = valid_package.parent / "assets/20260724-test/cover.png"
    image = Image.new("RGB", (2538, 1080), (50, 50, 100))
    profile = ImageCms.ImageCmsProfile(ImageCms.createProfile("sRGB")).tobytes()
    if defect == "invalid_icc":
        profile = b"not an ICC profile"
    elif defect == "non_srgb":
        profile = ImageCms.ImageCmsProfile(ImageCms.createProfile("LAB")).tobytes()
    image.save(cover, format="PNG", icc_profile=profile)
    before = valid_package.read_bytes()

    with pytest.raises(publisher_contract.CoverContractError):
        publisher_contract.validate_cover(cover)
    with pytest.raises(PackageValidationError):
        mark_package_ready(valid_package)

    assert valid_package.read_bytes() == before
    assert parse_frontmatter_document(valid_package.read_text())[0]["publish_ready"] is False


def test_sealed_package_passes_real_publisher_gate(valid_package, publisher_contract):
    cover = valid_package.parent / "assets/20260724-test/cover.png"
    image = Image.new("RGB", (2538, 1080), (25, 35, 45))
    draw = ImageDraw.Draw(image)
    for x in range(150, 2400, 120):
        draw.line((x, 80, x + 60, 1000), fill=(150, 190, 220), width=6)
    image.save(cover, format="PNG", icc_profile=
               ImageCms.ImageCmsProfile(ImageCms.createProfile("sRGB")).tobytes())

    sealed = prepare_and_mark_ready(valid_package)
    accepted = publisher_contract.validate_ready_publication_package(valid_package)

    assert accepted.package_hash == sealed.package_hash
    assert accepted.article_id == sealed.article_id
    assert accepted.wechat_html == sealed.wechat_html


def test_asset_path_escape_is_rejected(valid_package: Path) -> None:
    text = valid_package.read_text(encoding="utf-8").replace(
        "preview: assets/20260724-test/preview.html",
        "preview: ../preview.html",
    )
    valid_package.write_text(text, encoding="utf-8")

    with pytest.raises(PackageValidationError, match="preview"):
        mark_package_ready(valid_package)


def test_finalizer_renders_html_and_preview_before_marking_ready(tmp_path: Path) -> None:
    article = tmp_path / "润色" / "article.md"
    article.parent.mkdir()
    article.write_text(
        _package_markdown(
            "# 标题\n\n**正文**",
            article_id="20260724-finalize",
        )
        + "\n",
        encoding="utf-8",
    )
    assets = article.parent / "assets" / "20260724-finalize"
    assets.mkdir(parents=True)
    profile = ImageCms.ImageCmsProfile(ImageCms.createProfile("sRGB")).tobytes()
    Image.new("RGB", (2538, 1080), "white").save(
        assets / "cover.png",
        format="PNG",
        icc_profile=profile,
    )

    package = prepare_and_mark_ready(article)

    assert package.wechat_html.is_file()
    assert package.preview.is_file()
    assert package.package_hash


def test_ready_requires_final_content_approval(valid_package: Path) -> None:
    text = valid_package.read_text(encoding="utf-8")
    text = text.replace("content_review_status: passed", "content_review_status: pending")
    valid_package.write_text(text, encoding="utf-8")

    with pytest.raises(PackageValidationError, match="内容终审"):
        mark_package_ready(valid_package)


def test_ready_accepts_reviewed_body_without_bold_emphasis(valid_package: Path) -> None:
    text = valid_package.read_text(encoding="utf-8").replace("**正文**", "正文")
    from ordo_scribe.content_gate import content_review_hash

    _, body = parse_frontmatter_document(text)
    text = text.replace(
        next(line for line in text.splitlines() if line.startswith("content_review_hash:")),
        f"content_review_hash: {content_review_hash(body)}",
    )
    valid_package.write_text(text, encoding="utf-8")

    package = prepare_and_mark_ready(valid_package)

    assert validate_package(valid_package).package_hash == package.package_hash
    assert "<strong>" not in package.wechat_html.read_text(encoding="utf-8")


def test_ready_rejects_body_changed_after_content_approval(valid_package: Path) -> None:
    valid_package.write_text(
        valid_package.read_text(encoding="utf-8") + "\n终审后的偷偷修改。\n",
        encoding="utf-8",
    )

    with pytest.raises(PackageValidationError, match="内容终审摘要"):
        mark_package_ready(valid_package)


def test_shared_title_must_fit_strictest_known_platform(valid_package: Path) -> None:
    text = valid_package.read_text(encoding="utf-8").replace(
        'title: "标题"',
        f'title: "{"长" * 31}"',
    )
    valid_package.write_text(text, encoding="utf-8")

    with pytest.raises(PackageValidationError, match="30"):
        mark_package_ready(valid_package)


def test_reseal_rejects_unreviewed_edit_without_mutating_files(valid_package: Path) -> None:
    from tools.maintenance.reseal_article import reseal

    mark_package_ready(valid_package)
    valid_package.write_text(
        valid_package.read_text(encoding="utf-8").replace("正文", "正文（编辑后）"),
        encoding="utf-8",
    )
    before = {path: path.read_bytes() for path in valid_package.parent.rglob("*") if path.is_file()}

    with pytest.raises(PackageValidationError, match="内容终审摘要不匹配"):
        reseal(valid_package)

    after = {path: path.read_bytes() for path in valid_package.parent.rglob("*") if path.is_file()}
    assert after == before


def test_reseal_reviewed_edit_renders_and_recomputes_package_hash(valid_package: Path) -> None:
    from ordo_scribe.content_gate import content_review_hash
    from ordo_scribe.package.frontmatter import update_frontmatter_atomic
    from tools.maintenance.reseal_article import reseal

    old_hash = mark_package_ready(valid_package).package_hash
    valid_package.write_text(
        valid_package.read_text(encoding="utf-8").replace("正文", "正文（已重新终审）"),
        encoding="utf-8",
    )
    # 模拟上游完整终审已为当前正文写入凭据；reseal 只消费凭据。
    before_metadata, body = parse_frontmatter_document(valid_package.read_text(encoding="utf-8"))
    approved_hash = content_review_hash(body)
    update_frontmatter_atomic(valid_package, {"content_review_hash": approved_hash})
    reseal(valid_package)

    metadata, _ = parse_frontmatter_document(valid_package.read_text(encoding="utf-8"))
    assert metadata["publish_ready"] is True
    assert metadata["content_review_hash"] == approved_hash
    assert metadata["content_review_status"] == before_metadata["content_review_status"]
    assert metadata["content_review_version"] == before_metadata["content_review_version"]
    package = validate_package(valid_package)
    assert package.package_hash != old_hash
    assert "正文（已重新终审）" in package.wechat_html.read_text(encoding="utf-8")


def test_reseal_refreshes_existing_scribe_receipt(valid_package: Path) -> None:
    from ordo_scribe.content_gate import content_review_hash
    from ordo_scribe.delivery import register_sealed_article
    from ordo_scribe.package.frontmatter import update_frontmatter_atomic
    from tools.maintenance.reseal_article import reseal

    text = valid_package.read_text(encoding="utf-8").replace(
        "article_id: 20260724-test", "article_id: 20260724-receipt"
    ).replace("assets/20260724-test", "assets/20260724-receipt")
    valid_package.write_text(text, encoding="utf-8")
    old_assets = valid_package.parent / "assets/20260724-test"
    new_assets = valid_package.parent / "assets/20260724-receipt"
    old_assets.rename(new_assets)
    package = mark_package_ready(valid_package)
    document_root = valid_package.parent.parent
    receipt_path = register_sealed_article(document_root, valid_package)
    old_hash = json.loads(receipt_path.read_text(encoding="utf-8"))["package_hash"]

    valid_package.write_text(
        valid_package.read_text(encoding="utf-8").replace("正文", "新正文"),
        encoding="utf-8",
    )
    _, body = parse_frontmatter_document(valid_package.read_text(encoding="utf-8"))
    update_frontmatter_atomic(valid_package, {"content_review_hash": content_review_hash(body)})
    reseal(valid_package)

    metadata, _ = parse_frontmatter_document(valid_package.read_text(encoding="utf-8"))
    receipt = json.loads(receipt_path.read_text(encoding="utf-8"))
    assert receipt["package_hash"] == metadata["package_hash"]
    assert receipt["package_hash"] != old_hash
    assert "新正文" in (new_assets / "article.wechat.html").read_text(encoding="utf-8")
