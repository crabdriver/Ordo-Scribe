"""业务时区（Asia/Shanghai）统一时钟。

第一性原理审计：daily_intent 的 date / 维护工具的「今天」曾被 ``time.strftime``（系统
本地时区）生成，而 ordo-publish 的 ``intent.today_str``、``delivery._now_iso``、
``preflight._today`` 都用 Asia/Shanghai。机器时区内建为 +08:00 时恰好一致，一旦时区
漂移（或调度到 UTC 机器）就出现「daily_intent.date != 发布侧 today」的跨仓错位。

本模块把所有「业务日 / 业务时刻」收敛到 Asia/Shanghai 这一单点。凡是要写/读
DailyIntent 的 date、或处理「今天」的维护工具，一律用这里，禁止再用 ``time.strftime``。
"""
from __future__ import annotations

from datetime import datetime
from zoneinfo import ZoneInfo

BUSINESS_TZ = ZoneInfo("Asia/Shanghai")


def now_shanghai() -> datetime:
    """当前业务时区（Asia/Shanghai）的 aware datetime。"""
    return datetime.now(BUSINESS_TZ)


def today_shanghai() -> str:
    """今日业务日期，YYYY-MM-DD，与 ordo-publish intent.today_str 一致。"""
    return now_shanghai().strftime("%Y-%m-%d")


def today_compact() -> str:
    """今日业务日期紧凑形，YYYYMMDD（维护工具 --date / article_id 前缀用）。"""
    return now_shanghai().strftime("%Y%m%d")
