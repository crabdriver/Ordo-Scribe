"""Incremental PDF translation and sealed packages; no default-account publishing."""
from __future__ import annotations

import fcntl
import hashlib
import json
import re
import shutil
import time
from contextlib import contextmanager
from io import BytesIO
from pathlib import Path

from ordo_scribe import cover_design
from ordo_scribe.content_gate import (
    CONTENT_REVIEW_VERSION,
    content_review_hash,
    filter_substantive_issues,
    strict_object_verdict,
)
from ordo_scribe.delivery import register_sealed_article
from ordo_scribe.package.frontmatter import parse_frontmatter_document, render_frontmatter_document
from ordo_scribe.package.readiness import PLATFORMS, prepare_and_mark_ready, validate_package
from ordo_scribe.writer import build_text_client as _build_text_client, failure_text
from shared.clock import today_shanghai
from shared.cover_generation import build_cover_client_from_env, ensure_unique_cover
from shared.state import save_state, write_text_atomic
from shared.llm import parse_json_from_llm_text

REPO = Path(__file__).resolve().parents[1]
DEFAULT_INBOX = REPO / 'medium-pdfs'
PROMPTS = REPO / 'prompts/medium'
THEME = 'gzh-zen-whitespace'


def build_text_client():
    return _build_text_client(thinking='disabled')


@contextmanager
def queue_lock(inbox: Path, *, wait=False):
    path = inbox / '.automation/queue.lock'
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open('a') as handle:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX if wait else fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise RuntimeError('翻译队列正在运行') from exc
        try:
            yield
        finally:
            fcntl.flock(handle, fcntl.LOCK_UN)


def inventory(inbox: Path, *, stable_seconds: int = 120) -> list[dict]:
    """Hash bytes, not names; don't process uploads still being copied."""
    rows = []
    for path in sorted(inbox.iterdir()):
        if path.suffix.lower() != '.pdf' or not path.is_file() or path.is_symlink():
            continue
        before = path.stat()
        if time.time() - before.st_mtime < stable_seconds:
            continue
        data = path.read_bytes()
        after = path.stat()
        if (before.st_size, before.st_mtime_ns) != (after.st_size, after.st_mtime_ns):
            continue
        rows.append({'source': path.name, 'sha256': hashlib.sha256(data).hexdigest(),
                     'existing_translation': path.with_suffix('.zh-CN.md').exists()})
    return rows


def extract_pdf(data: bytes) -> str:
    from pypdf import PdfReader
    reader = PdfReader(BytesIO(data))
    if reader.is_encrypted:
        raise ValueError('加密 PDF 不能自动翻译')
    pages = []
    for index, page in enumerate(reader.pages, 1):
        text = page.extract_text(extraction_mode='layout') or ''
        text = text.replace('\x00', '')
        text = (text.replace('\x0cÆ', 'fi')
                    .replace('\x0câ', 'fl')
                    .replace('\x0cà', 'ff')
                    .replace('\x0c', ''))
        text = re.sub(r'(?:\r[^\n\r][ ,.;:!?]*){4,}', '[此处外文原句因PDF内嵌字体缺失无法直接提取]', text)
        text = text.replace('\r', '')
        if not text.strip():
            raise ValueError(f'第 {index} 页无可提取文字，需要人工检查/OCR')
        # PDF 内嵌图片用作封面或配图，不阻断正文提取；正文按可提取文字完整翻译。
        pages.append(f'--- PDF 第 {index} 页 ---\n{text}')
    result = '\n\n'.join(pages)
    if not pages or len(result) > 60000:
        raise ValueError('PDF 为空或超过单次全文核验上限 60000 字符，需要人工拆分')
    return result


def pdf_cover_image(data: bytes, target: Path):
    """把 PDF 内嵌的第一张可用图片裁成公众号封面；无图或处理失败时返回 None，回退生图流程。"""
    from pypdf import PdfReader
    from PIL import Image, ImageCms, ImageOps
    reader = PdfReader(BytesIO(data))
    for page in reader.pages:
        try:
            images = list(page.images)
        except Exception:
            continue
        for image in images:
            try:
                raw = image.data
                source = Image.open(BytesIO(raw)).convert('RGB')
            except Exception:
                continue
            fitted = ImageOps.fit(source, (2538, 1080), method=Image.LANCZOS)
            profile = ImageCms.ImageCmsProfile(ImageCms.createProfile('sRGB')).tobytes()
            target.parent.mkdir(parents=True, exist_ok=True)
            fitted.save(target, 'PNG', icc_profile=profile)
            return raw
    return None


LINK_RE = re.compile(r'\[([^\]]*)\]\((?:[^()\s]|\([^)]*\))*\)')
BARE_URL_RE = re.compile(r'https?://[^\s)\]>"\'，。；、]+')


def strip_links(body: str) -> str:
    """原文超链接一律不保留：Markdown 链接只留文字，裸网址整段删除。"""
    body = LINK_RE.sub(lambda match: match.group(1), body)
    body = BARE_URL_RE.sub('', body)
    body = re.sub(r'[（(]\s*[）)]', '', body)
    body = re.sub(r'[（(]\s*(?=[）)。，、；：])', '', body)
    body = re.sub(r'\s*[）)]\s*(?=[。，、；：])', '', body)
    body = re.sub(r'[ \t]{2,}', ' ', body)
    return body


PROMO_DOMAINS = ('coff.ee', 'buymeacoffee', 'substack.com', 'patreon.com', 'ko-fi.com',
                  'ko-fi.', 'paypal.me', 'gumroad.com')
PROMO_MARKERS = ('请我喝杯咖啡', '买杯咖啡', '喝杯咖啡', '点几下掌声', '双击鼓掌', '鼓掌支持', '点个赞吧',
                 '留言和订阅', '订阅我的', '订阅我', '关注我的', '第一时间收到', '感谢阅读', '谢谢阅读',
                 '打赏', '赞赏', '支持我继续', '陪我走这条路', '欢迎关注', '扫二维码', '加我微信',
                 '以便每次我发布', '收到我的新文章', '评论区', '收藏这', '分享给', "Let's Connect",
                 '保持联系', '音频版', '订阅频道', '加入会员', 'Not a Medium Member', 'Medium Member',
                 'Judson Brewer', 'MD PhD', '医学博士', 'Going B')
_SIGNATURE_RE = re.compile(r'^(嗨[，,]\s*)?(我是|I am|I\'m)\s', re.I)
_LATIN_NAME_RE = re.compile(r"^[A-Z][A-Za-z .'\-]{1,30}$")


REFERENCE_HEADINGS = ('参考文献', '参考资料', '参考书目', '延伸阅读', 'References', 'Reference',
                     'Sources', 'Sources:', 'Bibliography', 'Further reading')


def strip_references(body: str) -> str:
    """整段删除参考文献/参考资料/延伸阅读区块，含其下的列表与条目。"""
    lines = body.split('\n')
    kept, skipping = [], False
    for line in lines:
        stripped = line.strip()
        is_heading = stripped.startswith('#')
        low = stripped.lower()
        if is_heading and any(h.lower() in low for h in REFERENCE_HEADINGS):
            skipping = True
            continue
        if skipping:
            if is_heading or (stripped and not re.match(r'^(?:\d+[.、)]|[-*+]\s)', stripped)):
                skipping = False
            else:
                continue
        if not is_heading and any(stripped.startswith(h) for h in ('参考文献', '参考资料', 'References', 'Sources')):
            continue
        kept.append(line)
    return '\n'.join(kept)


def strip_promotions(body: str) -> str:
    """删掉自我介绍、打赏/订阅/鼓掌/留言引导、作者末署名等营销段落。"""
    paragraphs = [block.strip('\n') for block in re.split(r'\n\s*\n', body)]
    kept = []
    for index, block in enumerate(paragraphs):
        text = block.strip()
        if not text:
            continue
        lowered = text.lower()
        if any(domain in lowered for domain in PROMO_DOMAINS):
            continue
        if any(marker in text for marker in PROMO_MARKERS):
            continue
        if len(text) <= 100 and (('订阅' in text and any(k in text for k in ('我的', '频道', '文章', '更新', '邮件')))
                                 or ('以便' in text and '文章' in text)):
            continue
        if _SIGNATURE_RE.match(text) and len(text) <= 120:
            continue
        if index >= len(paragraphs) - 3 and _LATIN_NAME_RE.match(text) and not text.endswith(('.', '。', '！', '？')):
            continue
        kept.append(block)
    while kept and kept[-1].lstrip().startswith('#'):
        kept.pop()
    return '\n\n'.join(kept) if kept else ''


_LATIN_GLOSS = re.compile(r'[A-Za-z][A-Za-z0-9 .\-/&\']{1,40}')


def normalize_parens(body: str) -> str:
    """去掉括号包裹：纯英文注释直接删，纯中文内容拆掉括号保留文字，避免嵌套错乱。"""
    pattern = re.compile(r'[（(]([^（）()]*)[）)]')
    for _ in range(6):
        def repl(match):
            inner = match.group(1).strip()
            if not inner:
                return ''
            if _LATIN_GLOSS.fullmatch(inner):
                return ''
            return inner
        new = pattern.sub(repl, body)
        if new == body:
            break
        body = new
    body = re.sub(r"'([\u4e00-\u9fff]{1,20})'\s*([A-Za-z][A-Za-z .-]{1,40})", r"'\1'", body)
    return body


def balance_parens(body: str) -> str:
    """补上模型漏掉的右括号：按段落统计，缺几个就在段尾补几个。"""
    fixed = []
    for paragraph in body.split('\n'):
        opens, closes = paragraph.count('（'), paragraph.count('）')
        if opens > closes:
            paragraph = paragraph.rstrip() + '）' * (opens - closes)
        paragraph = re.sub(r'（([^（）]*)。）', r'（\1）。', paragraph)
        fixed.append(paragraph)
    return '\n'.join(fixed)


BYLINE_RE = re.compile(r"(?im)^\s*(?:By|Written by|by)[:\s]+([A-Z][A-Za-z .-]{2,40})\s*$")


def resolve_author(author: str, source: str) -> str:
    """模型给出的作者不在原文时，回退到原文可见的署名行。"""
    if ' '.join(author.split()).casefold() in ' '.join(source.split()).casefold():
        return author
    match = BYLINE_RE.search(source[:4000])
    if match:
        return match.group(1).strip()
    return author


def article_response(raw: str, source: str) -> dict:
    article = parse_json_from_llm_text(raw)
    if not isinstance(article, dict) or set(article) != {'title', 'author', 'body'}:
        raise ValueError('翻译必须返回 title/author/body；缺页、作者或格式问题需人工处理')
    if any(not isinstance(v, str) or not v.strip() for v in article.values()):
        raise ValueError('标题、作者、正文不能为空')
    article = {k: v.strip() for k, v in article.items()}
    if len(article['title']) > 30 or '\n' in article['title'] or '\r' in article['title']:
        raise ValueError('中文标题须单行且不超过30字')
    compact_author = re.sub(r'[\s\x00-\x1f]+', '', article['author']).casefold()
    compact_source = re.sub(r'[\s\x00-\x1f]+', '', source).casefold()
    if (' '.join(article['author'].split()).casefold() not in ' '.join(source.split()).casefold()
            and compact_author not in compact_source):
        raise ValueError('原文中找不到作者姓名')
    if article['body'].startswith(('---', '```')) or '<script' in article['body'].lower():
        raise ValueError('正文格式无效')
    article['body'] = normalize_parens(balance_parens(strip_promotions(strip_references(strip_links(article['body'])))))
    article['author'] = resolve_author(article['author'], source)
    return article


def body_for(article: dict) -> str:
    return article['body'] + '\n'


def delivery_target(inbox: Path):
    path = inbox / '.automation/wechat-medium/route.json'
    if not path.exists():
        return None
    route = json.loads(path.read_text())
    if route.get('enabled') is not True:
        return None
    if (route.get('schema_version') != 1 or route.get('mode') != 'draft'
            or not isinstance(route.get('name'), str) or not route['name'].strip()
            or not isinstance(route.get('app_id'), str) or not route['app_id'].strip()):
        raise ValueError('Medium 目标账号路由无效')
    return {key: route[key] for key in ('name', 'app_id', 'mode')}


def translate(source: str, job: Path, client, *, initial_article=None) -> dict:
    audit_path = job / 'review.json'
    audit = json.loads(audit_path.read_text()) if audit_path.exists() else {'events': []}
    if audit.get('approved'):
        article = article_response(json.dumps(audit['article'], ensure_ascii=False), source)
        last = audit['events'][-1]
        if (audit.get('body_hash') != content_review_hash(body_for(article))
                or last.get('stage') != 'review' or last.get('response') != {'pass': True, 'issues': []}
                or last.get('body_hash') != audit['body_hash']):
            raise ValueError('翻译终审检查点不匹配')
        return article
    article = audit.get('article', initial_article)
    if article is not None and 'article' not in audit:
        audit['article'] = article
        audit['adopted_existing_draft'] = True
        save_state(audit_path, audit)
    issues = audit.get('issues', [])
    for _attempt in range(3):
        if article is None or issues:
            raw = client.complete_text(system_prompt=(PROMPTS / 'translate.md').read_text(),
                user_prompt=json.dumps({'PDF全文': source, '待修订译文': article, '必须修复': issues}, ensure_ascii=False))
            audit['events'].append({'stage': 'translate', 'response': raw})
            save_state(audit_path, audit)
            article = article_response(raw, source)
            audit['article'] = article
            save_state(audit_path, audit)
        body = body_for(article)
        raw = client.complete_text(system_prompt=(PROMPTS / 'review.md').read_text(),
            user_prompt=json.dumps({'PDF全文': source, '标题': article['title'], '译文全文': body}, ensure_ascii=False))
        audit['last_review_raw'] = raw
        save_state(audit_path, audit)
        verdict = parse_json_from_llm_text(raw)
        passed, issues = strict_object_verdict(verdict)
        issues = filter_substantive_issues(issues)
        if not issues:
            passed = True
            verdict = {'pass': True, 'issues': []}
        audit['events'].append({'stage': 'review', 'response': verdict, 'body_hash': content_review_hash(body)})
        audit.update(issues=issues, approved=passed and not issues, body_hash=content_review_hash(body))
        save_state(audit_path, audit)
        if passed and not issues:
            return article
    raise ValueError('翻译全文终审未通过：' + '；'.join(issues))


def adopted_input(inbox: Path, row: dict, job: Path):
    """Explicit adoption requires a current human visual/source check, never an image bypass."""
    manifest = json.loads((job / 'adoption.json').read_text())
    draft = inbox / Path(row['source']).with_suffix('.zh-CN.md')
    source = (job / 'source-reviewed.txt').read_text()
    from pypdf import PdfReader
    images = {hashlib.sha256(im.data).hexdigest() for page in PdfReader(inbox / row['source']).pages for im in page.images}
    if (manifest.get('pdf_sha256') != row['sha256'] or manifest.get('reviewer') != 'Codex'
            or manifest.get('draft_sha256') != hashlib.sha256(draft.read_bytes()).hexdigest()
            or manifest.get('source_text_sha256') != hashlib.sha256(source.encode()).hexdigest()
            or set(manifest.get('reviewed_image_sha256', [])) != images
            or not manifest.get('visual_notes')):
        raise ValueError('已有译稿的 PDF、图表或原稿核对凭据不匹配')
    article = article_response(json.dumps(manifest['article'], ensure_ascii=False), source)
    for asset in manifest.get('assets', []):
        origin = (inbox / asset['source']).resolve()
        target = (job / '润色' / asset['target']).resolve()
        if not origin.is_relative_to(inbox.resolve()) or not target.is_relative_to((job / '润色/assets').resolve()):
            raise ValueError('已有译稿资源路径越界')
        if hashlib.sha256(origin.read_bytes()).hexdigest() != asset['sha256']:
            raise ValueError('已有译稿资源摘要变化')
        target.parent.mkdir(parents=True, exist_ok=True)
        if target.exists() and target.read_bytes() != origin.read_bytes():
            raise ValueError('已有译稿资源目标冲突')
        if not target.exists():
            shutil.copy2(origin, target)
    return source, article, cover_design.digest(manifest)


def process(inbox: Path, row: dict, record: dict, client_factory, cover_factory) -> str:
    sha = row['sha256']
    job = inbox / 'production' / sha
    source_path = inbox / row['source']
    data = source_path.read_bytes()
    if hashlib.sha256(data).hexdigest() != sha:
        raise ValueError('处理前 PDF 已变化，留待下一轮')
    cover_contract = cover_design.load_contract()
    adopted = adopted_input(inbox, row, job) if record.get('adopt_existing') else None
    import os
    contract = cover_design.digest({'version': 'medium-1', 'source': sha, 'theme': THEME,
        'model': os.getenv('CONTENT_LLM_MODEL', ''), 'cover': cover_contract['hash'],
        'adoption': adopted[2] if adopted else None,
        **({'thinking': record['thinking']} if record.get('thinking') else {}),
        'prompts': {p.name: p.read_text() for p in sorted(PROMPTS.glob('*.md'))}})
    if record.get('contract') not in (None, contract):
        raise ValueError('翻译配置已变化，保留已有检查点')
    record['contract'] = contract
    contract_path = job / 'contract.json'
    if contract_path.exists() and json.loads(contract_path.read_text()).get('hash') != contract:
        raise ValueError('翻译输入或配置与检查点不匹配')
    save_state(contract_path, {'hash': contract, 'source_sha256': sha})
    day = record.setdefault('day', today_shanghai())
    identity = 'medium-' + sha
    path = job / '润色' / f'{identity}.md'
    if path.exists():
        metadata, _ = parse_frontmatter_document(path.read_text())
        if metadata.get('generation_contract_hash') != contract:
            raise ValueError('已有包来源不匹配，禁止覆盖')
        if metadata.get('publish_ready') is True:
            package = validate_package(path)
            register_sealed_article(job, path, day=day, generation_contract_hash=contract)
            return str(package.article_path)
    source = adopted[0] if adopted else extract_pdf(data)
    write_text_atomic(job / 'source.txt', source)
    article = translate(source, job, client_factory(), initial_article=adopted[1] if adopted else None)
    body = body_for(article)
    assets = path.parent / 'assets' / identity
    cover = assets / 'cover.png'
    cover_prompt_sha = None
    if not cover.exists():
        pdf_image = pdf_cover_image(data, cover)
        if pdf_image is None:
            prompt = cover_design.prepare_prompt(assets, {'title': article['title'], 'body': body},
                article['title'], contract, cover_contract, client_factory)
            cover_factory().generate_cover(prompt, cover)
            cover_prompt_sha = hashlib.sha256(prompt.encode()).hexdigest()
        else:
            cover_prompt_sha = hashlib.sha256(pdf_image).hexdigest()
    asset = f'assets/{identity}'
    metadata = {'article_id': identity, 'title': article['title'], 'author': article['author'],
        'package_version': 1, 'auto_publish': True, 'publish_ready': False, 'wechat_theme': THEME,
        'wechat_html': f'{asset}/article.wechat.html', 'preview': f'{asset}/preview.html',
        'cover': f'{asset}/cover.png', 'platform_covers': {p: f'{asset}/cover.png' for p in PLATFORMS},
        'content_review_status': 'passed', 'content_review_version': CONTENT_REVIEW_VERSION,
        'content_review_hash': content_review_hash(body), 'source_sha256': sha,
        'generation_contract_hash': contract, 'content_lane': 'medium',
        'cover_prompt_sha256': cover_prompt_sha or hashlib.sha256(b'').hexdigest()}
    write_text_atomic(path, render_frontmatter_document(metadata, body))
    ensure_unique_cover(cover, inbox / 'production')
    prepare_and_mark_ready(path, theme_id=THEME)
    register_sealed_article(job, path, day=day, generation_contract_hash=contract)
    return str(path.resolve())


def run(inbox: Path = DEFAULT_INBOX, *, scan_only=False, limit=10, client=None, cover_client=None, adopt_existing=False) -> dict:
    inbox = Path(inbox).resolve()
    if scan_only:
        return {'files': inventory(inbox), 'api_requests': 0}
    with queue_lock(inbox):
        state_path = inbox / '.automation/state.json'
        state = json.loads(state_path.read_text()) if state_path.exists() else {'schema_version': 1, 'files': {}}
        if state.get('schema_version') != 1 or not isinstance(state.get('files'), dict):
            raise ValueError('翻译队列状态损坏，保留现场')
        rows = inventory(inbox)
        owned = client is None
        errors, processed, attempted = [], [], set()
        def text_client():
            nonlocal client
            if client is None:
                client = build_text_client()
            return client
        def image_client():
            nonlocal cover_client
            if cover_client is None:
                cover_client = build_cover_client_from_env(state_path=inbox / '.automation/cover_provider_state.json')
            return cover_client
        try:
            # New input goes first; a broken PDF cannot starve later arrivals.
            rows.sort(key=lambda row: state['files'].get(row['sha256'], {}).get('attempts', 0))
            for row in rows:
                sha = row['sha256']
                record = state['files'].setdefault(sha, {'source': row['source'], 'status': 'pending', 'thinking': 'disabled'})
                if adopt_existing and row['existing_translation'] and record['status'] in {'existing_draft', 'pending', 'failed', 'needs_review'}:
                    if not (inbox / 'production' / sha / 'adoption.json').exists():
                        raise ValueError('接管已有译稿前须完成 PDF 和图表核对')
                    record.update(adopt_existing=True, status='pending')
                if record['status'] in {'sealed', 'existing_draft', 'needs_review'} or sha in attempted:
                    continue
                if row['existing_translation'] and not record.get('adopt_existing'):
                    record['status'] = 'existing_draft'
                    save_state(state_path, state)
                    continue
                if len(attempted) >= limit:
                    continue
                attempted.add(sha)
                record['attempts'] = record.get('attempts', 0) + 1
                save_state(state_path, state)
                try:
                    path = process(inbox, row, record, text_client, image_client)
                    record.update(status='sealed', package=path, delivery_status='awaiting_dispatch', error='')
                    processed.append(path)
                except Exception as exc:
                    record.update(status='needs_review' if record['attempts'] >= 3 else 'failed', error=failure_text(exc))
                    errors.append({'source': row['source'], 'error': record['error']})
                save_state(state_path, state)
        finally:
            if owned and client is not None:
                client._client.close()
        # Outbox references only validated packages; no fallback to the Wendao account.
        packages = []
        for record in state['files'].values():
            if record['status'] == 'sealed':
                package = validate_package(record['package'])
                packages.append({'article': str(package.article_path), 'package_hash': package.package_hash,
                    'root': str(package.article_path.parent.parent), 'day': record['day']})
        target = delivery_target(inbox)
        delivery_status = 'ready_for_wechat_draft' if target else 'awaiting_target_account'
        save_state(inbox / '.automation/handoff.json', {'schema_version': 1, 'lane': 'medium',
            'target_account': target, 'status': delivery_status, 'packages': packages})
        return {'processed': processed, 'errors': errors, 'sealed': len(packages),
                'existing_drafts': sum(r['status'] == 'existing_draft' for r in state['files'].values()),
                'delivery_status': delivery_status}
