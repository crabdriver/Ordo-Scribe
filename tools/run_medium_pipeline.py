"""End-to-end orchestrator and status reporter for the Medium translation & publish pipeline."""
from __future__ import annotations

import argparse
import fcntl
import json
import subprocess
import sys
import time
from contextlib import contextmanager
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))

from ordo_scribe.medium import DEFAULT_INBOX, inventory
from shared.clock import now_shanghai, today_shanghai
from shared.state import save_state, write_text_atomic

DEFAULT_PUBLISH_REPO = REPO.parent / 'ordo-publish'
PLATFORMS = ('zhihu', 'toutiao', 'jianshu', 'bilibili')


@contextmanager
def pipeline_lock(inbox: Path):
    path = inbox / '.automation/pipeline.lock'
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open('a') as handle:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise RuntimeError('Medium 流水线正在运行') from exc
        try:
            yield
        finally:
            fcntl.flock(handle, fcntl.LOCK_UN)


def _read_json(path: Path, default: dict) -> dict:
    if not path.exists():
        return dict(default)
    return json.loads(path.read_text(encoding='utf-8'))


def _article_title(article_path_str: str | None, fallback: str) -> str:
    if article_path_str:
        path = Path(article_path_str)
        if path.exists():
            for line in path.read_text(encoding='utf-8').splitlines():
                if line.startswith('title:'):
                    return line.split(':', 1)[1].strip().strip("'\"")
    return fallback


def _wait_for_stabilizing_pdfs(inbox: Path, *, stable_seconds: int = 120) -> float:
    """If launchd WatchPaths triggers right as a PDF lands, wait for the 120s stability window."""
    now = time.time()
    wait_for = 0.0
    for path in sorted(inbox.iterdir()):
        if path.suffix.lower() != '.pdf' or not path.is_file() or path.is_symlink():
            continue
        age = now - path.stat().st_mtime
        if 0 <= age < stable_seconds:
            wait_for = max(wait_for, (stable_seconds - age) + 1.0)
    if wait_for > 0:
        time.sleep(min(wait_for, stable_seconds + 2.0))
    return wait_for


def _run_subprocess(cmd: list[str], cwd: Path) -> tuple[int, dict | None, str]:
    proc = subprocess.run(cmd, cwd=cwd, text=True, capture_output=True)
    parsed = None
    for line in reversed((proc.stdout or '').splitlines()):
        line = line.strip()
        if line.startswith('{') and line.endswith('}'):
            try:
                parsed = json.loads(line)
                break
            except json.JSONDecodeError:
                pass
    return proc.returncode, parsed, (proc.stderr or proc.stdout or '').strip()[-1500:]


def build_status_snapshot(inbox: Path, *, platforms: tuple[str, ...] = PLATFORMS) -> dict:
    inbox = Path(inbox).resolve()
    auto_dir = inbox / '.automation'
    state = _read_json(auto_dir / 'state.json', {'schema_version': 1, 'files': {}})
    handoff = _read_json(auto_dir / 'handoff.json', {'packages': []})
    wechat = _read_json(auto_dir / 'wechat-medium/publish-state.json', {'articles': {}})
    plat_state = _read_json(auto_dir / 'medium-platforms.json', {'articles': {}, 'platform_blocks': {}})

    stable_rows = inventory(inbox, stable_seconds=120)
    all_rows = inventory(inbox, stable_seconds=0)
    stable_shas = {row['sha256'] for row in stable_rows}
    files = state.get('files', {})

    needs_translation = False
    if not (auto_dir / 'handoff.json').exists():
        needs_translation = True
    for row in stable_rows:
        rec = files.get(row['sha256'])
        if rec is None:
            needs_translation = True
            break
        if rec.get('status') in {'sealed', 'existing_draft', 'needs_review'}:
            continue
        if row['existing_translation'] and not rec.get('adopt_existing'):
            continue
        needs_translation = True
        break

    packages = handoff.get('packages', [])
    wechat_articles = wechat.get('articles', {})
    plat_articles = plat_state.get('articles', {})
    today = today_shanghai()

    blocked_today = sorted({
        plat for plat, info in plat_state.get('platform_blocks', {}).items()
        if isinstance(info, dict) and info.get('day') == today
    } | {
        key.rsplit('|', 1)[1]
        for key, entry in plat_articles.items()
        if '|' in key and isinstance(entry, dict) and entry.get('status') == 'failed'
        and entry.get('remote_status') in {'limit_reached', 'draft_only'}
        and entry.get('last_attempt_day') == today
    })

    translation_counts = {'sealed': 0, 'pending': 0, 'failed': 0, 'needs_review': 0, 'existing_draft': 0}
    wechat_counts = {'verified': 0, 'submitted_unverified': 0, 'pending': 0, 'other': 0}
    platform_counts = {p: {'verified': 0, 'submitted_unverified': 0, 'failed': 0, 'pending': 0} for p in platforms}

    article_rows = []
    needs_wechat = False
    for sha, rec in sorted(files.items(), key=lambda kv: (kv[1].get('day', ''), kv[1].get('source', ''))):
        status = rec.get('status', 'pending')
        translation_counts[status] = translation_counts.get(status, 0) + 1
        article_id = f'medium-{sha}'
        title = _article_title(rec.get('package'), rec.get('source', sha[:12]))

        wc_entry = wechat_articles.get(article_id, {})
        wc_status = wc_entry.get('status', 'pending' if status == 'sealed' else '-')
        if status == 'sealed':
            if wc_status in wechat_counts:
                wechat_counts[wc_status] += 1
            else:
                wechat_counts['other'] += 1
            if wc_status != 'verified':
                needs_wechat = True

        plat_summary = {}
        for plat in platforms:
            pe = plat_articles.get(f'{article_id}|{plat}', {})
            if status != 'sealed':
                plat_summary[plat] = '-'
                continue
            ps = pe.get('status', 'pending')
            remote = pe.get('remote_status', '')
            plat_counts = platform_counts[plat]
            plat_counts[ps if ps in plat_counts else 'failed'] += 1
            plat_summary[plat] = f'{ps}({remote})' if ps == 'failed' and remote else ps

        article_rows.append({
            'sha256': sha,
            'source': rec.get('source', ''),
            'title': title,
            'day': rec.get('day', ''),
            'translation': status,
            'wechat': wc_status,
            'platforms': plat_summary,
            'error': rec.get('error', ''),
        })

    # Include top-level PDFs not yet recorded in state.json
    for row in all_rows:
        if row['sha256'] not in files:
            translation_counts['pending'] += 1
            article_rows.append({
                'sha256': row['sha256'],
                'source': row['source'],
                'title': row['source'],
                'day': '',
                'translation': 'pending' if row['sha256'] in stable_shas else 'stabilizing',
                'wechat': '-',
                'platforms': {p: '-' for p in platforms},
                'error': '',
            })

    return {
        'generated_at': now_shanghai().isoformat(timespec='seconds'),
        'inbox': str(inbox),
        'total_top_level_pdfs': len(all_rows),
        'stable_pdfs': len(stable_rows),
        'sealed_packages': len(packages),
        'needs_translation': needs_translation,
        'needs_wechat': needs_wechat and handoff.get('target_account') is not None,
        'blocked_today': blocked_today,
        'counts': {
            'translation': translation_counts,
            'wechat': wechat_counts,
            'platforms': platform_counts,
        },
        'articles': article_rows,
    }


def render_status_markdown(summary: dict) -> str:
    lines = [
        f"# Medium 翻译与发布流水线状态 ({summary['generated_at']})",
        '',
        f"- 顶层 PDF：{summary['total_top_level_pdfs']} 份（稳定 {summary['stable_pdfs']} 份，已封存 {summary['sealed_packages']} 份）",
        f"- 翻译状态：{json.dumps(summary['counts']['translation'], ensure_ascii=False)}",
        f"- 微信草稿：{json.dumps(summary['counts']['wechat'], ensure_ascii=False)}",
    ]
    for plat, counts in summary['counts']['platforms'].items():
        lines.append(f"- {plat}：{json.dumps(counts, ensure_ascii=False)}")
    if summary.get('blocked_today'):
        lines.append(f"- 今日已触达上限/暂停的平台：{', '.join(summary['blocked_today'])}")

    steps = summary.get('steps') or {}
    if steps:
        lines.extend(['', '## 最近一次运行步骤'])
        for name, info in steps.items():
            lines.append(f"- `{name}`: `{info.get('action', 'unknown')}` (rc={info.get('returncode', 0)})")

    lines.extend([
        '',
        '## 文章明细',
        '',
        '| 日期 | 标题 / 文件 | 翻译 | 微信 | 知乎 | 头条 | 简书 | B站 |',
        '|---|---|---|---|---|---|---|---|',
    ])
    for row in summary['articles']:
        p = row['platforms']
        label = row['title'] if row['title'] != row['source'] else row['source']
        lines.append(
            f"| {row['day'] or '-'} | {label} | {row['translation']} | {row['wechat']} "
            f"| {p.get('zhihu', '-')} | {p.get('toutiao', '-')} | {p.get('jianshu', '-')} | {p.get('bilibili', '-')} |"
        )
    errors = [row for row in summary['articles'] if row.get('error')]
    if errors:
        lines.extend(['', '## 异常项'])
        for row in errors:
            lines.append(f"- `{row['source']}` ({row['translation']}): {row['error']}")
    lines.append('')
    return '\n'.join(lines)


def write_summary(inbox: Path, summary: dict) -> None:
    auto_dir = Path(inbox) / '.automation'
    save_state(auto_dir / 'last-run-summary.json', summary)
    write_text_atomic(auto_dir / 'STATUS.md', render_status_markdown(summary))


def run_pipeline(
    inbox: Path = DEFAULT_INBOX,
    *,
    publish_repo: Path = DEFAULT_PUBLISH_REPO,
    limit: int = 10,
    platforms: tuple[str, ...] = PLATFORMS,
    skip_platforms: bool = False,
    check: bool = False,
) -> dict:
    inbox = Path(inbox).resolve()
    publish_repo = Path(publish_repo).resolve()
    auto_dir = inbox / '.automation'
    handoff_path = auto_dir / 'handoff.json'
    account_dir = auto_dir / 'wechat-medium'
    publish_python = publish_repo / '.venv312/bin/python'
    if not publish_python.exists():
        publish_python = Path(sys.executable)

    def _run_once():
        if not check:
            _wait_for_stabilizing_pdfs(inbox)
        snapshot = build_status_snapshot(inbox, platforms=platforms)
        steps: dict[str, dict] = {}
        fatal_error = False

        # 1. Translation & seal
        if check:
            steps['translation'] = {'action': 'pending' if snapshot['needs_translation'] else 'idle', 'returncode': 0}
        elif snapshot['needs_translation']:
            rc, data, msg = _run_subprocess(
                [sys.executable, str(REPO / 'tools/run_medium_translation.py'), '--inbox', str(inbox), '--limit', str(limit)],
                cwd=REPO,
            )
            steps['translation'] = {'action': 'ran', 'returncode': rc, 'result': data, 'message': '' if data else msg}
            if rc not in (0, 11):
                fatal_error = True
        else:
            steps['translation'] = {'action': 'skipped_idle', 'returncode': 0}

        # Refresh snapshot after translation
        snapshot = build_status_snapshot(inbox, platforms=platforms)

        # 2. WeChat draft delivery
        wechat_script = publish_repo / 'scripts/run_medium_publish.py'
        if not wechat_script.exists() or not handoff_path.exists() or not (account_dir / 'route.json').exists():
            steps['wechat'] = {'action': 'skipped_unconfigured', 'returncode': 0}
        elif check:
            rc, data, msg = _run_subprocess(
                [str(publish_python), str(wechat_script), '--handoff', str(handoff_path), '--account-dir', str(account_dir), '--check'],
                cwd=publish_repo,
            )
            steps['wechat'] = {'action': 'checked', 'returncode': rc, 'result': data, 'message': '' if data else msg}
            if rc != 0:
                fatal_error = True
        elif snapshot['needs_wechat']:
            rc_chk, data_chk, msg_chk = _run_subprocess(
                [str(publish_python), str(wechat_script), '--handoff', str(handoff_path), '--account-dir', str(account_dir), '--check'],
                cwd=publish_repo,
            )
            if rc_chk != 0:
                steps['wechat'] = {'action': 'check_failed', 'returncode': rc_chk, 'result': data_chk, 'message': msg_chk}
                fatal_error = True
            else:
                rc, data, msg = _run_subprocess(
                    [str(publish_python), str(wechat_script), '--handoff', str(handoff_path), '--account-dir', str(account_dir)],
                    cwd=publish_repo,
                )
                steps['wechat'] = {'action': 'ran', 'returncode': rc, 'result': data, 'message': '' if data else msg}
                if rc not in (0, 14):
                    fatal_error = True
        else:
            steps['wechat'] = {'action': 'skipped_idle', 'returncode': 0}

        # 3. 4-Platform browser delivery
        plat_script = publish_repo / 'scripts/run_medium_platform_publish.py'
        plat_arg = ','.join(platforms)
        if skip_platforms or not plat_script.exists() or not handoff_path.exists() or not (account_dir / 'route.json').exists():
            steps['platforms'] = {'action': 'skipped', 'returncode': 0}
        else:
            rc_chk, data_chk, msg_chk = _run_subprocess(
                [str(publish_python), str(plat_script), '--handoff', str(handoff_path),
                 '--account-dir', str(account_dir), '--platforms', plat_arg, '--check'],
                cwd=publish_repo,
            )
            if rc_chk != 0:
                steps['platforms'] = {'action': 'check_failed', 'returncode': rc_chk, 'result': data_chk, 'message': msg_chk}
                fatal_error = True
            elif check:
                steps['platforms'] = {'action': 'checked', 'returncode': 0, 'result': data_chk}
            elif (data_chk or {}).get('pending', 0) > 0:
                rc, data, msg = _run_subprocess(
                    [str(publish_python), str(plat_script), '--handoff', str(handoff_path),
                     '--account-dir', str(account_dir), '--platforms', plat_arg],
                    cwd=publish_repo,
                )
                steps['platforms'] = {'action': 'ran', 'returncode': rc, 'result': data, 'message': '' if data else msg}
                if rc not in (0, 14):
                    fatal_error = True
            else:
                steps['platforms'] = {'action': 'skipped_idle', 'returncode': 0, 'result': data_chk}

        final_summary = build_status_snapshot(inbox, platforms=platforms)
        final_summary['steps'] = steps
        final_summary['fatal_error'] = fatal_error
        write_summary(inbox, final_summary)
        return final_summary

    if check:
        return _run_once()
    with pipeline_lock(inbox):
        return _run_once()


def main(argv=None):
    from dotenv import load_dotenv
    load_dotenv(REPO / '.env')
    parser = argparse.ArgumentParser(description='Medium 翻译与多平台自动编排入口（支持零 Token 快检与状态汇总）')
    parser.add_argument('--inbox', type=Path, default=DEFAULT_INBOX)
    parser.add_argument('--publish-repo', type=Path, default=DEFAULT_PUBLISH_REPO)
    parser.add_argument('--limit', type=int, default=10)
    parser.add_argument('--platforms', default=','.join(PLATFORMS))
    parser.add_argument('--skip-platforms', action='store_true')
    parser.add_argument('--check', action='store_true', help='只读检查并生成 STATUS.md 与摘要，不调用大模型或发起投递')
    args = parser.parse_args(argv)
    if args.limit < 1:
        parser.error('--limit 必须为正整数')
    platforms = tuple(p.strip().lower() for p in args.platforms.split(',') if p.strip())
    if not platforms:
        parser.error('--platforms 不能为空')
    try:
        summary = run_pipeline(
            args.inbox,
            publish_repo=args.publish_repo,
            limit=args.limit,
            platforms=platforms,
            skip_platforms=args.skip_platforms,
            check=args.check,
        )
        print(json.dumps({k: v for k, v in summary.items() if k != 'articles'}, ensure_ascii=False))
        return 10 if summary.get('fatal_error') else 0
    except RuntimeError as exc:
        if '正在运行' in str(exc):
            print(json.dumps({'status': 'busy', 'message': str(exc)}, ensure_ascii=False))
            return 0
        print(f'{type(exc).__name__}: {exc}', file=sys.stderr)
        return 10
    except Exception as exc:
        print(f'{type(exc).__name__}: {exc}', file=sys.stderr)
        return 10


if __name__ == '__main__':
    raise SystemExit(main())
