"""DeepSeek Harness entrypoint for incremental PDF translation."""
from __future__ import annotations
import argparse
import json
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))


def main(argv=None):
    from dotenv import load_dotenv
    load_dotenv(REPO / '.env')
    from ordo_scribe.medium import DEFAULT_INBOX, run
    parser = argparse.ArgumentParser(description='扫描新增 PDF，忠实翻译、终审、封面、排版并封存；不调用发布 API')
    parser.add_argument('--inbox', type=Path, default=DEFAULT_INBOX)
    parser.add_argument('--scan', action='store_true', help='只读扫描，零模型请求、零写盘')
    parser.add_argument('--limit', type=int, default=10, help='每轮最多处理几份 PDF，默认10')
    parser.add_argument('--adopt-existing', action='store_true', help='仅在用户明确授权且已有 PDF/图表核对凭据时接管既有译稿')
    args = parser.parse_args(argv)
    if args.limit < 1:
        parser.error('--limit 必须为正整数')
    try:
        result = run(args.inbox, scan_only=args.scan, limit=args.limit, adopt_existing=args.adopt_existing)
        print(json.dumps(result, ensure_ascii=False))
        return 11 if result.get('errors') else 0
    except Exception as exc:
        from ordo_scribe.writer import failure_text
        print(failure_text(exc), file=sys.stderr)
        return 10


if __name__ == '__main__':
    raise SystemExit(main())
