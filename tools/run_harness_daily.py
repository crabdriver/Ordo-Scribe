"""Harness entrypoint for the two-article Wendao chain. Never publishes."""
from __future__ import annotations
import argparse
import json
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT))


def main(argv=None) -> int:
    from dotenv import load_dotenv
    load_dotenv(REPO_ROOT / '.env')
    from shared.clock import today_shanghai
    from ordo_scribe import writer
    from ordo_scribe.delivery import DeliveryStatus, start_daily_intent, update_daily_intent

    parser = argparse.ArgumentParser(description='先冻结原文道理，再用当天新闻例证生成两篇问道发布包，不执行发表。')
    parser.add_argument('--root', type=Path, default=writer.DEFAULT_ROOT)
    parser.add_argument('--day', default=today_shanghai())
    parser.add_argument('--plan', type=Path, help='默认 ROOT/.ordo/plans/YYYY-MM-DD.json')
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument('--set-topics', type=Path, help='验证并独占冻结当天道理；不搜索、不生成文章')
    mode.add_argument('--check', action='store_true', help='验证计划与客户端配置；零请求、零写盘、零通知')
    args = parser.parse_args(argv)
    if args.set_topics is not None and args.plan is not None:
        parser.error('--set-topics 不能与 --plan 同时使用')
    try:
        writer._day(args.day)
    except ValueError as exc:
        parser.error(str(exc))
    plan_path = args.plan or args.root / '.ordo/plans' / f'{args.day}.json'
    try:
        writer.check_rejected(args.root, args.day)
        if args.set_topics is not None:
            target = writer.set_topics(args.root, args.set_topics, args.day)
            print(json.dumps({'day': args.day, 'topics': str(target), 'api_requests': 0}, ensure_ascii=False))
            return 0
        if args.check:
            writer.validate_plan(plan_path, args.day, root=args.root)
            writer.check_environment(args.root)
            print(json.dumps({'day': args.day, 'plan': str(plan_path), 'expected': 2, 'check': 'passed', 'api_requests': 0}, ensure_ascii=False))
            return 0
        result = writer.run_daily(args.root, plan_path, args.day)
        print(json.dumps(result, ensure_ascii=False))
        return 0 if result['ready'] == 2 and not result['errors'] else 11
    except writer.WriterBusy as exc:
        print(writer.failure_text(exc), file=sys.stderr)
        return 30
    except writer.WriterRejected as exc:
        print(writer.failure_text(exc), file=sys.stderr)
        return 31
    except Exception as exc:
        reason = writer.failure_text(exc)
        if not args.check and args.set_topics is None:
            try:
                with writer._writer_lock(args.root):
                    writer.check_rejected(args.root, args.day)
                    start_daily_intent(args.root, args.day, candidate_titles=[], min_verified_articles=2)
                    update_daily_intent(args.root, args.day, DeliveryStatus.INPUT_BLOCKED, failure_reason=reason)
            except writer.WriterRejected as state_error:
                print(writer.failure_text(state_error), file=sys.stderr)
                return 31
            except writer.WriterBusy as state_error:
                print(writer.failure_text(state_error), file=sys.stderr)
                return 30
            except Exception as state_error:
                print('无法记录失败：' + writer.failure_text(state_error), file=sys.stderr)
        print(reason, file=sys.stderr)
        return 10


if __name__ == '__main__':
    raise SystemExit(main())
