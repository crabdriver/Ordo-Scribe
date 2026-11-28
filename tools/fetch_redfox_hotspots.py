"""Fetch Redfox hot-list candidates for Harness; never writes or publishes articles."""
from __future__ import annotations

import argparse
from datetime import date, timedelta
import json
import os
from pathlib import Path
import sys
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT))

from shared.clock import now_shanghai, today_shanghai


def load_api_key() -> str:
    key = os.environ.get('REDFOX_API_KEY', '').strip()
    if not key:
        config = Path.home() / '.qoder/apis/redfox.json'
        if config.is_file():
            stored = json.loads(config.read_text(encoding='utf-8'))
            if not isinstance(stored, dict):
                raise ValueError('红狐凭据配置必须为 JSON 对象')
            key = stored.get('api_key', '')
    if not isinstance(key, str) or not key.strip():
        raise ValueError('缺少 REDFOX_API_KEY 或现有红狐凭据配置')
    return key.strip()


def fetch_candidates(day: str, keywords: list[str]) -> dict:
    target = date.fromisoformat(day)
    if target.isoformat() != day:
        raise ValueError('日期必须为 YYYY-MM-DD')
    start, end = (target - timedelta(days=6)).isoformat(), (target + timedelta(days=1)).isoformat()
    key = load_api_key()
    source = 'ordo-scribe-普通人小热点'
    batches = []
    # ponytail: Harness does semantic filtering; no brittle celebrity-name denylist.
    queries = [{'keywords': keywords}] if keywords else [{'platform': p} for p in (5, 7, 10)]
    for query in queries:
        params = {**query, 'startDate': start, 'endDate': end, 'source': source}
        headers = {'X-API-Key': key, 'Content-Type': 'application/json', 'User-Agent': 'ordo-scribe/3'}
        if keywords:
            path = '/story/api/hotSpot/getListByPlatformWithKeyword'
            request = Request('https://redfox.hk' + path, data=json.dumps(params).encode(), headers=headers)
        else:
            path = '/story/api/hotSpot/getListByPlatform'
            request = Request('https://redfox.hk' + path + '?' + urlencode(params), headers=headers)
        try:
            with urlopen(request, timeout=60) as response:
                reply = json.load(response)
        except HTTPError as exc:
            raise RuntimeError(f'红狐 HTTP {exc.code}') from None
        except (URLError, TimeoutError):
            raise RuntimeError('红狐网络请求失败；未改用其他候选来源') from None
        if not isinstance(reply, dict) or reply.get('code') != 2000:
            raise RuntimeError('红狐业务响应未明确成功；未改用其他候选来源')
        if not isinstance(reply.get('data'), (list, dict)):
            raise ValueError('红狐热点数据格式无效')
        batches.append({'endpoint': path, 'query': params, 'data': reply['data']})
    return {
        'provider': 'redfox', 'day': day, 'fetched_at': now_shanghai().isoformat(),
        'start_date': start, 'end_date_exclusive': end,
        'note': '仅为热点候选；普通人物筛选、热度与日期核对、原报道查证由 Harness 完成。',
        'batches': batches,
    }


def main(argv=None) -> int:
    from dotenv import load_dotenv
    load_dotenv(REPO_ROOT / '.env')
    parser = argparse.ArgumentParser(description='红狐近七日热榜；无关键词时取微博、百度、头条，有关键词时查全网热搜。只输出候选 JSON。')
    parser.add_argument('--day', default=today_shanghai())
    parser.add_argument('--keyword', action='append', default=[], help='可重复；用人物、场景、行为短词，不用整句主旨')
    args = parser.parse_args(argv)
    try:
        keywords = [value.strip() for value in args.keyword]
        if any(not value for value in keywords):
            raise ValueError('关键词不能为空')
        result = fetch_candidates(args.day, keywords)
    except (ValueError, OSError, RuntimeError):
        # Do not print exception bodies: configuration or remote replies may contain credentials.
        print('红狐热点获取失败；检查日期、凭据或服务响应。未产出可用候选，未切换搜索来源。', file=sys.stderr)
        return 10
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
