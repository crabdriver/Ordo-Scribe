"""用新的意译提示重写已封存译稿，仅供对比预览；不修改封存包、不重新封存、不投递。"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))

INBOX = REPO / 'medium-pdfs'
STATE = INBOX / '.automation/state.json'
OUT = INBOX / '.automation/repolish-preview'
PROMPT = REPO / 'prompts/medium/repolish.md'
TRANSLATE_PROMPT = REPO / 'prompts/medium/translate.md'


def split_frontmatter(text: str) -> tuple[dict, str]:
    if not text.startswith('---'):
        return {}, text
    _, front, body = text.split('---', 2)
    meta = {}
    for line in front.splitlines():
        if ':' in line:
            key, value = line.split(':', 1)
            meta[key.strip()] = value.strip().strip('"')
    return meta, body.lstrip('\n')


def structure(body: str) -> dict:
    lines = body.splitlines()
    return {
        'headings': sum(1 for line in lines if line.startswith('#')),
        'quotes': sum(1 for line in lines if line.startswith('>')),
        'bullets': sum(1 for line in lines if line.startswith(('- ', '* '))),
    }


def ask(client, payload: dict, system_prompt: str, parse) -> dict:
    raw = client.complete_text(system_prompt=system_prompt, user_prompt=json.dumps(payload, ensure_ascii=False))
    return parse(raw)


def guarded(client, payload_factory, system_prompt, parse, expected: dict | None) -> dict:
    fix = []
    for _ in range(3):
        data = ask(client, payload_factory(fix), system_prompt, parse)
        if not isinstance(data, dict) or 'body' not in data or 'title' not in data:
            raise ValueError('结果必须含 title/body')
        title, body = data['title'].strip(), data['body'].strip()
        if not title or not body or len(title) > 30 or '\n' in title:
            raise ValueError('标题或正文无效')
        if expected is None:
            return {'title': title, 'body': body}
        got = structure(body)
        if got == expected:
            return {'title': title, 'body': body}
        fix = [f'{key} 应为 {expected[key]}，实际 {got[key]}' for key in expected if got[key] != expected[key]]
    raise ValueError('三次后结构仍不符：' + json.dumps(structure(body), ensure_ascii=False))


def repolish(client, source: str, title: str, body: str, parse, expected: dict) -> dict:
    def payload(fix):
        data = {'原文全文': source[:60000], '现译文标题': title, '现译文正文': body}
        if fix:
            data['上一版结构不符'] = fix
        return data
    return guarded(client, payload, PROMPT.read_text(encoding='utf-8'), parse, expected)


def retranslate(client, source: str, parse, expected: dict | None) -> dict:
    def payload(fix):
        data = {'PDF全文': source[:60000]}
        if fix:
            data['上一版结构不符'] = fix
        return data
    return guarded(client, payload, TRANSLATE_PROMPT.read_text(encoding='utf-8'), parse, expected)


def pick(state: dict, wanted: list[str] | None, limit: int) -> list[dict]:
    rows = []
    for sha, row in state['files'].items():
        if row.get('status') != 'sealed':
            continue
        if wanted and not any(sha.startswith(prefix) for prefix in wanted):
            continue
        rows.append({'sha': sha, **row})
    rows.sort(key=lambda r: (r.get('day', ''), r['sha']))
    return rows[:limit] if limit else rows


def main(argv=None):
    parser = argparse.ArgumentParser(description='试润色已封存译稿，输出对比预览')
    parser.add_argument('--limit', type=int, default=2)
    parser.add_argument('--articles', default='', help='按 sha 前缀筛选，逗号分隔')
    parser.add_argument('--fresh', action='store_true', help='用新提示从 PDF 全文重新翻译，而不是润色旧译文')
    args = parser.parse_args(argv)
    from dotenv import load_dotenv
    load_dotenv(REPO / '.env')
    from shared.llm import parse_json_from_llm_text
    from ordo_scribe.medium import build_text_client, strip_links, strip_promotions
    wanted = [x.strip() for x in args.articles.split(',') if x.strip()] or None
    state = json.loads(STATE.read_text(encoding='utf-8'))
    rows = pick(state, wanted, args.limit)
    if not rows:
        raise SystemExit('没有匹配的已封存译稿')
    client = build_text_client()
    report = []
    try:
        for row in rows:
            package = Path(row['package'])
            meta, body = split_frontmatter(package.read_text(encoding='utf-8'))
            job = package.parent.parent
            source_file = job / 'source-reviewed.txt'
            if not source_file.exists():
                source_file = job / 'source.txt'
            source = source_file.read_text(encoding='utf-8')
            expected = structure(body)
            result = retranslate(client, source, parse_json_from_llm_text, None) if args.fresh \
                else repolish(client, source, meta.get('title', ''), body, parse_json_from_llm_text, expected)
            result['body'] = strip_promotions(strip_links(result['body']))
            target = OUT / (row['sha'][:12] + ('-fresh' if args.fresh else ''))
            target.mkdir(parents=True, exist_ok=True)
            (target / 'old.md').write_text(f"# {meta.get('title','')}\n\n{body}", encoding='utf-8')
            (target / 'new.md').write_text(f"# {result['title']}\n\n{result['body']}", encoding='utf-8')
            report.append({'sha': row['sha'][:12], 'day': row.get('day'), 'out': str(target),
                           'old_title': meta.get('title'), 'new_title': result['title'],
                           'structure': expected, 'chars': [len(body), len(result['body'])]})
            print(json.dumps(report[-1], ensure_ascii=False))
    finally:
        try:
            client._client.close()
        except Exception:
            pass
    print(json.dumps({'preview_dir': str(OUT), 'count': len(report)}, ensure_ascii=False))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())