#!/usr/bin/env python3
"""把已投递到微信草稿箱（publish-state=verified）的 Medium 封存包从
production/ 归档到 已入草稿箱/，并同步更新 state/handoff/publish-state 中的绝对路径。
包摘要按内容计算，移动目录不改变 package_hash。"""
import json, shutil, sys
from pathlib import Path

INBOX = Path(__file__).resolve().parents[1] / 'medium-pdfs'
PRODUCTION = INBOX / 'production'
ARCHIVE = INBOX / '已入草稿箱'
STATE = INBOX / '.automation/state.json'
HANDOFF = INBOX / '.automation/handoff.json'
PUBLISH_STATE = INBOX / '.automation/wechat-medium/publish-state.json'

def load(p):
    return json.loads(p.read_text(encoding='utf-8')) if p.exists() else None

def save(p, data):
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(p.suffix + '.tmp')
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    tmp.replace(p)

def main():
    ps = load(PUBLISH_STATE) or {}
    verified = {k.replace('medium-', ''): v for k, v in (ps.get('articles') or {}).items()
                if v.get('status') == 'verified'}
    if not verified:
        print('没有 verified 的封存包需要归档')
        return 0
    ARCHIVE.mkdir(exist_ok=True)
    # 清理旧的分组符号链接
    for link in ARCHIVE.iterdir():
        if link.is_symlink():
            link.unlink()
    moved = []
    state = load(STATE)
    handoff = load(HANDOFF)
    for sha in verified:
        src = PRODUCTION / sha
        dst = ARCHIVE / sha
        if dst.exists() and not src.exists():
            moved.append((sha, dst))
            continue
        if not src.exists():
            print(f'跳过 {sha[:10]}：production 与归档均不存在', file=sys.stderr)
            continue
        if dst.exists():
            print(f'跳过 {sha[:10]}：归档目标已存在', file=sys.stderr)
            continue
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(src), str(dst))
        moved.append((sha, dst))
    # 更新 state.json
    if state and isinstance(state.get('files'), dict):
        for sha, dst in moved:
            rec = state['files'].get(sha)
            if not rec:
                continue
            md = dst / '润色' / f'medium-{sha}.md'
            rec['package'] = str(md.resolve())
        save(STATE, state)
    # 更新 handoff.json（旧路径 production/<sha>/润色/.. -> 已入草稿箱/<sha>/润色/..）
    if handoff and isinstance(handoff.get('packages'), list):
        for pkg in handoff['packages']:
            article = Path(pkg.get('article', ''))
            if article.exists():
                continue
            parts = article.parts
            if 'production' not in parts:
                continue
            sha = parts[parts.index('production') + 1]
            md = ARCHIVE / sha / '润色' / article.name
            if md.exists():
                pkg['article'] = str(md.resolve())
                pkg['root'] = str(md.parent.parent.resolve())
        save(HANDOFF, handoff)
    # 更新 publish-state.json 的 receipt 路径
    if ps.get('articles'):
        for key, v in ps['articles'].items():
            rc = Path(v.get('receipt', ''))
            if rc.exists():
                continue
            sha = key.replace('medium-', '')
            candidate = ARCHIVE / sha / '.ordo/receipts/publish'
            if candidate.exists():
                files = sorted(candidate.rglob('*.json'))
                if files:
                    v['receipt'] = str(files[-1].resolve())
        save(PUBLISH_STATE, ps)
    for sha, dst in moved:
        print(f'归档 {sha[:12]} -> {dst}')
    print(f'共归档 {len(moved)} 个封存包')
    return 0

if __name__ == '__main__':
    raise SystemExit(main())
