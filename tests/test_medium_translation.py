import json
import os
import time
from io import BytesIO
from pathlib import Path

import pytest
from PIL import Image, ImageCms
from pypdf import PdfWriter

from ordo_scribe import medium
from shared.state import save_state


ARTICLE = {'title': '保留喜欢的事情', 'author': 'Jane Doe', 'body': '这是完整译文。'}


def pdf(path):
    writer = PdfWriter()
    writer.add_blank_page(width=600, height=800)
    with path.open('wb') as f:
        writer.write(f)
    os.utime(path, (time.time() - 300, time.time() - 300))


class Text:
    def __init__(self):
        self.calls = []

    def complete_text(self, *, system_prompt, user_prompt):
        self.calls.append(user_prompt)
        if '独立逐段' in system_prompt:
            return json.dumps({'pass': True, 'issues': []})
        return json.dumps(ARTICLE, ensure_ascii=False)


class Cover:
    def __init__(self, fail=False):
        self.calls = 0
        self.fail = fail

    def generate_cover(self, prompt, target):
        self.calls += 1
        if self.fail:
            raise RuntimeError('cover unavailable')
        target.parent.mkdir(parents=True, exist_ok=True)
        image = Image.effect_noise((320, 136), 70).resize((2538, 1080), Image.Resampling.NEAREST).convert('RGB')
        image.save(target, icc_profile=ImageCms.ImageCmsProfile(ImageCms.createProfile('sRGB')).tobytes())


@pytest.fixture
def setup(tmp_path, monkeypatch):
    pdf(tmp_path / 'new.pdf')
    monkeypatch.setattr(medium, 'extract_pdf', lambda data: 'Jane Doe\nFull source article.')

    def prompt(assets, article, thesis, contract, cover_contract, factory):
        assets.mkdir(parents=True, exist_ok=True)
        return 'draw a scene'

    monkeypatch.setattr(medium.cover_design, 'prepare_prompt', prompt)
    return tmp_path


def test_scan_readonly_stability_symlink_and_duplicates(tmp_path):
    pdf(tmp_path / 'old.PDF')
    (tmp_path / 'copy.pdf').write_bytes((tmp_path / 'old.PDF').read_bytes())
    os.utime(tmp_path / 'copy.pdf', (time.time()-300, time.time()-300))
    (tmp_path / 'link.pdf').symlink_to(tmp_path / 'old.PDF')
    (tmp_path / 'writing.pdf').write_bytes(b'partial')
    before = sorted(tmp_path.iterdir())
    rows = medium.run(tmp_path, scan_only=True)['files']
    assert len(rows) == 2 and rows[0]['sha256'] == rows[1]['sha256']
    assert sorted(tmp_path.iterdir()) == before


def test_existing_draft_preserved(tmp_path):
    pdf(tmp_path / 'old.pdf')
    draft = tmp_path / 'old.zh-CN.md'
    draft.write_text('原稿')
    assert medium.run(tmp_path)['existing_drafts'] == 1
    assert draft.read_text() == '原稿'


def test_package_seal_handoff_and_rerun(setup):
    client, cover = Text(), Cover()
    result = medium.run(setup, client=client, cover_client=cover)
    assert result['sealed'] == 1 and not result['errors']
    path = Path(result['processed'][0])
    package = medium.validate_package(path)
    assert package.auto_publish and '作者：' not in path.read_text()
    handoff = json.loads((setup / '.automation/handoff.json').read_text())
    assert handoff['target_account'] is None
    assert handoff['packages'][0]['package_hash'] == package.package_hash
    assert list(path.parent.parent.glob('.ordo/receipts/scribe/*/*.json'))
    calls = len(client.calls)
    assert medium.run(setup, client=client, cover_client=cover)['sealed'] == 1
    assert len(client.calls) == calls and cover.calls == 1


def test_cover_retry_reuses_approved_translation(setup):
    client = Text()
    result = medium.run(setup, client=client, cover_client=Cover(fail=True))
    assert result['errors'] and result['sealed'] == 0
    calls = len(client.calls)
    assert medium.run(setup, client=client, cover_client=Cover())['sealed'] == 1
    assert len(client.calls) == calls


def test_refused_review_never_seals(setup):
    class Refused(Text):
        def complete_text(self, *, system_prompt, user_prompt):
            if '独立逐段' in system_prompt:
                return '{"pass": false, "issues": ["缺段"]}'
            return super().complete_text(system_prompt=system_prompt, user_prompt=user_prompt)

    cover = Cover()
    for _ in range(3):
        assert medium.run(setup, client=Refused(), cover_client=cover)['errors']
    state = json.loads((setup / '.automation/state.json').read_text())
    assert next(iter(state['files'].values()))['status'] == 'needs_review'
    assert not cover.calls
    assert medium.run(setup, client=Refused(), cover_client=cover)['processed'] == []


def test_changed_config_and_tampered_package_stop(setup, monkeypatch):
    medium.run(setup, client=Text(), cover_client=Cover(fail=True))
    monkeypatch.setenv('CONTENT_LLM_MODEL', 'changed')
    assert '配置' in medium.run(setup, client=Text(), cover_client=Cover())['errors'][0]['error']


def test_tampered_sealed_package_rejected(setup):
    result = medium.run(setup, client=Text(), cover_client=Cover())
    path = Path(result['processed'][0])
    path.write_text(path.read_text() + '\n新增内容')
    with pytest.raises(ValueError):
        medium.run(setup, client=Text(), cover_client=Cover())


def test_author_and_format_validation():
    with pytest.raises(ValueError, match='作者'):
        medium.article_response(json.dumps(ARTICLE), 'Unknown Author')
    with pytest.raises(ValueError):
        medium.article_response('{"error":"缺页"}', '')


def test_pdf_empty_and_encrypted(tmp_path):
    writer = PdfWriter()
    writer.add_blank_page(width=600, height=800)
    buffer = BytesIO()
    writer.write(buffer)
    with pytest.raises(ValueError, match='无可提取文字'):
        medium.extract_pdf(buffer.getvalue())
    writer.encrypt('password')
    buffer = BytesIO()
    writer.write(buffer)
    with pytest.raises(ValueError, match='加密'):
        medium.extract_pdf(buffer.getvalue())


def test_lock_and_corrupt_state(tmp_path):
    with medium.queue_lock(tmp_path):
        with pytest.raises(RuntimeError, match='正在运行'):
            medium.run(tmp_path)
    save_state(tmp_path / '.automation/state.json', {'schema_version': 9})
    with pytest.raises(ValueError, match='状态损坏'):
        medium.run(tmp_path)


def test_explicit_account_route_only_hands_off_drafts(tmp_path):
    route = tmp_path / '.automation/wechat-medium/route.json'
    save_state(route, {'schema_version': 1, 'enabled': True, 'name': '示例公众号', 'app_id': 'new-account', 'mode': 'draft'})
    result = medium.run(tmp_path)
    assert result['delivery_status'] == 'ready_for_wechat_draft'
    handoff = json.loads((tmp_path / '.automation/handoff.json').read_text())
    assert handoff['target_account'] == {'name': '示例公众号', 'app_id': 'new-account', 'mode': 'draft'}
    save_state(route, {'schema_version': 1, 'enabled': True, 'name': '示例公众号', 'app_id': 'new-account', 'mode': 'publish'})
    with pytest.raises(ValueError, match='路由无效'):
        medium.run(tmp_path)


def test_adoption_requires_bound_original_and_visual_evidence(tmp_path):
    import hashlib
    pdf(tmp_path/'old.pdf')
    draft=tmp_path/'old.zh-CN.md';draft.write_text('# 原标题\n\n作者：Jane Doe\n\n已有译文')
    row=medium.inventory(tmp_path)[0];job=tmp_path/'production'/row['sha256']
    source='Jane Doe Full source';job.mkdir(parents=True)
    (job/'source-reviewed.txt').write_text(source)
    manifest={'pdf_sha256':row['sha256'],'reviewer':'Codex','draft_sha256':hashlib.sha256(draft.read_bytes()).hexdigest(),
              'source_text_sha256':hashlib.sha256(source.encode()).hexdigest(),'reviewed_image_sha256':[],
              'visual_notes':'No embedded images; source reviewed','article':ARTICLE,'assets':[]}
    save_state(job/'adoption.json',manifest)
    assert medium.adopted_input(tmp_path,row,job)[1]==ARTICLE
    draft.write_text('changed')
    with pytest.raises(ValueError,match='核对凭据不匹配'):
        medium.adopted_input(tmp_path,row,job)


def test_adoption_is_explicit_and_missing_evidence_never_overwrites(tmp_path):
    pdf(tmp_path/'old.pdf');draft=tmp_path/'old.zh-CN.md';draft.write_text('original')
    medium.run(tmp_path)
    with pytest.raises(ValueError,match='图表核对'):
        medium.run(tmp_path,adopt_existing=True)
    assert draft.read_text()=='original'


def test_first_run_adoption_also_requires_evidence(tmp_path):
    pdf(tmp_path/'old.pdf');draft=tmp_path/'old.zh-CN.md';draft.write_text('original')
    with pytest.raises(ValueError,match='图表核对'):
        medium.run(tmp_path,adopt_existing=True)
    assert draft.read_text()=='original'


def test_review_json_fence_is_parsed_without_weakening_verdict(tmp_path):
    class Fenced(Text):
        def complete_text(self,**kwargs):return '```json\n{"pass": true, "issues": []}\n```'
    assert medium.translate('Jane Doe Full source',tmp_path,Fenced(),initial_article=ARTICLE)==ARTICLE


def test_existing_draft_initial_article_is_reviewed_without_retranslation(tmp_path):
    client=Text()
    result=medium.translate('Jane Doe Full source',tmp_path,client,initial_article=ARTICLE)
    assert result==ARTICLE and len(client.calls)==1
    assert json.loads((tmp_path/'review.json').read_text())['approved'] is True

def test_strip_links_drops_every_url():
    body = ('我写过[爱因斯坦](https://medium.com/p/f4fb4ca651b9)和[达·芬奇](https://x.com/a)，'
            '还看过 https://y.com/z 。\n\n> 引用块保留。')
    cleaned = medium.strip_links(body)
    assert 'http' not in cleaned
    assert '](' not in cleaned
    assert '爱因斯坦' in cleaned and '达·芬奇' in cleaned
    assert '> 引用块保留。' in cleaned


def test_article_response_strips_links():
    raw = json.dumps({'title': '标题', 'author': 'Jane Doe',
                      'body': '见[原文](https://medium.com/p/abc)，另 https://y.com/z 。'}, ensure_ascii=False)
    article = medium.article_response(raw, 'written by Jane Doe')
    assert 'http' not in article['body'] and '原文' in article['body']

def test_strip_promotions_removes_marketing_block():
    body = ('正文第一段。\n\n嗨，我是 Janelle☆\n\n'
            '如果我的文字让你有共鸣，可以请我喝杯咖啡，或者点几下掌声支持我。\n\n'
            '别忘了留言和订阅，第一时间收到我的新文章 ♡\n\n正文最后一段。\n')
    cleaned = medium.strip_promotions(body)
    assert 'Janelle' not in cleaned and '咖啡' not in cleaned and '订阅' not in cleaned
    assert '正文第一段。' in cleaned and '正文最后一段。' in cleaned


def test_strip_promotions_keeps_plain_content():
    body = '只有正常正文。\n\n第二段讨论订阅制商业模式的历史。\n'
    assert medium.strip_promotions(body).count('正文') == 1

def test_strip_references_removes_block_and_keeps_following_text():
    body = '正文一段。\n\n## 参考文献\n\n1. 某书\n2. 某文\n\n结尾段。'
    cleaned = medium.strip_references(body)
    assert '参考文献' not in cleaned and '某书' not in cleaned
    assert '正文一段。' in cleaned and '结尾段。' in cleaned


def test_strip_references_removes_inline_reference_line():
    body = '开头。\n\n参考文献：王五《某书》\n\n结尾。\n'
    cleaned = medium.strip_references(body)
    assert '某书' not in cleaned and '结尾。' in cleaned


def test_filter_substantive_issues_drops_acceptable_notes_only():
    from ordo_scribe.content_gate import filter_substantive_issues

    issues = [
        '第1节“背长长的单词表不一样”，读起来略生硬，但可接受。',
        '第3节，原文未明确“之后”是第二天还是此后——此条不列入，因未实质改变。',
        '作者署名“Nitisha Shankar”未在正文出现，但frontmatter承载，不判缺漏。',
        '第9页推广内容已删除，符合要求。',
        '第2节漏译关键限定条件，不可接受。',
        '第4节漏译整段，需补全。',
    ]
    assert filter_substantive_issues(issues) == [
        '第2节漏译关键限定条件，不可接受。',
        '第4节漏译整段，需补全。',
    ]


def test_review_with_only_acceptable_issues_passes_and_checkpoints(tmp_path):
    class VerboseAccept(Text):
        def complete_text(self, *, system_prompt, user_prompt):
            self.calls.append(user_prompt)
            return json.dumps({
                'pass': False,
                'issues': [
                    '第1段，可接受。',
                    '标题与原文一致，符合要求。',
                    '作者署名由 frontmatter 承载，不判缺漏。',
                ],
            }, ensure_ascii=False)

    client = VerboseAccept()
    result = medium.translate('Jane Doe Full source', tmp_path, client, initial_article=ARTICLE)
    assert result == ARTICLE
    assert len(client.calls) == 1
    audit = json.loads((tmp_path / 'review.json').read_text())
    assert audit['approved'] is True
    assert audit['issues'] == []
    assert audit['events'][-1]['response'] == {'pass': True, 'issues': []}
    assert medium.translate('Jane Doe Full source', tmp_path, client) == ARTICLE
    assert len(client.calls) == 1


def test_extract_pdf_normalizes_ligatures_and_garbled_runs(monkeypatch):
    import pypdf

    class FakePage:
        def extract_text(self, extraction_mode='layout'):
            return (
                'Here are \x0cÆve \x0câashcards o\x0càicially.\n'
                'Dr. Patricia Schmidt\r¨, researcher.\n'
                '"\r¨\rÉ\r˚\r¸\rÌ \r¨\r˝\r˛, \rˇ\r—\rÑ\rÒ\rÓ\r—\rÔ\rÒ"'
            )

    class FakeReader:
        is_encrypted = False
        pages = [FakePage()]

    monkeypatch.setattr(pypdf, 'PdfReader', lambda _: FakeReader())
    extracted = medium.extract_pdf(b'%PDF-1.4 fake')
    assert 'five flashcards officially.' in extracted
    assert 'Dr. Patricia Schmidt¨, researcher.' in extracted
    assert '"[此处外文原句因PDF内嵌字体缺失无法直接提取]"' in extracted
    assert '\r' not in extracted and '\x0c' not in extracted


def test_pipeline_check_and_idle_skip(setup, monkeypatch):
    from tools import run_medium_pipeline as pipe

    result = medium.run(setup, client=Text(), cover_client=Cover())
    assert result['sealed'] == 1
    auto = setup / '.automation'
    sha = next(iter(json.loads((auto / 'state.json').read_text())['files']))
    aid = f'medium-{sha}'
    save_state(auto / 'wechat-medium/route.json', {
        'schema_version': 1, 'enabled': True, 'name': '示例公众号', 'app_id': 'app', 'mode': 'draft',
    })
    save_state(auto / 'wechat-medium/publish-state.json', {
        'schema_version': 1, 'articles': {aid: {'status': 'verified'}},
    })
    save_state(auto / 'medium-platforms.json', {
        'schema_version': 1,
        'articles': {f'{aid}|{p}': {'status': 'verified'} for p in pipe.PLATFORMS},
    })

    # --check generates STATUS.md and last-run-summary.json without invoking APIs
    assert pipe.main(['--inbox', str(setup), '--publish-repo', str(setup / 'no-pub'), '--check']) == 0
    summary = json.loads((auto / 'last-run-summary.json').read_text())
    assert summary['sealed_packages'] == 1
    assert summary['needs_translation'] is False
    assert summary['needs_wechat'] is False
    assert summary['counts']['wechat']['verified'] == 1
    assert '保留喜欢的事情' in (auto / 'STATUS.md').read_text()

    # Normal run skips idle steps with zero model/publish subprocess invocations
    called = []
    monkeypatch.setattr(pipe, '_run_subprocess', lambda *a, **kw: (called.append(a) or (0, {}, '')))
    idle_summary = pipe.run_pipeline(setup, publish_repo=setup / 'no-pub')
    assert called == []
    assert idle_summary['steps']['translation']['action'] == 'skipped_idle'
    assert idle_summary['steps']['wechat']['action'] == 'skipped_unconfigured'

    # Brand-new PDF triggers a bounded wait for the 120s stability window
    fresh = setup / 'fresh.pdf'
    fresh.write_bytes((setup / 'new.pdf').read_bytes())
    slept = []
    monkeypatch.setattr(pipe.time, 'sleep', lambda s: slept.append(s))
    waited = pipe._wait_for_stabilizing_pdfs(setup, stable_seconds=120)
    assert waited > 0 and slept and slept[0] <= 122.0
