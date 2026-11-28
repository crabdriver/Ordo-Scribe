"""Daily WeChat delivery contract owned by the content producer."""

from __future__ import annotations

import fcntl
import hashlib
import json
import os
import sys
from contextlib import contextmanager
from datetime import datetime
from enum import StrEnum
from pathlib import Path
from typing import Any, Iterator, Mapping
from zoneinfo import ZoneInfo

from shared.state import save_state as _write_json_atomic
from ordo_scribe.package.readiness import validate_package


SCHEMA_VERSION = 1
DEFAULT_DEADLINE = "06:30"


class DeliveryStatus(StrEnum):
    PLANNED = "PLANNED"
    DRAFT_CREATED = "DRAFT_CREATED"
    PACKAGE_SEALED = "PACKAGE_SEALED"
    PUBLISH_STARTED = "PUBLISH_STARTED"
    WECHAT_DRAFT_VERIFIED = "WECHAT_DRAFT_VERIFIED"
    INPUT_BLOCKED = "INPUT_BLOCKED"
    CREATION_FAILED = "CREATION_FAILED"
    PACKAGE_INVALID = "PACKAGE_INVALID"
    PUBLISH_FAILED = "PUBLISH_FAILED"
    VERIFY_FAILED = "VERIFY_FAILED"
    SLA_BREACHED = "SLA_BREACHED"


# daily_intent.status 的主序成功态：只允许向前推进。这样昨晚热点/封面工具的
# register 不会把今早已 WECHAT_DRAFT_VERIFIED 的状态覆盖回 PACKAGE_SEALED；
# 失败态（INPUT_BLOCKED/CREATION_FAILED...）不在此序，见 _advance_status。
_SUCCESS_STATUS_ORDER = (
    DeliveryStatus.PLANNED,
    DeliveryStatus.PACKAGE_SEALED,
    DeliveryStatus.WECHAT_DRAFT_VERIFIED,
)


def _now_iso() -> str:
    return datetime.now(ZoneInfo("Asia/Shanghai")).isoformat(timespec="seconds")


@contextmanager
def _daily_intent_lock(document_root: str | Path, day: str) -> Iterator[None]:
    """daily_intent 跨进程/跨仓互斥锁（与 ordo-publish 写同一目录同一把锁）。

    锁文件放在 daily_intents 目录下（shared .ordo/daily_intents/.{day}.lock），
    ordo-scribe 与 ordo-publish 用同一 document_root 派生同一路径，从而跨仓互斥。
    阻塞等待；锁创建失败直接报错，禁止退化为无锁写。
    进程内不嵌套：caller 在自己的临界区调用本锁，不应再嵌套它。
    """
    lock_path = (
        Path(document_root) / ".ordo" / "daily_intents" / f".{day}.lock"
    )
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    try:
        fd = os.open(str(lock_path), os.O_CREAT | os.O_RDWR, 0o600)
    except OSError as exc:
        raise RuntimeError(f"DailyIntent 锁不可用: {lock_path}") from exc
    try:
        # 阻塞等待；单次写很快，长期占用应由调用方超时/告警处理。
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        try:
            fcntl.flock(fd, fcntl.LOCK_UN)
        except OSError:
            pass
        os.close(fd)


def _advance_status(payload: dict[str, Any], new_status: DeliveryStatus) -> None:
    """单调推进日终态：失败态只在尚未到达更深的成功态时才可写。

    - 主序成功态只前进（PLANNED < PACKAGE_SEALED < WECHAT_DRAFT_VERIFIED）；
    - 失败态（INPUT_BLOCKED/CREATION_FAILED/PACKAGE_INVALID/PUBLISH_FAILED/
      VERIFY_FAILED/SLA_BREACHED）不覆盖已经 verified 的成功终态，但可覆盖
      PLANNED/PACKAGE_SEALED（用于记录当天失败原因供人工关注）。
    """
    current = DeliveryStatus(str(payload.get("status") or DeliveryStatus.PLANNED))
    if new_status in _SUCCESS_STATUS_ORDER:
        if current in _SUCCESS_STATUS_ORDER and (
            _SUCCESS_STATUS_ORDER.index(new_status) < _SUCCESS_STATUS_ORDER.index(current)
        ):
            return  # 不回退
        payload["status"] = new_status.value
        payload["failure_reason"] = ""  # 成功即清失败原因
        return
    # 失败态：不覆盖已 verified 成功
    if current == DeliveryStatus.WECHAT_DRAFT_VERIFIED:
        return
    payload["status"] = new_status.value


def daily_intent_path(document_root: str | Path, day: str) -> Path:
    return Path(document_root) / ".ordo" / "daily_intents" / f"{day}.json"


def load_daily_intent(document_root: str | Path, day: str) -> dict[str, Any]:
    path = daily_intent_path(document_root, day)
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        raise ValueError(f"DailyIntent 不存在: {path}") from exc
    except json.JSONDecodeError as exc:
        raise ValueError(f"DailyIntent JSON 损坏: {path}") from exc
    if not isinstance(payload, dict) or payload.get("schema_version") != SCHEMA_VERSION:
        raise ValueError("DailyIntent schema_version 无效")
    if payload.get("date") != day:
        raise ValueError("DailyIntent 日期不匹配")
    return payload


def start_daily_intent(
    document_root: str | Path,
    day: str,
    *,
    candidate_titles: list[str],
    replace_candidate_titles: bool = False,
    min_verified_articles: int = 1,
) -> Path:
    if type(min_verified_articles) is not int or min_verified_articles < 1:
        raise ValueError("min_verified_articles 必须为正整数")
    path = daily_intent_path(document_root, day)
    with _daily_intent_lock(document_root, day):
        if path.is_file():
            payload = load_daily_intent(document_root, day)
            if replace_candidate_titles:
                payload["candidate_titles"] = list(dict.fromkeys(candidate_titles))
            else:
                payload["candidate_titles"] = list(
                    dict.fromkeys([*payload.get("candidate_titles", []), *candidate_titles])
                )
            payload["updated_at"] = _now_iso()
        else:
            now = _now_iso()
            payload = {
                "schema_version": SCHEMA_VERSION,
                "date": day,
                "deadline": DEFAULT_DEADLINE,
                "min_verified_articles": min_verified_articles,
                "target_platforms": ["wechat"],
                "status": DeliveryStatus.PLANNED,
                "candidate_titles": list(dict.fromkeys(candidate_titles)),
                "article_ids": [],
                "fallback_article_ids": [],
                "failure_reason": "",
                "created_at": now,
                "updated_at": now,
            }
        expected = set(payload.get("article_ids", []))
        verified = set(payload.get("verified_article_ids", []))
        payload["min_verified_articles"] = max(
            payload.get("min_verified_articles", 1), min_verified_articles, len(expected),
        )
        if payload.get("status") == DeliveryStatus.WECHAT_DRAFT_VERIFIED and (
            not expected.issubset(verified)
            or len(expected & verified) < payload["min_verified_articles"]
        ):
            payload["status"] = DeliveryStatus.PACKAGE_SEALED if expected else DeliveryStatus.PLANNED
            payload["failure_reason"] = ""
        _write_json_atomic(path, payload)
    return path


def update_daily_intent(
    document_root: str | Path,
    day: str,
    status: DeliveryStatus,
    *,
    failure_reason: str = "",
    article_ids: list[str] | None = None,
) -> Path:
    with _daily_intent_lock(document_root, day):
        payload = load_daily_intent(document_root, day)
        if article_ids:
            payload["article_ids"] = list(
                dict.fromkeys([*payload.get("article_ids", []), *article_ids])
            )
        expected = list(dict.fromkeys(payload.get("article_ids", [])))
        verified = set(payload.get("verified_article_ids", []))
        payload["min_verified_articles"] = max(
            1, payload.get("min_verified_articles", 1), len(expected),
        )

        # 一旦新增必发文章，旧的整日 verified 不再完整，必须重新打开合同。
        if (
            payload.get("status") == DeliveryStatus.WECHAT_DRAFT_VERIFIED
            and (
                not set(expected).issubset(verified)
                or len(set(expected) & verified) < payload["min_verified_articles"]
            )
        ):
            payload["status"] = DeliveryStatus.PACKAGE_SEALED
            payload["failure_reason"] = ""
        else:
            _advance_status(payload, status)
        # 失败原因只在「尚未 verified 终态」时记录；否则残留失败原因会误导。
        if failure_reason and payload.get("status") != DeliveryStatus.WECHAT_DRAFT_VERIFIED:
            payload["failure_reason"] = failure_reason
        payload["updated_at"] = _now_iso()
        path = daily_intent_path(document_root, day)
        _write_json_atomic(path, payload)
    return path


def compute_generation_contract_hash(parts: Mapping[str, bytes]) -> str:
    digest = hashlib.sha256()
    for name in sorted(parts):
        encoded = name.encode("utf-8")
        payload = parts[name]
        digest.update(len(encoded).to_bytes(4, "big"))
        digest.update(encoded)
        digest.update(len(payload).to_bytes(8, "big"))
        digest.update(payload)
    return digest.hexdigest()


def _portable_path(path: Path, root: Path) -> str:
    try:
        return str(path.resolve().relative_to(root.resolve()))
    except ValueError:
        return str(path.resolve())


def write_scribe_receipt(
    document_root: str | Path,
    day: str,
    article_path: str | Path,
    *,
    generation_contract_hash: str,
) -> Path:
    root = Path(document_root)
    package = validate_package(article_path)
    receipt = {
        "schema_version": SCHEMA_VERSION,
        "date": day,
        "article_id": package.article_id,
        "title": package.title,
        "status": DeliveryStatus.PACKAGE_SEALED,
        "quality_status": "passed",
        "generation_contract_hash": generation_contract_hash,
        "package_hash": package.package_hash,
        "article_path": _portable_path(package.article_path, root),
        "wechat_html": _portable_path(package.wechat_html, root),
        "preview": _portable_path(package.preview, root),
        "cover": _portable_path(package.cover, root),
        "created_at": _now_iso(),
    }
    path = root / ".ordo" / "receipts" / "scribe" / day / f"{package.article_id}.json"
    _write_json_atomic(path, receipt)
    update_daily_intent(
        root,
        day,
        DeliveryStatus.PACKAGE_SEALED,
        article_ids=[package.article_id],
    )
    return path


def register_sealed_article(
    document_root: str | Path,
    article_path: str | Path,
    *,
    day: str | None = None,
    generation_contract_hash: str = "",
) -> Path:
    """将有效封存包登记到所属业务日；非日期 article_id 必须显式传 day。"""
    root = Path(document_root)
    if day is None:
        package = validate_package(article_path)
        prefix = package.article_id[:8]
        if len(prefix) != 8 or not prefix.isdigit():
            raise ValueError(
                f"无法从 article_id 推导日期，请显式传入 day: {package.article_id}"
            )
        day = f"{prefix[:4]}-{prefix[4:6]}-{prefix[6:8]}"
    start_daily_intent(root, day, candidate_titles=[])
    return write_scribe_receipt(
        root,
        day,
        article_path,
        generation_contract_hash=generation_contract_hash,
    )


def register_sealed_article_or_alert(
    document_root: str | Path,
    article_path: Path,
    *,
    generation_contract_hash: str = "",
) -> Path | None:
    """封面修复入口共用：登记失败保留已密封包，输出明确告警。"""
    # ponytail: 三个补图入口共用登记/告警策略，业务日仍由 article_id 推导。
    try:
        return register_sealed_article(
            document_root, article_path, generation_contract_hash=generation_contract_hash,
        )
    except Exception as exc:  # noqa: BLE001
        print(
            f"  [ALERT] DailyIntent 登记失败: {article_path.name}: {exc}",
            file=sys.stderr,
            flush=True,
        )
        return None
