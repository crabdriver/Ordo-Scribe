"""离线协议回归：真实 Publish 回执函数/Guard 解析器，只读源码、只写 tmp_path。"""
import importlib
import importlib.util
import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from ordo_scribe import delivery as scribe

PUBLISH = Path(__file__).resolve().parents[2] / 'ordo-publish'


@pytest.fixture
def consumers(monkeypatch):
    if not (PUBLISH / 'ordo_engine/delivery.py').is_file():
        pytest.skip('跨仓回归需要在同级目录检出 ordo-publish')
    # 直接加载无副作用的回执模块；不导入发布引擎或调用任何平台。
    spec = importlib.util.spec_from_file_location('offline_publish_receipts', PUBLISH/'ordo_engine/delivery.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    monkeypatch.syspath_prepend(str(PUBLISH))
    guard = importlib.import_module('publication_guard.intent')
    return module, guard


def _verify(publisher, root, day, article_id):
    publisher.write_publish_receipt(
        root, day, article_id=article_id, title=article_id, package_hash='sealed-hash',
        remote_draft_id='offline-evidence', body_fingerprint='body-hash',
        evidence={'media_id':'offline-evidence','title':article_id,'body_fingerprint':'body-hash'},
    )


@pytest.mark.parametrize('generation_contract', ['legacy-digest', 'v2:business-digest'])
def test_scribe_publish_guard_share_contract(tmp_path, monkeypatch, consumers, generation_contract):
    publisher, guard = consumers
    day='2099-01-01'
    def package(path):
        path=Path(path)
        return SimpleNamespace(article_id=path.stem, title=path.stem, package_hash='sealed-hash', article_path=path,
            wechat_html=path.with_suffix('.html'), preview=path.with_suffix('.preview.html'), cover=path.with_suffix('.png'))
    monkeypatch.setattr(scribe, 'validate_package', package)
    article=tmp_path/'20990101-a.md';article.write_text('boundary-validated package')
    receipt=scribe.register_sealed_article(tmp_path, article, generation_contract_hash=generation_contract)
    assert json.loads(receipt.read_text())['generation_contract_hash']==generation_contract
    _verify(publisher,tmp_path,day,article.stem)
    assert scribe.load_daily_intent(tmp_path,day)['status']=='WECHAT_DRAFT_VERIFIED'

    second=tmp_path/'20990101-b.md';second.write_text('another boundary-validated package')
    scribe.register_sealed_article(tmp_path,second,generation_contract_hash=generation_contract)
    reopened=scribe.load_daily_intent(tmp_path,day)
    assert reopened['status']=='PACKAGE_SEALED'
    assert reopened['verified_article_ids']==[article.stem]
    assert reopened['min_verified_articles']==2
    _verify(publisher,tmp_path,day,second.stem)
    scribe.update_daily_intent(tmp_path,day,scribe.DeliveryStatus.INPUT_BLOCKED,failure_reason='late failure')

    cfg=SimpleNamespace(daily_intent_dir=tmp_path/'.ordo/daily_intents')
    intent,error=guard.load_daily_delivery_intent(cfg,day)
    assert not error
    assert intent.status=='WECHAT_DRAFT_VERIFIED'
    assert set(intent.article_ids)=={article.stem,second.stem}==set(intent.verified_article_ids)
    assert scribe.load_daily_intent(tmp_path,day)['failure_reason']==''
    for path in (tmp_path/'.ordo/receipts').rglob('*.json'):
        raw=json.loads(path.read_text())
        assert raw['schema_version']==1 and raw['date']==day
        assert raw['package_hash']=='sealed-hash'


def test_publish_rejects_unregistered_article_without_writes(tmp_path, consumers):
    publisher,_=consumers
    scribe.start_daily_intent(tmp_path,'2099-01-01',candidate_titles=[])
    before=scribe.daily_intent_path(tmp_path,'2099-01-01').read_bytes()
    with pytest.raises(ValueError,match='不属于当日'):
        _verify(publisher,tmp_path,'2099-01-01','unregistered')
    assert scribe.daily_intent_path(tmp_path,'2099-01-01').read_bytes()==before
    assert not (tmp_path/'.ordo/receipts').exists()


def test_planned_two_articles_cannot_complete_after_first_ready_package(tmp_path, monkeypatch, consumers):
    publisher, _ = consumers
    day = '2099-01-01'
    scribe.start_daily_intent(tmp_path, day, candidate_titles=[], min_verified_articles=2)

    def package(path):
        path = Path(path)
        return SimpleNamespace(
            article_id=path.stem, title=path.stem, package_hash='sealed-hash', article_path=path,
            wechat_html=path.with_suffix('.html'), preview=path.with_suffix('.preview.html'),
            cover=path.with_suffix('.png'),
        )

    monkeypatch.setattr(scribe, 'validate_package', package)
    first = tmp_path / '20990101-first.md'
    first.write_text('boundary-validated package')
    scribe.register_sealed_article(tmp_path, first, generation_contract_hash='new-contract')
    _verify(publisher, tmp_path, day, first.stem)

    partial = scribe.load_daily_intent(tmp_path, day)
    assert partial['min_verified_articles'] == 2
    assert partial['verified_article_ids'] == [first.stem]
    assert partial['status'] != 'WECHAT_DRAFT_VERIFIED'

    second = tmp_path / '20990101-second.md'
    second.write_text('second boundary-validated package')
    scribe.register_sealed_article(tmp_path, second, generation_contract_hash='new-contract')
    pending = scribe.load_daily_intent(tmp_path, day)
    assert pending['min_verified_articles'] == 2
    assert pending['verified_article_ids'] == [first.stem]
    assert pending['status'] != 'WECHAT_DRAFT_VERIFIED'

    _verify(publisher, tmp_path, day, second.stem)
    complete = scribe.load_daily_intent(tmp_path, day)
    assert complete['min_verified_articles'] == 2
    assert set(complete['verified_article_ids']) == {first.stem, second.stem}
    assert complete['status'] == 'WECHAT_DRAFT_VERIFIED'


def test_guard_rejects_changed_schema(tmp_path,consumers):
    _,guard=consumers
    path=scribe.start_daily_intent(tmp_path,'2099-01-01',candidate_titles=[])
    payload=json.loads(path.read_text());payload['schema_version']=999;path.write_text(json.dumps(payload))
    intent,error=guard.load_daily_delivery_intent(SimpleNamespace(daily_intent_dir=path.parent),'2099-01-01')
    assert intent is None and 'schema_version' in error
