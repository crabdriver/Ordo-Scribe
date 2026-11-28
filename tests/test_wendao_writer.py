import fcntl
import hashlib
import json
from pathlib import Path

import pytest
from PIL import Image, ImageCms, ImageDraw

from ordo_scribe import writer
from ordo_scribe.delivery import load_daily_intent
from ordo_scribe.package.frontmatter import parse_frontmatter_document
from ordo_scribe.package.readiness import validate_package


DAY = '2099-01-08'


@pytest.fixture
def topics_input(tmp_path, monkeypatch):
    source = tmp_path / 'source.md'
    source.write_text('# 资料标题\n\n# 学习\n\n- 学到的东西要能解决眼前问题。\n- 决定之后也要检查变化。\n')
    monkeypatch.setattr(writer, 'SOURCE_PATH', source)
    data = {
        'schema_version': 1, 'day': DAY,
        'source_sha256': hashlib.sha256(source.read_bytes()).hexdigest(),
        'topics': [
            {'section': '学习', 'point': i + 1,
             'quote': ['学到的东西要能解决眼前问题。', '决定之后也要检查变化。'][i],
             'thesis': ['知识的价值要在行动里检验', '计划需要根据条件变化修正'][i],
             'explanation': ['听懂不等于会用，需要真实反馈', '做好计划后仍需关注原有条件是否变化'][i],
             'reader_tension': ['学了很多却依然不会做', '提前计划过，遇到变化还是不知所措'][i],
             'search_queries': [['学习 实践 反馈 新闻'], ['变化 条件 修正 新闻']][i]}
            for i in range(2)
        ],
    }
    path = tmp_path / 'topics-input.json'
    path.write_text(json.dumps(data, ensure_ascii=False))
    return tmp_path / 'production', path, data


@pytest.fixture
def plan(topics_input, tmp_path):
    root, incoming, _ = topics_input
    frozen = root / '.ordo/topics' / f'{DAY}.json'
    frozen.parent.mkdir(parents=True)
    frozen.write_bytes(incoming.read_bytes())
    data = {
        'schema_version': 2, 'day': DAY, 'researched_on': DAY,
        'topics_sha256': hashlib.sha256(frozen.read_bytes()).hexdigest(),
        'articles': [
            {'topic_index': i + 1, 'stories': [
                {'id': str(i), 'title': f'事件{i}', 'event_date': DAY,
                 'connection': f'报道中的事实说明第{i + 1}条道理的适用条件，不证明必然成功。',
                 'sources': [{'url': f'https://news.example.org/story/{i}', 'title': f'报道{i}',
                              'date': DAY, 'excerpt': f'活动{i}将在今天开展，参与者可以现场体验。'}]}
            ]} for i in range(2)
        ],
    }
    path = tmp_path / 'plan.json'
    path.write_text(json.dumps(data, ensure_ascii=False))
    return root, path, data


def frozen_topics(root):
    return json.loads((root / '.ordo/topics' / f'{DAY}.json').read_text())


class Client:
    def __init__(self, verdicts=None):
        self.calls = []
        self.verdicts = iter(verdicts or [])

    def complete_text(self, *, system_prompt, user_prompt):
        self.calls.append((system_prompt, user_prompt))
        if '封面策划 JSON' in system_prompt:
            return json.dumps({'type': 'metaphor', 'palette': 'retro', 'rendering': 'screen-print',
                'mood': 'balanced', 'subject': '一个人踩着书本搭起的小桥跨过溪流',
                'composition': '主体居中，两侧溪水留白', 'lighting': '暖色侧光，深色前景',
                'rationale': '知识变成可走过的桥，表达行动检验理解'}, ensure_ascii=False)
        if '只输出终审 JSON' in system_prompt:
            return json.dumps(next(self.verdicts, {'pass': True, 'issues': []}), ensure_ascii=False)
        i = '1' if 'https://news.example.org/story/1' in user_prompt else '0'
        return json.dumps({'title': f'把今天的选择想清楚{i}', 'body':
            f'据[公开报道](https://news.example.org/story/{i})，活动将在今天开展。\n\n'
            '对需要做决定的人，可以先核对自己的安排，再尝试一个成本可控的动作。'
            '这只是从事件得到的一种做法，是否适用还要看自己的处境。'}, ensure_ascii=False)


class Cover:
    def __init__(self, fail=False):
        self.calls = []
        self.fail = fail

    def generate_cover(self, prompt, target):
        self.calls.append((prompt, target))
        if self.fail:
            raise RuntimeError('cover unavailable')
        target.parent.mkdir(parents=True, exist_ok=True)
        # Distinct test articles need distinct covers, independent of pytest's temp path.
        color = (50 * int(target.parent.name.rsplit('-', 1)[-1]), 50, 100)
        image = Image.new('RGB', (2538, 1080), color)
        draw = ImageDraw.Draw(image)
        for x in range(150, 2400, 120):
            draw.line((x, 80, x + 60, 1000), fill=(150, 190, 220), width=6)
        image.save(target, icc_profile=
            ImageCms.ImageCmsProfile(ImageCms.createProfile('sRGB')).tobytes())
        return target


def rewrite(path, data):
    path.write_text(json.dumps(data, ensure_ascii=False))


def test_valid_plan_points_locate_original_and_recent_sources(plan):
    root, path, data = plan
    data['articles'][0]['stories'][0]['sources'][0]['date'] = '2099-01-01'
    rewrite(path, data)
    assert writer.validate_plan(path, DAY, root=root) == data


@pytest.mark.parametrize('change', [
    lambda p: p.update(day='2099-01-07'),
    lambda p: p.update(researched_on='2099-01-07'),
    lambda p: p.update(schema_version=1),
    lambda p: p.update(topics_sha256='0' * 64),
    lambda p: p.update(articles=p['articles'][:1]),
    lambda p: p['articles'][1].update(topic_index=1),
    lambda p: p['articles'][0].update(topic_index=True),
    lambda p: p['articles'][0].update(stories=[]),
    lambda p: p['articles'][1].update(stories=p['articles'][0]['stories']),
    lambda p: p['articles'][0]['stories'][0].update(connection=''),
    lambda p: p['articles'][0]['stories'][0]['sources'][0].update(date='2099-01-09'),
    lambda p: p['articles'][0]['stories'][0]['sources'][0].update(date='2098-12-31'),
    lambda p: p['articles'][0]['stories'][0]['sources'][0].update(url='file:///private/data'),
    lambda p: p['articles'][0]['stories'][0]['sources'][0].update(excerpt=''),
    lambda p: p['articles'][1]['stories'][0]['sources'][0].update(url='https://news.example.org/story/0'),
    lambda p: p['articles'][0].update(thesis='搜完新闻后另换主旨'),
])
def test_invalid_plan_is_blocked_without_writes(plan, change):
    root, path, data = plan
    before = {p: p.read_bytes() for p in root.rglob('*') if p.is_file()}
    change(data); rewrite(path, data)
    with pytest.raises(ValueError):
        writer.run_daily(root, path, DAY, client=Client(), cover_client=Cover())
    assert {p: p.read_bytes() for p in root.rglob('*') if p.is_file()} == before


def test_two_articles_seal_register_and_rerun_without_model_or_cover(plan):
    root, path, _ = plan
    client, cover = Client(), Cover()
    result = writer.run_daily(root, path, DAY, client=client, cover_client=cover)
    assert result['ready'] == 2 and not result['errors'], result
    assert len(client.calls) == 8 and len(cover.calls) == 2
    intent = load_daily_intent(root, DAY)
    assert intent['min_verified_articles'] == 2 and len(intent['article_ids']) == 2
    before = {}
    for article in (root / '润色').glob('*.md'):
        package = validate_package(article)
        metadata, body = parse_frontmatter_document(article.read_text())
        assert metadata['wechat_theme'] == 'minimal-navy'
        assert '**' not in body
        assert metadata['content_review_hash'] == writer.content_review_hash(body)
        before[article] = article.read_bytes()
        assert (root / '.ordo/receipts/scribe' / DAY / f'{package.article_id}.json').exists()
    client.calls.clear(); cover.calls.clear()
    assert writer.run_daily(root, path, DAY, client=client, cover_client=cover)['ready'] == 2
    assert not client.calls and not cover.calls
    assert before == {p: p.read_bytes() for p in before}


def test_repair_rechecks_complete_final_text_and_preserves_evidence(plan):
    root, path, _ = plan
    client = Client([{'pass': False, 'issues': ['结论没有限定适用范围']}, {'pass': True, 'issues': []}])
    assert writer.run_daily(root, path, DAY, client=client, cover_client=Cover())['ready'] == 2
    assert len(client.calls) == 10
    reviews = [u for s, u in client.calls if '只输出终审 JSON' in s]
    assert len(reviews) == 3
    assert all('新闻证据' in p and '资料观点' in p for s, p in client.calls if '封面策划 JSON' not in s)
    assert all('资料标题' not in p for _, p in client.calls)
    assert all('anti_ai_rules' not in s and 'temporary_evergreen' not in s for s, _ in client.calls)
    audit = json.loads((root / '.ordo/reviews' / DAY / '20990108-wendao-01.json').read_text())
    assert [e['stage'] for e in audit['events']] == ['write', 'polish', 'review', 'polish', 'review']
    assert json.loads(audit['events'][2]['response'])['pass'] is False
    assert audit['final_verdict'] == {'pass': True, 'issues': []}
    metadata, body = parse_frontmatter_document((root / '润色/20990108-wendao-01.md').read_text())
    assert audit['final_body_hash'] == metadata['content_review_hash'] == writer.content_review_hash(body)


def test_explicit_revision_polishes_full_article_and_rechecks_feedback(plan, tmp_path):
    root, _, data = plan
    original = {'title': '需要修订的标题', 'body': '据[报道](https://news.example.org/story/0)，原先的判断需要限定范围。'}
    feedback = {'issues': [{'quote': '原先的判断', 'problem': '缺少限制', 'instruction': '说明适用条件'}]}
    client = Client([{'pass': False, 'issues': ['仍然缺少适用条件']}, {'pass': True, 'issues': []}])
    audit_path = tmp_path / 'revision.json'
    article = writer.create_article(
        client, writer.article_context(data, data['articles'][0], frozen_topics(root)),
        audit_path=audit_path, initial_article=original, feedback=feedback,
    )
    audit = json.loads(audit_path.read_text())
    assert [event['stage'] for event in audit['events']] == ['polish', 'review', 'polish', 'review']
    assert json.loads(client.calls[0][1])['待处理文章'] == original
    assert all(json.loads(user)['人工审稿意见'] == feedback for _, user in client.calls)
    assert json.loads(client.calls[-1][1])['待终审全文'] == article
    assert audit['initial_article'] == original and audit['revision_feedback'] == feedback
    assert audit['final_body_hash'] == writer.content_review_hash(article['body'])
    assert audit['events'][-1]['body_hash'] == audit['final_body_hash']


def test_explicit_revision_requires_article_and_feedback_together(plan):
    root, _, data = plan
    context = writer.article_context(data, data['articles'][0], frozen_topics(root))
    client = Client()
    with pytest.raises(ValueError, match='原文和人工审稿意见必须同时提供'):
        writer.create_article(client, context, initial_article={'title': '标题', 'body': '正文'})
    with pytest.raises(ValueError, match='原文和人工审稿意见必须同时提供'):
        writer.create_article(client, context, feedback={'issues': ['问题']})
    assert not client.calls


def test_rejected_story_has_bounded_repairs_and_partial_day_is_failure(plan):
    root, path, _ = plan
    client = Client([{'pass': False, 'issues': ['没有来源的事实']} for _ in range(3)])
    result = writer.run_daily(root, path, DAY, client=client, cover_client=Cover())
    assert result['ready'] == 1 and len(result['errors']) == 1
    assert len(client.calls) == 11  # first: 7 text calls; second: 3 text + 1 cover plan
    intent = load_daily_intent(root, DAY)
    assert intent['min_verified_articles'] == 2
    assert intent['status'] == 'CREATION_FAILED' and '没有来源' in intent['failure_reason']
    assert len(list((root / '润色').glob('*.md'))) == 1


def test_cover_failure_resumes_approved_text_without_regeneration(plan):
    root, path, _ = plan
    client = Client()
    first = writer.run_daily(root, path, DAY, client=client, cover_client=Cover(fail=True))
    assert first['ready'] == 0
    assert len(client.calls) == 8
    client.calls.clear()
    assert writer.run_daily(root, path, DAY, client=client, cover_client=Cover())['ready'] == 2
    assert not client.calls


def test_baoyu_prompt_saved_before_backend_and_bound_to_full_article(plan):
    root, path, _ = plan
    class InspectCover(Cover):
        def generate_cover(self, prompt, target):
            saved = target.parent / 'prompts/01-cover.md'
            assert saved.read_text() == prompt
            design = json.loads((target.parent / 'cover-plan.json').read_text())
            assert design['prompt_sha256'] == hashlib.sha256(prompt.encode()).hexdigest()
            assert '2538x1080' in prompt and '任何可见文字' in prompt
            return super().generate_cover(prompt, target)
    client = Client()
    result = writer.run_daily(root, path, DAY, client=client, cover_client=InspectCover())
    assert result['ready'] == 2, result
    requests = [json.loads(u) for s, u in client.calls if '封面策划 JSON' in s]
    assert len(requests) == 2
    assert all('body' in r['article'] and '资料观点' not in r for r in requests)


def test_invalid_cover_plan_blocks_images_and_retry_keeps_approved_text(plan):
    root, path, _ = plan
    class InvalidPlanner(Client):
        def complete_text(self, *, system_prompt, user_prompt):
            if '封面策划 JSON' in system_prompt:
                return '{}'
            return super().complete_text(system_prompt=system_prompt, user_prompt=user_prompt)
    cover = Cover()
    result = writer.run_daily(root, path, DAY, client=InvalidPlanner(), cover_client=cover)
    assert result['ready'] == 0 and len(result['errors']) == 2
    assert not cover.calls
    assert load_daily_intent(root, DAY)['status'] == 'CREATION_FAILED'
    client = Client()
    assert writer.run_daily(root, path, DAY, client=client, cover_client=cover)['ready'] == 2
    assert len(client.calls) == 2 and all('封面策划 JSON' in s for s, _ in client.calls)


def test_ready_package_tampering_never_triggers_silent_replacement(plan):
    root, path, _ = plan
    writer.run_daily(root, path, DAY, client=Client(), cover_client=Cover())
    article = sorted((root / '润色').glob('*.md'))[0]
    article.write_text(article.read_text() + '\n未经终审的新增事实。')
    before = article.read_bytes()
    client = Client()
    result = writer.run_daily(root, path, DAY, client=client, cover_client=Cover())
    assert result['ready'] == 1 and result['errors']
    assert article.read_bytes() == before and not client.calls


def test_changed_plan_never_adds_third_article_to_day(plan):
    root, path, data = plan
    writer.run_daily(root, path, DAY, client=Client(), cover_client=Cover())
    data['articles'][0]['stories'][0]['connection'] = '同日改变案例解释'; rewrite(path, data)
    with pytest.raises(ValueError, match='计划或创作配置已变化'):
        writer.run_daily(root, path, DAY, client=Client(), cover_client=Cover())
    assert len(list((root / '润色').glob('*.md'))) == 2


def test_invalid_review_json_cannot_mark_content_approved(plan):
    root, path, _ = plan
    result = writer.run_daily(root, path, DAY, client=Client([{'pass': 'true', 'issues': []}] * 2), cover_client=Cover())
    assert result['ready'] == 0 and len(result['errors']) == 2
    assert not list((root / '润色').glob('*.md'))


def test_no_import_of_retired_creation_modules():
    source = Path(writer.__file__).read_text()
    assert 'lines.hotspot' not in source and 'lines.nixiu' not in source
    assert 'load_shared_rules' not in source and 'workflow_utils' not in source


def test_lock_rejects_parallel_creation_without_model_calls(plan):
    root, path, _ = plan
    lock = root / '.ordo/writer.lock'
    lock.parent.mkdir(parents=True, exist_ok=True)
    client = Client()
    with lock.open('a') as handle:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        with pytest.raises(writer.WriterBusy):
            writer.run_daily(root, path, DAY, client=client, cover_client=Cover())
    assert not client.calls
    assert not (root / '.ordo/daily_intents').exists()


def test_missing_or_tampered_audit_cannot_resume_approved_checkpoint(plan):
    root, path, _ = plan
    writer.run_daily(root, path, DAY, client=Client(), cover_client=Cover(fail=True))
    audit_path = root / '.ordo/reviews' / DAY / '20990108-wendao-01.json'
    audit = json.loads(audit_path.read_text())
    audit['final_verdict']['pass'] = False
    rewrite(audit_path, audit)
    client = Client()
    result = writer.run_daily(root, path, DAY, client=client, cover_client=Cover())
    assert result['ready'] == 1 and '完整终审记录' in result['errors'][0]
    assert not client.calls


def test_factory_clients_are_lazy_and_owned_client_closed(plan, monkeypatch):
    from unittest.mock import Mock
    root, path, _ = plan
    client, cover = Client(), Cover()
    client._client = Mock()
    text_factory, cover_factory = Mock(return_value=client), Mock(return_value=cover)
    monkeypatch.setattr(writer, 'build_text_client', text_factory)
    monkeypatch.setattr(writer, 'build_cover_client_from_env', cover_factory)
    assert writer.run_daily(root, path, DAY)['ready'] == 2
    text_factory.assert_called_once()
    cover_factory.assert_called_once_with(state_path=root / '.ordo/cover_provider_state.json')
    client._client.close.assert_called_once()
    text_factory.reset_mock(); cover_factory.reset_mock()
    assert writer.run_daily(root, path, DAY)['ready'] == 2
    text_factory.assert_not_called(); cover_factory.assert_not_called()


def test_readonly_environment_check_closes_client_when_cover_config_fails(tmp_path, monkeypatch):
    from unittest.mock import Mock
    client = Mock()
    monkeypatch.setattr(writer, 'build_text_client', lambda: client)
    monkeypatch.setattr(writer, 'build_cover_client_from_env', Mock(side_effect=ValueError('no cover config')))
    root = tmp_path / 'never-created'
    with pytest.raises(ValueError, match='no cover config'):
        writer.check_environment(root)
    client._client.close.assert_called_once()
    assert not root.exists()


def test_model_configuration_is_explicit_and_no_import_side_effect(monkeypatch):
    from unittest.mock import Mock
    names = ['CONTENT_LLM_API_KEY', 'CONTENT_LLM_BASE_URL', 'CONTENT_LLM_MODEL']
    for name in names:
        monkeypatch.delenv(name, raising=False)
    with pytest.raises(ValueError, match='CONTENT_LLM'):
        writer.build_text_client()
    factory = Mock()
    monkeypatch.setattr(writer, 'OpenAICompatibleTextClient', factory)
    for name, value in zip(names, ['secret', 'https://example.invalid/v1', 'offline']):
        monkeypatch.setenv(name, value)
    writer.build_text_client()
    factory.assert_called_once_with(api_key='secret', base_url='https://example.invalid/v1', model='offline')


@pytest.mark.parametrize('article', [
    {}, {'title': 'a', 'body': ''}, {'title': 'a' * 31, 'body': 'text'},
    {'title': 'a\nb', 'body': 'text'}, {'title': 'a', 'body': '---\na: b'},
    {'title': 'a', 'body': '```markdown\ntext\n```'},
])
def test_malformed_article_cannot_reach_review_or_cover(article):
    with pytest.raises(ValueError):
        writer._article_response(json.dumps(article))


def test_only_provided_news_links_may_reach_public_body(plan):
    root, path, _ = plan
    class Uncited(Client):
        def complete_text(self, **kwargs):
            raw = super().complete_text(**kwargs)
            if '只输出终审 JSON' not in kwargs['system_prompt']:
                article = json.loads(raw)
                article['body'] = '没有真实报道的故事。[编造来源](https://made-up.example.org/foo)'
                return json.dumps(article)
            return raw
    cover = Cover()
    result = writer.run_daily(root, path, DAY, client=Uncited(), cover_client=cover)
    assert result['ready'] == 0
    assert all('不在新闻证据' in error for error in result['errors'])
    assert not cover.calls


def test_public_article_can_omit_sources_while_audit_keeps_research(plan, tmp_path):
    root, _, data = plan
    class WithoutPublicSources(Client):
        def complete_text(self, **kwargs):
            raw = super().complete_text(**kwargs)
            if '只输出终审 JSON' not in kwargs['system_prompt']:
                article = json.loads(raw)
                article['body'] = '先讲清要回答的问题，再用一个生活情境帮助理解。'
                return json.dumps(article, ensure_ascii=False)
            return raw
    audit_path = tmp_path / 'review.json'
    article = writer.create_article(
        WithoutPublicSources(),
        writer.article_context(data, data['articles'][0], frozen_topics(root)),
        audit_path=audit_path,
    )
    assert 'http' not in article['body']
    audit = json.loads(audit_path.read_text())
    assert audit['context']['新闻例证'][0]['新闻证据'] == data['articles'][0]['stories'][0]['sources']
    assert audit['final_verdict'] == {'pass': True, 'issues': []}


def test_topics_are_frozen_before_news_without_clients(topics_input, monkeypatch):
    root, incoming, _ = topics_input
    monkeypatch.setattr(writer, 'build_text_client', lambda: pytest.fail('topic freeze called model'))
    monkeypatch.setattr(writer, 'build_cover_client_from_env', lambda **kw: pytest.fail('topic freeze called cover'))
    target = writer.set_topics(root, incoming, DAY)
    assert target == root / '.ordo/topics' / f'{DAY}.json'
    assert target.read_bytes() == incoming.read_bytes()
    assert writer.set_topics(root, incoming, DAY) == target
    assert list(root.rglob('*.json')) == [target]
    incoming.write_text(incoming.read_text() + '\n')
    with pytest.raises(ValueError, match='已冻结'):
        writer.set_topics(root, incoming, DAY)
    assert target.read_bytes() != incoming.read_bytes()


def test_topic_freeze_respects_existing_writer_lock(topics_input):
    root, incoming, _ = topics_input
    lock = root / '.ordo/writer.lock'
    lock.parent.mkdir(parents=True)
    with lock.open('a') as handle:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        with pytest.raises(writer.WriterBusy):
            writer.set_topics(root, incoming, DAY)
    assert not (root / '.ordo/topics' / f'{DAY}.json').exists()


def test_failed_topic_freeze_leaves_no_partial_file(topics_input, monkeypatch):
    import shared.state
    root, incoming, _ = topics_input
    def fail_replace(*args):
        raise OSError('simulated atomic replace failure')
    monkeypatch.setattr(shared.state.os, 'replace', fail_replace)
    with pytest.raises(OSError):
        writer.set_topics(root, incoming, DAY)
    assert not (root / '.ordo/topics' / f'{DAY}.json').exists()


@pytest.mark.parametrize('change', [
    lambda t: t.update(candidates=[]),
    lambda t: t.update(day='2099-01-07'),
    lambda t: t.update(source_sha256='0' * 64),
    lambda t: t.update(topics=t['topics'][:1]),
    lambda t: t['topics'][0].update(stories=[{'title': '先选好的新闻'}]),
    lambda t: t['topics'][0].update(quote='资料没有这句话'),
    lambda t: t['topics'][0].update(point=True),
    lambda t: t['topics'][0].update(section='不存在'),
    lambda t: t['topics'][0].update(thesis=''),
    lambda t: t['topics'][0].update(explanation=''),
    lambda t: t['topics'][0].update(reader_tension=''),
    lambda t: t['topics'][0].update(search_queries=[]),
    lambda t: t['topics'][0].update(search_queries=['']),
])
def test_invalid_or_news_first_topics_never_create_production_files(topics_input, change):
    root, incoming, data = topics_input
    change(data); rewrite(incoming, data)
    with pytest.raises(ValueError):
        writer.set_topics(root, incoming, DAY)
    assert not root.exists()


def test_plan_cannot_choose_or_change_principle_after_research(plan):
    root, path, data = plan
    topic_path = root / '.ordo/topics' / f'{DAY}.json'
    topics = frozen_topics(root)
    topics['topics'][0]['thesis'] = '事后换成另一条道理'
    rewrite(topic_path, topics)
    with pytest.raises(ValueError, match='topics_sha256'):
        writer.validate_plan(path, DAY, root=root)
    topic_path.unlink()
    with pytest.raises(FileNotFoundError):
        writer.validate_plan(path, DAY, root=root)


def test_source_change_invalidates_frozen_topics_and_research(plan):
    root, path, _ = plan
    writer.SOURCE_PATH.write_text(writer.SOURCE_PATH.read_text() + '\n- 新增观点。\n')
    with pytest.raises(ValueError, match='资料库 hash'):
        writer.validate_plan(path, DAY, root=root)


def test_article_context_keeps_fixed_principle_and_specific_case_connection(plan):
    root, _, data = plan
    topics = frozen_topics(root)
    context = writer.article_context(data, data['articles'][0], topics)
    assert context['要讲的道理'] == topics['topics'][0]['thesis']
    assert context['道理的展开'] == topics['topics'][0]['explanation']
    assert context['读者的矛盾'] == topics['topics'][0]['reader_tension']
    assert context['新闻例证'][0]['说明关系'] == data['articles'][0]['stories'][0]['connection']
    assert '故事' not in context and '文章角度' not in context
    # Changing a news example cannot change the already chosen principle.
    data['articles'][0]['stories'][0]['title'] = '另一则事例'
    changed = writer.article_context(data, data['articles'][0], topics)
    assert changed['要讲的道理'] == context['要讲的道理']
    assert changed['新闻例证'] != context['新闻例证']
    assert writer.generation_hash(data).startswith('wendao-2:')


def test_multiple_examples_in_one_article_may_share_a_verified_source(plan):
    from copy import deepcopy
    root, path, data = plan
    story = deepcopy(data['articles'][0]['stories'][0])
    story.update(id='additional-example', title='同一报道中的另一实例', connection='同一报道中的另一个事实说明适用限制')
    data['articles'][0]['stories'].append(story)
    rewrite(path, data)
    assert writer.validate_plan(path, DAY, root=root) == data


def test_research_array_order_cannot_swap_frozen_topic_article_identity(plan):
    root, path, data = plan
    data['articles'].reverse(); rewrite(path, data)
    assert writer.run_daily(root, path, DAY, client=Client(), cover_client=Cover())['ready'] == 2
    for index in (1, 2):
        article = root / '润色' / f'20990108-wendao-{index:02d}.md'
        metadata, _ = parse_frontmatter_document(article.read_text())
        assert metadata['source_point'] == index
        audit = json.loads((root / '.ordo/reviews' / DAY / f'20990108-wendao-{index:02d}.json').read_text())
        assert audit['context']['要讲的道理'] == frozen_topics(root)['topics'][index - 1]['thesis']


def test_news_first_review_failure_never_becomes_ready(plan):
    root, path, _ = plan
    issues = {'pass': False, 'issues': ['全文只教读者查询航班，原定动态校准道理未讲清；新闻成了主旨。']}
    client, cover = Client([issues] * 6), Cover()
    result = writer.run_daily(root, path, DAY, client=client, cover_client=cover)
    assert result['ready'] == 0 and len(result['errors']) == 2
    assert not cover.calls and not list((root / '润色').glob('*.md'))
    assert all('要讲的道理' in json.loads(user) for _, user in client.calls)


def test_rejected_day_blocks_before_validation_or_recreating_deleted_packages(plan, monkeypatch):
    root, path, _ = plan
    writer.run_daily(root, path, DAY, client=Client(), cover_client=Cover())
    for article in (root / '润色').glob('*.md'):
        article.unlink()
    rejection = root / '.ordo/rejections' / f'{DAY}.json'
    rejection.parent.mkdir()
    rejection.write_text('{}')
    before = {p: p.read_bytes() for p in root.rglob('*') if p.is_file()}
    monkeypatch.setattr(writer, 'validate_plan', lambda *a, **kw: pytest.fail('validated rejected day'))
    with pytest.raises(writer.WriterRejected):
        writer.run_daily(root, path, DAY, client=Client(), cover_client=Cover())
    with pytest.raises(writer.WriterRejected):
        writer.set_topics(root, root / 'missing-topics.json', DAY)
    assert {p: p.read_bytes() for p in root.rglob('*') if p.is_file()} == before


@pytest.mark.parametrize('operation', ['freeze', 'run'])
def test_rejection_created_before_lock_acquisition_still_blocks(plan, monkeypatch, operation):
    from contextlib import contextmanager
    root, path, _ = plan
    frozen = root / '.ordo/topics' / f'{DAY}.json'
    before = frozen.read_bytes()
    @contextmanager
    def lock_with_new_rejection(_root):
        rejection = root / '.ordo/rejections' / f'{DAY}.json'
        rejection.parent.mkdir()
        rejection.write_text('{}')
        yield
    monkeypatch.setattr(writer, '_writer_lock', lock_with_new_rejection)
    with pytest.raises(writer.WriterRejected):
        if operation == 'freeze':
            writer.set_topics(root, frozen, DAY)
        else:
            writer.run_daily(root, path, DAY, client=Client(), cover_client=Cover())
    assert frozen.read_bytes() == before
    assert not (root / '.ordo/daily_intents').exists()
    assert not (root / '.ordo/writer').exists()
