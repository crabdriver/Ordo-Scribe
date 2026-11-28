"""跨仓交付契约一致性守护（只读源码，不 import ordo-publish）。

DailyIntent / PublishReceipt 契约在 ordo-scribe 与 ordo-publish 各维护一份；一旦有
一边改 schema_version、daily_intent 路径、或业务日格式，另一边会安静地错位（
DailyIntent 判「schema/date 无效」「不属于当日」。本测试在源码层交叉断言关键契约
在两边一致，任何一边漂移即红（2026-08-24 第一性原理审计）。
"""
from __future__ import annotations

from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
PUBLISH_REPO = REPO.parent / "ordo-publish"


def _read(rel: str) -> str:
    return (REPO / rel).read_text(encoding="utf-8")


def _publish_read(rel: str) -> str:
    path = PUBLISH_REPO / rel
    if not path.is_file():
        pytest.skip(f"ordo-publish 不在同级目录: {path}")
    return path.read_text(encoding="utf-8")


def test_schema_version_is_one_in_both_repos():
    assert "SCHEMA_VERSION = 1" in _read("ordo_scribe/delivery.py")
    # ordo-publish 侧用字面量硬校验 ==1（intent.py / delivery.py），两边必须同为 1
    assert '"schema_version") != 1' in _publish_read("publication_guard/intent.py")
    assert 'intent.get("schema_version") != 1' in _publish_read("ordo_engine/delivery.py")


def test_daily_intent_path_convention_same_in_both_repos():
    assert '"daily_intents"' in _read("ordo_scribe/delivery.py")
    assert '"daily_intents"' in _publish_read("ordo_engine/delivery.py")
    # publication_guard 用 cfg.daily_intent_dir = watch.parent/.ordo/daily_intents（config.py）
    assert '"daily_intents"' in _publish_read("publication_guard/config.py")


def test_business_day_format_same_in_both_repos():
    # ordoscribe shared/clock 业务日；ordo-publish intent.today_str 同为 %Y-%m-%d
    assert '"%Y-%m-%d"' in _read("shared/clock.py")
    assert '"%Y-%m-%d"' in _publish_read("publication_guard/intent.py")


def test_register_sealed_article_derives_day_from_article_id():
    text = _read("ordo_scribe/delivery.py")
    assert "register_sealed_article" in text
    assert 'f"{prefix[:4]}-{prefix[4:6]}-{prefix[6:8]}"' in text
    assert "validate_package(article_path)" in text


def test_publish_receipt_requires_article_in_intent_ids():
    # 发布侧硬校验「文章属于当日 DailyIntent」，正因如此生产侧必须登记 article_ids
    text = _publish_read("ordo_engine/delivery.py")
    assert '文章不属于当日 DailyIntent' in text
    assert 'intent.get("article_ids", [])' in text
