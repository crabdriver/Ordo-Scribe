"""Two source-grounded daily articles; publication remains the publisher's job."""
from __future__ import annotations

import fcntl
import hashlib
import json
import os
import re
from contextlib import contextmanager
from datetime import date
from pathlib import Path
from urllib.parse import urlparse

from ordo_scribe.content_gate import CONTENT_REVIEW_VERSION, content_review_hash, strict_object_verdict
from ordo_scribe import cover_design
from ordo_scribe.delivery import DeliveryStatus, register_sealed_article, start_daily_intent, update_daily_intent
from ordo_scribe.package.frontmatter import parse_frontmatter_document, render_frontmatter_document
from ordo_scribe.package.readiness import PLATFORMS, prepare_and_mark_ready, validate_package
from shared.cover_generation import build_cover_client_from_env, ensure_unique_cover
from shared.llm import OpenAICompatibleTextClient
from shared.state import save_state, write_text_atomic

REPO_ROOT = Path(__file__).resolve().parents[1]
SOURCE_PATH = REPO_ROOT / '资料库/观点.md'
PROMPTS = REPO_ROOT / 'prompts/wendao'
DEFAULT_ROOT = REPO_ROOT / 'outputs/wendao'
THEME = 'minimal-navy'


class WriterBusy(RuntimeError):
    pass


class WriterRejected(RuntimeError):
    pass


def check_rejected(root: Path, day: str) -> None:
    _day(day)
    if (Path(root) / '.ordo/rejections' / f'{day}.json').exists():
        raise WriterRejected('用户已否定当天文章，禁止重新创作、冻结选题或恢复旧稿')


@contextmanager
def _writer_lock(root: Path):
    lock = Path(root) / '.ordo/writer.lock'
    lock.parent.mkdir(parents=True, exist_ok=True)
    with lock.open('a') as handle:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise WriterBusy('已有写作任务运行，未重复启动') from exc
        yield


def failure_text(exc: Exception) -> str:
    text = f'{type(exc).__name__}: {exc}'
    for key, value in os.environ.items():
        if len(value) >= 4 and any(word in key.upper() for word in ('KEY', 'TOKEN', 'SECRET', 'PASSWORD', 'WEBHOOK')):
            text = text.replace(value, '<redacted>')
    return text[:1500]


def _text(value, field: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f'{field} 必须为非空文本')
    return value.strip()


def _day(value) -> date:
    if not isinstance(value, str) or not re.fullmatch(r'\d{4}-\d{2}-\d{2}', value):
        raise ValueError('日期必须为 YYYY-MM-DD')
    return date.fromisoformat(value)


def source_sections(text: str | None = None) -> dict[str, list[str]]:
    sections: dict[str, list[str]] = {}
    current = None
    for line in (text if text is not None else SOURCE_PATH.read_text(encoding='utf-8')).splitlines():
        heading = re.match(r'^#{1,6}\s+(.+?)\s*$', line)
        if heading:
            current = heading.group(1)
            if current in sections:
                raise ValueError(f'资料库标题重复：{current}')
            sections[current] = []
        elif line.startswith('- ') and current:
            sections[current].append(line[2:].strip())
        elif line.strip() and current and sections[current]:
            sections[current][-1] += '\n' + line.strip()
    return sections


def _validated_topics(raw: bytes, day: str) -> dict:
    _day(day)
    topics = json.loads(raw.decode('utf-8'))
    if not isinstance(topics, dict) or set(topics) != {'schema_version', 'day', 'source_sha256', 'topics'}:
        raise ValueError('选题只能包含 schema_version/day/source_sha256/topics，不能预先夹带新闻')
    if type(topics['schema_version']) is not int or topics['schema_version'] != 1 or topics['day'] != day:
        raise ValueError('选题 schema_version 必须为 1，day 必须为所属业务日')
    source = SOURCE_PATH.read_bytes()
    if topics['source_sha256'] != hashlib.sha256(source).hexdigest():
        raise ValueError('资料库 hash 不匹配，请按当前原文重新选题')
    sections = source_sections(source.decode('utf-8'))
    if not isinstance(topics['topics'], list) or len(topics['topics']) != 2:
        raise ValueError('每天必须先确定恰好 2 条要讲的道理')
    fields = {'section', 'point', 'quote', 'thesis', 'explanation', 'reader_tension', 'search_queries'}
    for item in topics['topics']:
        if not isinstance(item, dict) or set(item) != fields:
            raise ValueError('选题字段不完整或夹带新闻；先确定原文道理和搜索方向')
        section = _text(item['section'], 'topic.section')
        point = item.get('point')
        if section not in sections or type(point) is not int or not 1 <= point <= len(sections[section]):
            raise ValueError('资料观点 section/point 无法定位原文')
        if _text(item['quote'], 'topic.quote') not in sections[section][point - 1]:
            raise ValueError('资料观点 quote 必须是该条原文连续摘录')
        for field in ('thesis', 'explanation', 'reader_tension'):
            _text(item[field], f'topic.{field}')
        queries = item['search_queries']
        if not isinstance(queries, list) or not queries:
            raise ValueError('search_queries 必须是非空列表')
        for query in queries:
            _text(query, 'search_queries')
    return topics


def set_topics(root: Path, input_path: Path, day: str) -> Path:
    check_rejected(root, day)
    raw = Path(input_path).read_bytes()
    _validated_topics(raw, day)
    target = Path(root) / '.ordo/topics' / f'{day}.json'
    with _writer_lock(root):
        check_rejected(root, day)
        if target.exists():
            if target.read_bytes() != raw:
                raise ValueError('当天道理已冻结，禁止搜索新闻后改换选题')
        else:
            write_text_atomic(target, raw.decode('utf-8'))
    return target


def _load_topics(root: Path, day: str) -> tuple[dict, str]:
    raw = (Path(root) / '.ordo/topics' / f'{day}.json').read_bytes()
    return _validated_topics(raw, day), hashlib.sha256(raw).hexdigest()


def validate_plan(path: Path, day: str, *, root: Path = DEFAULT_ROOT) -> dict:
    today = _day(day)
    plan = json.loads(Path(path).read_text(encoding='utf-8'))
    fields = {'schema_version', 'day', 'researched_on', 'topics_sha256', 'articles'}
    if not isinstance(plan, dict) or set(plan) != fields or type(plan.get('schema_version')) is not int or plan['schema_version'] != 2:
        raise ValueError('计划必须使用 schema_version=2 的道理先行结构，旧候选新闻计划不再接受')
    if plan['day'] != day or plan['researched_on'] != day:
        raise ValueError('必须使用所属业务日当天重新研究的计划')
    _, topics_hash = _load_topics(root, day)
    if plan['topics_sha256'] != topics_hash:
        raise ValueError('topics_sha256 不匹配，不能搜索后修改已冻结的道理')
    articles = plan['articles']
    if not isinstance(articles, list) or len(articles) != 2:
        raise ValueError('计划必须为两条已冻结道理各研究一篇文章')
    indexes, ids, titles, urls = set(), set(), set(), set()
    for article in articles:
        if not isinstance(article, dict) or set(article) != {'topic_index', 'stories'}:
            raise ValueError('文章只能引用 topic_index 和对应 stories，不能另写道理')
        index = article['topic_index']
        if type(index) is not int or index not in (1, 2) or index in indexes:
            raise ValueError('topic_index 必须分别为 1 和 2')
        indexes.add(index)
        stories = article['stories']
        if not isinstance(stories, list) or not stories:
            raise ValueError('每条道理至少需要一则经过核实的新闻例证')
        article_urls = set()
        for story in stories:
            if not isinstance(story, dict) or not {'id', 'title', 'sources', 'connection'} <= set(story) or set(story) - {'id', 'title', 'event_date', 'sources', 'connection'}:
                raise ValueError('新闻例证字段无效')
            identity, title = _text(story['id'], 'story.id'), _text(story['title'], 'story.title')
            if identity in ids or title in titles:
                raise ValueError('文章必须使用不同故事和独立的新闻来源')
            ids.add(identity); titles.add(title)
            _text(story['connection'], 'story.connection')
            if story.get('event_date') is not None:
                _day(story['event_date'])
            sources = story['sources']
            if not isinstance(sources, list) or not sources:
                raise ValueError('每则例证都需要已阅读的新闻来源')
            recent = False
            for source in sources:
                if not isinstance(source, dict) or set(source) != {'url', 'title', 'date', 'excerpt'}:
                    raise ValueError('新闻来源字段无效')
                url = urlparse(_text(source['url'], 'source.url'))
                if url.scheme not in ('http', 'https') or not url.hostname or url.username or url.password:
                    raise ValueError('新闻来源必须是无凭据的 http/https URL')
                if source['url'] in urls:
                    raise ValueError('文章必须使用不同故事和独立的新闻来源')
                article_urls.add(source['url'])
                _text(source['title'], 'source.title'); _text(source['excerpt'], 'source.excerpt')
                age = (today - _day(source['date'])).days
                if age < 0:
                    raise ValueError('新闻发布日期不能在未来')
                recent |= age <= 7
            if not recent:
                raise ValueError('每则例证至少有一条最近 7 天的新闻证据')
        urls |= article_urls
    return plan


def build_text_client(*, thinking=None) -> OpenAICompatibleTextClient:
    values = [os.getenv(name, '').strip() for name in ('CONTENT_LLM_API_KEY', 'CONTENT_LLM_BASE_URL', 'CONTENT_LLM_MODEL')]
    if not all(values):
        raise ValueError('缺少 CONTENT_LLM_API_KEY / CONTENT_LLM_BASE_URL / CONTENT_LLM_MODEL')
    return OpenAICompatibleTextClient(api_key=values[0], base_url=values[1], model=values[2], **({'thinking': thinking} if thinking is not None else {}))


def check_environment(root: Path) -> None:
    cover_design.load_contract()
    client = build_text_client()
    try:
        build_cover_client_from_env(state_path=Path(root) / '.ordo/cover_provider_state.json')
    finally:
        client._client.close()


def generation_hash(plan: dict, cover_contract: dict | None = None) -> str:
    payload = {
        'version': 'wendao-2', 'plan': plan,
        'model': os.getenv('CONTENT_LLM_MODEL', ''), 'theme': THEME,
        'cover_contract': (cover_contract or cover_design.load_contract())['hash'],
        'prompts': {p.name: p.read_text(encoding='utf-8') for p in sorted(PROMPTS.glob('*.md'))},
    }
    return 'wendao-2:' + hashlib.sha256(json.dumps(payload, ensure_ascii=False, sort_keys=True).encode()).hexdigest()


def article_context(plan: dict, article: dict, topics: dict, sections: dict | None = None) -> dict:
    topic = topics['topics'][article['topic_index'] - 1]
    return {
        '业务日': plan['day'], '当日核验日期': plan['researched_on'],
        '要讲的道理': topic['thesis'], '道理的展开': topic['explanation'],
        '读者的矛盾': topic['reader_tension'],
        '资料观点': (sections if sections is not None else source_sections())[topic['section']][topic['point'] - 1],
        '采用的观点': topic['quote'],
        '新闻例证': [{'故事': story['title'], '事件日期': story.get('event_date'),
                    '新闻证据': story['sources'], '说明关系': story['connection']}
                   for story in article['stories']],
    }


def _prompt(name: str) -> str:
    return (PROMPTS / 'purpose.md').read_text(encoding='utf-8') + '\n\n' + (PROMPTS / f'{name}.md').read_text(encoding='utf-8')


def _article_response(raw: str) -> dict:
    article = json.loads(raw)
    if not isinstance(article, dict) or set(article) != {'title', 'body'}:
        raise ValueError('文章必须是只有 title/body 的 JSON 对象')
    title, body = _text(article['title'], 'title'), _text(article['body'], 'body')
    if len(title) > 30 or '\n' in title:
        raise ValueError('共享发布标题必须为单行且不超过 30 字')
    if body.startswith('---') or body.startswith('```'):
        raise ValueError('正文不能包含 frontmatter 或外层代码块')
    return {'title': title, 'body': body}


def create_article(client, context: dict, *, audit_path: Path | None = None,
                   initial_article: dict | None = None, feedback: dict | None = None) -> dict:
    if (initial_article is None) != (feedback is None):
        raise ValueError('修订原文和人工审稿意见必须同时提供')
    audit = {'schema_version': 1, 'context': context, 'events': []}
    if initial_article is not None:
        initial_article = _article_response(json.dumps(initial_article, ensure_ascii=False))
        audit.update(initial_article=initial_article, revision_feedback=feedback)

    def persist():
        if audit_path is not None:
            save_state(audit_path, audit)

    def ask(stage, **extra):
        request = {**context, **extra}
        if feedback is not None:
            request['人工审稿意见'] = feedback
        response = client.complete_text(system_prompt=_prompt(stage), user_prompt=json.dumps(request, ensure_ascii=False))
        event = {'stage': stage, 'response': response}
        if '待终审全文' in extra:
            event['body_hash'] = content_review_hash(extra['待终审全文']['body'])
        audit['events'].append(event)
        persist()
        return response

    article = initial_article if initial_article is not None else _article_response(ask('write'))
    article = _article_response(ask('polish', 待处理文章=article))
    allowed = {source['url'] for story in context['新闻例证'] for source in story['新闻证据']}
    for attempt in range(3):
        verdict = json.loads(ask('review', 待终审全文=article))
        passed, issues = strict_object_verdict(verdict)
        if not isinstance(verdict, dict) or set(verdict) != {'pass', 'issues'} or type(verdict.get('pass')) is not bool:
            raise ValueError('终审 JSON 格式无效')
        links = set(re.findall(r'https?://[^\s<>\])]+', article['body']))
        if links - allowed:
            issues.append('正文出现不在新闻证据中的链接')
        if passed and not issues:
            audit.update(final_body_hash=content_review_hash(article['body']), final_article=article, final_verdict=verdict)
            persist()
            return article
        if attempt == 2:
            raise ValueError('终审未通过：' + '；'.join(issues))
        article = _article_response(ask('polish', 待处理文章=article, 必须修复的问题=issues))
    raise AssertionError('unreachable')


def _package(path: Path, identity: str, article: dict, contract: str, topic: dict, source_hash: str,
             cover_prompt: str) -> None:
    asset = f'assets/{identity}'
    metadata = {
        'article_id': identity, 'title': article['title'], 'package_version': 1,
        'auto_publish': True, 'publish_ready': False, 'wechat_theme': THEME,
        'wechat_html': f'{asset}/article.wechat.html', 'preview': f'{asset}/preview.html',
        'cover': f'{asset}/cover.png', 'platform_covers': {p: f'{asset}/cover.png' for p in PLATFORMS},
        'content_review_status': 'passed', 'content_review_version': CONTENT_REVIEW_VERSION,
        'content_review_hash': content_review_hash(article['body']), 'generation_contract_hash': contract,
        'source_sha256': source_hash,
        'cover_prompt_sha256': hashlib.sha256(cover_prompt.encode()).hexdigest(),
        'source_section': topic['section'], 'source_point': topic['point'],
    }
    write_text_atomic(path, render_frontmatter_document(metadata, article['body']))


def run_daily(root: Path, plan_path: Path, day: str, *, client=None, cover_client=None) -> dict:
    root, plan_path = Path(root), Path(plan_path)
    check_rejected(root, day)
    plan = validate_plan(plan_path, day, root=root)
    topics, topics_hash = _load_topics(root, day)
    if topics_hash != plan['topics_sha256']:
        raise ValueError('topics_sha256 在计划验证后变化，保留现场')
    source = SOURCE_PATH.read_bytes()
    if hashlib.sha256(source).hexdigest() != topics['source_sha256']:
        raise ValueError('资料库在计划验证后发生变化，请重新核对')
    sections = source_sections(source.decode('utf-8'))
    cover_contract = cover_design.load_contract()
    contract = generation_hash(plan, cover_contract)
    # ponytail: 一个写作锁覆盖两篇与封面；吞吐需求变大时才拆成按业务日的锁。
    with _writer_lock(root):
        check_rejected(root, day)
        state_path = root / '.ordo/writer' / f'{day}.json'
        state = json.loads(state_path.read_text()) if state_path.exists() else {'generation_contract_hash': contract, 'articles': {}}
        if not isinstance(state, dict) or not isinstance(state.get('articles'), dict):
            raise ValueError('写作状态损坏，保留现场')
        if state.get('generation_contract_hash') != contract:
            raise ValueError('当天计划或创作配置已变化，保留已有包，不自动重做或增加第三篇')
        save_state(state_path, state)
        start_daily_intent(root, day, candidate_titles=[t['thesis'] for t in topics['topics']], min_verified_articles=2)
        errors, ready = [], []
        owned_client = False

        def text_client():
            nonlocal client, owned_client
            if client is None:
                client = build_text_client(); owned_client = True
            return client

        try:
            for research in sorted(plan['articles'], key=lambda item: item['topic_index']):
                index = research['topic_index']
                topic = topics['topics'][index - 1]
                identity = f'{day.replace("-", "")}-wendao-{index:02d}'
                path = root / '润色' / f'{identity}.md'
                record = state['articles'].setdefault(identity, {})
                audit_path = root / '.ordo/reviews' / day / f'{identity}.json'
                try:
                    metadata = parse_frontmatter_document(path.read_text())[0] if path.exists() else {}
                    if metadata.get('publish_ready') is True or record.get('status') == 'ready':
                        validate_package(path)
                        if metadata.get('generation_contract_hash') != contract:
                            raise ValueError('ready 包不属于当前创作输入')
                        prompt = cover_design.prepare_prompt(
                            path.parent / 'assets' / identity, record['approved_article'], topic['thesis'],
                            contract, cover_contract, text_client, existing_only=True)
                        if metadata.get('cover_prompt_sha256') != hashlib.sha256(prompt.encode()).hexdigest():
                            raise ValueError('封存包与封面提示词摘要不匹配')
                    else:
                        if path.exists() and metadata.get('generation_contract_hash') != contract:
                            raise ValueError('同名未完成包来源不明，禁止覆盖')
                        article = record.get('approved_article')
                        if article is None:
                            article = create_article(text_client(), article_context(plan, research, topics, sections), audit_path=audit_path)
                            record.update(approved_article=article, approved_hash=content_review_hash(article['body']), status='reviewed')
                            save_state(state_path, state)
                        if record.get('approved_hash') != content_review_hash(article['body']):
                            raise ValueError('已审正文检查点摘要不匹配')
                        audit = json.loads(audit_path.read_text(encoding='utf-8'))
                        if (audit.get('final_article') != article
                                or audit.get('final_body_hash') != record['approved_hash']
                                or audit.get('final_verdict') != {'pass': True, 'issues': []}
                                or not audit.get('events') or audit['events'][-1].get('stage') != 'review'
                                or audit['events'][-1].get('body_hash') != record['approved_hash']
                                or json.loads(audit['events'][-1]['response']) != audit['final_verdict']):
                            raise ValueError('已审正文缺少匹配的完整终审记录')
                        cover = path.parent / 'assets' / identity / 'cover.png'
                        prompt = cover_design.prepare_prompt(
                            cover.parent, article, topic['thesis'], contract, cover_contract, text_client)
                        _package(path, identity, article, contract, topic, topics['source_sha256'], prompt)
                        if not cover.exists():
                            if cover_client is None:
                                cover_client = build_cover_client_from_env(state_path=root / '.ordo/cover_provider_state.json')
                            cover_client.generate_cover(prompt, cover)
                        ensure_unique_cover(cover, path.parent / 'assets')
                        prepare_and_mark_ready(path, theme_id=THEME)
                    register_sealed_article(root, path, day=day, generation_contract_hash=contract)
                    record.update(status='ready', failure_reason='')
                    ready.append(str(path))
                except Exception as exc:
                    reason = failure_text(exc)
                    record['failure_reason'] = reason
                    errors.append(f'{identity}：{reason}')
                save_state(state_path, state)
        finally:
            if owned_client:
                client._client.close()
        if errors or len(ready) != 2:
            update_daily_intent(root, day, DeliveryStatus.CREATION_FAILED, failure_reason='\n'.join(errors) or '当天不足两篇合格发布包')
        return {'day': day, 'ready': len(ready), 'expected': 2, 'articles': ready, 'errors': errors}
