from __future__ import annotations

import json
from pathlib import Path

import pytest
import ordo_scribe.delivery as delivery

from ordo_scribe.delivery import (
    DeliveryStatus,
    compute_generation_contract_hash,
    load_daily_intent,
    register_sealed_article,
    start_daily_intent,
    update_daily_intent,
    write_scribe_receipt,
)


def test_daily_intent_exists_before_any_article(tmp_path: Path) -> None:
    path = start_daily_intent(tmp_path, "2026-08-22", candidate_titles=[])

    payload = json.loads(path.read_text(encoding="utf-8"))
    assert payload["schema_version"] == 1
    assert payload["date"] == "2026-08-22"
    assert payload["deadline"] == "06:30"
    assert payload["min_verified_articles"] == 1
    assert payload["target_platforms"] == ["wechat"]
    assert payload["status"] == DeliveryStatus.PLANNED
    assert payload["article_ids"] == []


def test_start_daily_intent_can_replace_stale_candidate_titles(tmp_path: Path) -> None:
    start_daily_intent(tmp_path, "2026-08-27", candidate_titles=["昨日选题"])

    start_daily_intent(
        tmp_path,
        "2026-08-27",
        candidate_titles=[],
        replace_candidate_titles=True,
    )

    assert load_daily_intent(tmp_path, "2026-08-27")["candidate_titles"] == []


@pytest.mark.parametrize("minimum", [0, -1, True, "2"])
def test_daily_intent_rejects_invalid_minimum_without_writes(tmp_path, minimum):
    with pytest.raises(ValueError, match="min_verified_articles"):
        start_daily_intent(
            tmp_path, "2026-10-25", candidate_titles=[],
            min_verified_articles=minimum,
        )
    assert not (tmp_path / ".ordo").exists()


def test_daily_intent_preserves_requested_minimum_during_partial_creation(tmp_path):
    day = "2026-10-25"
    start_daily_intent(tmp_path, day, candidate_titles=[], min_verified_articles=2)
    update_daily_intent(tmp_path, day, DeliveryStatus.PACKAGE_SEALED, article_ids=["first"])
    start_daily_intent(tmp_path, day, candidate_titles=[])

    intent = load_daily_intent(tmp_path, day)
    assert intent["min_verified_articles"] == 2
    assert intent["article_ids"] == ["first"]
    assert intent["status"] == DeliveryStatus.PACKAGE_SEALED


def test_increasing_daily_minimum_reopens_completion_and_preserves_evidence(tmp_path):
    day = "2026-10-25"
    path = start_daily_intent(tmp_path, day, candidate_titles=[])
    payload = json.loads(path.read_text(encoding="utf-8"))
    payload.update(
        status=DeliveryStatus.WECHAT_DRAFT_VERIFIED,
        article_ids=["first"], verified_article_ids=["first"],
        last_receipt="receipt.json",
    )
    path.write_text(json.dumps(payload), encoding="utf-8")

    start_daily_intent(tmp_path, day, candidate_titles=[], min_verified_articles=2)

    intent = load_daily_intent(tmp_path, day)
    assert intent["status"] == DeliveryStatus.PACKAGE_SEALED
    assert intent["min_verified_articles"] == 2
    assert intent["verified_article_ids"] == ["first"]
    assert intent["last_receipt"] == "receipt.json"


def test_daily_intent_lock_failure_is_fail_closed(tmp_path: Path, monkeypatch) -> None:
    def fail_open(*args, **kwargs):
        raise OSError("permission denied")

    monkeypatch.setattr(delivery.os, "open", fail_open)
    with pytest.raises(RuntimeError, match="DailyIntent 锁不可用"):
        start_daily_intent(tmp_path, "2026-08-22", candidate_titles=[])


def test_generation_contract_changes_when_any_input_changes() -> None:
    first = compute_generation_contract_hash({"prompt": b"v1", "renderer": b"r1"})
    prompt_changed = compute_generation_contract_hash({"prompt": b"v2", "renderer": b"r1"})
    renderer_changed = compute_generation_contract_hash({"prompt": b"v1", "renderer": b"r2"})

    assert first != prompt_changed
    assert first != renderer_changed


def test_scribe_receipt_advances_intent_only_for_validated_package(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    package = tmp_path / "润色" / "20260822-test.md"
    package.parent.mkdir()
    package.write_text("sealed", encoding="utf-8")
    start_daily_intent(tmp_path, "2026-08-22", candidate_titles=["测试"])

    validated = type(
        "Validated",
        (),
        {
            "article_id": "20260822-test",
            "title": "测试",
            "package_hash": "abc",
            "article_path": package,
            "wechat_html": package.parent / "assets/a/article.wechat.html",
            "preview": package.parent / "assets/a/preview.html",
            "cover": package.parent / "assets/a/cover.png",
        },
    )()
    monkeypatch.setattr("ordo_scribe.delivery.validate_package", lambda _path: validated)

    receipt_path = write_scribe_receipt(
        tmp_path,
        "2026-08-22",
        package,
        generation_contract_hash="contract",
    )

    receipt = json.loads(receipt_path.read_text(encoding="utf-8"))
    intent = load_daily_intent(tmp_path, "2026-08-22")
    assert receipt["schema_version"] == 1
    assert receipt["status"] == DeliveryStatus.PACKAGE_SEALED
    assert receipt["package_hash"] == "abc"
    assert intent["status"] == DeliveryStatus.PACKAGE_SEALED
    assert intent["article_ids"] == ["20260822-test"]


def test_register_sealed_article_backfills_intent_derived_from_article_id(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """封面/多模态兜底翻 ready 后必须登记进它所属当天的 DailyIntent。

    2026-08-23 微信草稿闭环后，ordo-publish 在写 PublishReceipt 时硬校验
    「文章必须属于当日 DailyIntent」（见 ordo_engine/delivery.py）。非 _main_locked
    的 finalize 路径（resolve_pending_covers / multimodal_cover_fallback /
    backfill_pending_covers）只 prepare_and_mark_ready，不登记会导致微信草稿永远报
    「文章不属于当日 DailyIntent」或「DailyIntent 尚无任何发布包」。
    本回归守护 register_sealed_article：日期由 article_id 前 8 位（YYYYMMDD）推导，
    且 ensure 当天 intent 存在，再写 ScribeReceipt 并回填 article_ids。
    """
    package = tmp_path / "润色" / "20260822-test.md"
    package.parent.mkdir()
    package.write_text("sealed", encoding="utf-8")
    validated = type(
        "Validated",
        (),
        {
            "article_id": "20260822-test",
            "title": "测试",
            "package_hash": "abc",
            "article_path": package,
            "wechat_html": package.parent / "assets/a/article.wechat.html",
            "preview": package.parent / "assets/a/preview.html",
            "cover": package.parent / "assets/a/cover.png",
        },
    )()
    monkeypatch.setattr("ordo_scribe.delivery.validate_package", lambda _path: validated)

    receipt_path = register_sealed_article(
        tmp_path, package, generation_contract_hash="contract"
    )

    intent = load_daily_intent(tmp_path, "2026-08-22")
    assert intent["status"] == DeliveryStatus.PACKAGE_SEALED
    assert intent["article_ids"] == ["20260822-test"]
    assert intent["candidate_titles"] == []
    receipt = json.loads(receipt_path.read_text(encoding="utf-8"))
    assert receipt["date"] == "2026-08-22"
    assert receipt["status"] == "PACKAGE_SEALED"
    assert receipt["generation_contract_hash"] == "contract"


def test_cover_registration_failure_alerts_without_changing_article(tmp_path, monkeypatch, capsys):
    article = tmp_path / "20260822-test.md"
    article.write_text("sealed", encoding="utf-8")

    def fail(*args, **kwargs):
        raise OSError("receipt storage unavailable")

    monkeypatch.setattr(delivery, "register_sealed_article", fail)
    assert delivery.register_sealed_article_or_alert(tmp_path, article) is None
    assert article.read_text(encoding="utf-8") == "sealed"
    assert "[ALERT] DailyIntent 登记失败: 20260822-test.md: receipt storage unavailable" in capsys.readouterr().err
    assert list(tmp_path.iterdir()) == [article]


def test_daily_intent_reopens_when_new_required_article_is_registered(tmp_path: Path) -> None:
    """新增必发文章后，旧的整日 verified 不能继续冒充完整终态。"""
    start_daily_intent(tmp_path, "2026-08-22", candidate_titles=[])
    update_daily_intent(tmp_path, "2026-08-22", DeliveryStatus.PACKAGE_SEALED, article_ids=["a1"])
    assert load_daily_intent(tmp_path, "2026-08-22")["status"] == DeliveryStatus.PACKAGE_SEALED

    update_daily_intent(tmp_path, "2026-08-22", DeliveryStatus.WECHAT_DRAFT_VERIFIED)
    path = tmp_path / ".ordo" / "daily_intents" / "2026-08-22.json"
    payload = json.loads(path.read_text(encoding="utf-8"))
    payload["verified_article_ids"] = ["a1"]
    path.write_text(json.dumps(payload), encoding="utf-8")
    assert load_daily_intent(tmp_path, "2026-08-22")["status"] == DeliveryStatus.WECHAT_DRAFT_VERIFIED

    # 新增 a2 后，整日合同重新打开，等待 a2 的真实 PublishReceipt。
    update_daily_intent(tmp_path, "2026-08-22", DeliveryStatus.PACKAGE_SEALED, article_ids=["a2"])
    intent = load_daily_intent(tmp_path, "2026-08-22")
    assert intent["status"] == DeliveryStatus.PACKAGE_SEALED
    assert intent["article_ids"] == ["a1", "a2"]
    assert intent["min_verified_articles"] == 2


def test_register_non_date_article_requires_and_accepts_explicit_day(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    package = tmp_path / "润色" / "nixiu-example_p1.md"
    package.parent.mkdir()
    package.write_text("sealed", encoding="utf-8")
    validated = type(
        "Validated",
        (),
        {
            "article_id": "nixiu-example_p1",
            "title": "逆修",
            "package_hash": "abc",
            "article_path": package,
            "wechat_html": package.parent / "assets/a/article.wechat.html",
            "preview": package.parent / "assets/a/preview.html",
            "cover": package.parent / "assets/a/cover.png",
        },
    )()
    monkeypatch.setattr("ordo_scribe.delivery.validate_package", lambda _path: validated)

    with pytest.raises(ValueError, match="显式传入 day"):
        register_sealed_article(tmp_path, package)
    register_sealed_article(tmp_path, package, day="2026-08-25")
    assert load_daily_intent(tmp_path, "2026-08-25")["article_ids"] == ["nixiu-example_p1"]


def test_daily_intent_failure_does_not_override_verified(tmp_path: Path) -> None:
    """已 verified 当天不允许被失败态 + 失败原因污染（2026-08-24 第一性原理审计）。"""
    start_daily_intent(tmp_path, "2026-08-22", candidate_titles=[])
    update_daily_intent(tmp_path, "2026-08-22", DeliveryStatus.WECHAT_DRAFT_VERIFIED, article_ids=["a1"])
    path = tmp_path / ".ordo" / "daily_intents" / "2026-08-22.json"
    payload = json.loads(path.read_text(encoding="utf-8"))
    payload["verified_article_ids"] = ["a1"]
    path.write_text(json.dumps(payload), encoding="utf-8")
    update_daily_intent(
        tmp_path, "2026-08-22", DeliveryStatus.CREATION_FAILED, failure_reason="boom"
    )
    intent = load_daily_intent(tmp_path, "2026-08-22")
    assert intent["status"] == DeliveryStatus.WECHAT_DRAFT_VERIFIED
    assert intent["failure_reason"] == ""


def test_daily_intent_concurrent_updates_no_lost_article_ids(tmp_path: Path) -> None:
    """并发 update（多线程）不丢 article_ids：靠 daily_intent 文件锁串行化。

    2026-08-24 第一性原理审计指出 daily_intent 是无锁读-改-写；多进程/多线程并发
    会丢更新。锁在 daily_intents/.{day}.lock 上，ordoscribe 与 ordo-publish 同路径互斥。
    """
    import threading

    start_daily_intent(tmp_path, "2026-08-22", candidate_titles=[])
    n = 24

    def worker(i: int) -> None:
        update_daily_intent(
            tmp_path, "2026-08-22", DeliveryStatus.PACKAGE_SEALED, article_ids=[f"a{i}"]
        )

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(n)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    intent = load_daily_intent(tmp_path, "2026-08-22")
    assert len(intent["article_ids"]) == n
    assert set(intent["article_ids"]) == {f"a{i}" for i in range(n)}
