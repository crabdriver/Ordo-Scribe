"""Daily CLI checks are read-only; failures are visible and never publish."""
import json
import os
from unittest.mock import Mock
import pytest
from ordo_scribe import writer
from ordo_scribe.delivery import load_daily_intent, start_daily_intent
from tools import run_harness_daily as daily

DAY = '2099-01-08'

@pytest.fixture
def runtime(tmp_path, monkeypatch):
    import dotenv
    monkeypatch.setattr(dotenv, 'load_dotenv', lambda *a: None)
    check, validate = Mock(), Mock(return_value={})
    generate = Mock(return_value={'day': DAY, 'ready': 2, 'expected': 2, 'errors': [], 'articles': []})
    monkeypatch.setattr(writer, 'check_environment', check)
    monkeypatch.setattr(writer, 'validate_plan', validate)
    monkeypatch.setattr(writer, 'run_daily', generate)
    root = tmp_path / 'production'
    return root, ['--root', str(root), '--day', DAY], check, validate, generate

def test_check_never_generates_or_writes(runtime, capsys):
    root, args, check, validate, generate = runtime
    assert daily.main([*args, '--check']) == 0
    check.assert_called_once_with(root)
    validate.assert_called_once_with(root / '.ordo/plans' / f'{DAY}.json', DAY, root=root)
    generate.assert_not_called()
    assert not root.exists()
    assert json.loads(capsys.readouterr().out)['api_requests'] == 0

def test_failed_check_never_creates_state(runtime):
    root, args, check, _, generate = runtime
    check.side_effect = RuntimeError('missing cover config')
    assert daily.main([*args, '--check']) == 10
    assert not root.exists()
    generate.assert_not_called()

def test_explicit_plan_is_used_and_success_requires_two(runtime, tmp_path):
    root, args, _, _, generate = runtime
    plan = tmp_path / 'chosen.json'
    assert daily.main([*args, '--plan', str(plan)]) == 0
    generate.assert_called_once_with(root, plan, DAY)
    generate.return_value.update(ready=1)
    assert daily.main(args) == 11

def test_unhandled_failure_is_visible_and_redacts_secrets(runtime, monkeypatch, capsys):
    root, args, _, _, generate = runtime
    monkeypatch.setenv('CONTENT_LLM_API_KEY', 'private-key-never-log')
    generate.side_effect = RuntimeError('request failed private-key-never-log')
    assert daily.main(args) == 10
    intent = load_daily_intent(root, DAY)
    assert intent['status'] == 'INPUT_BLOCKED' and intent['min_verified_articles'] == 2
    assert 'private-key-never-log' not in intent['failure_reason']
    assert '<redacted>' in capsys.readouterr().err
    generate.assert_called_once()

def test_busy_does_not_mutate_intent(runtime):
    root, args, _, _, generate = runtime
    generate.side_effect = writer.WriterBusy('occupied')
    assert daily.main(args) == 30
    assert not root.exists()

def test_verified_day_does_not_regress_on_failure(runtime):
    root, args, _, _, generate = runtime
    start_daily_intent(root, DAY, candidate_titles=[], min_verified_articles=2)
    path = root / '.ordo/daily_intents' / f'{DAY}.json'
    intent = json.loads(path.read_text())
    intent.update(status='WECHAT_DRAFT_VERIFIED', article_ids=['a', 'b'], verified_article_ids=['a', 'b'])
    path.write_text(json.dumps(intent))
    generate.side_effect = ValueError('plan invalid')
    assert daily.main(args) == 10
    assert load_daily_intent(root, DAY)['status'] == 'WECHAT_DRAFT_VERIFIED'

def test_invalid_day_never_writes_path(runtime):
    root, args, *_ = runtime
    with pytest.raises(SystemExit) as error:
        daily.main([*args, '--day', '../escape'])
    assert error.value.code == 2 and not root.exists()

def test_real_sdk_accepts_bracketed_ipv6_without_disabling_proxy(monkeypatch):
    from shared.llm import OpenAICompatibleTextClient
    monkeypatch.setenv('NO_PROXY', 'localhost,127.0.0.1,::1,[::1],[2001:db8::1]')
    monkeypatch.setenv('no_proxy', '[::1],example.test')
    monkeypatch.setenv('HTTPS_PROXY', 'http://127.0.0.1:7890')
    client = OpenAICompatibleTextClient(api_key='offline-dummy', base_url='https://api.deepseek.com', model='offline')
    try:
        assert os.environ['NO_PROXY'] == 'localhost,127.0.0.1,::1,::1,2001:db8::1'
        assert os.environ['no_proxy'] == '::1,example.test'
        assert os.environ['HTTPS_PROXY'] == 'http://127.0.0.1:7890'
    finally:
        client._client.close()


def test_set_topics_does_not_validate_plan_or_require_clients(runtime, monkeypatch, tmp_path):
    root, args, check, validate, generate = runtime
    incoming = tmp_path / 'topics.json'
    target = root / '.ordo/topics' / f'{DAY}.json'
    freeze = Mock(return_value=target)
    monkeypatch.setattr(writer, 'set_topics', freeze)
    assert daily.main([*args, '--set-topics', str(incoming)]) == 0
    freeze.assert_called_once_with(root, incoming, DAY)
    check.assert_not_called(); validate.assert_not_called(); generate.assert_not_called()


@pytest.mark.parametrize('mode', ['run', 'set-topics', 'check'])
def test_rejected_day_never_rewrites_old_intent(runtime, mode):
    root, args, check, validate, generate = runtime
    rejection = root / '.ordo/rejections' / f'{DAY}.json'
    rejection.parent.mkdir(parents=True)
    rejection.write_text('{}')
    intent = root / '.ordo/daily_intents' / f'{DAY}.json'
    intent.parent.mkdir()
    intent.write_text('{"preserve":"external submission evidence"}')
    before = {p: p.read_bytes() for p in root.rglob('*') if p.is_file()}
    extra = ['--set-topics', str(root / 'missing.json')] if mode == 'set-topics' else (['--check'] if mode == 'check' else [])
    assert daily.main([*args, *extra]) == 31
    check.assert_not_called(); validate.assert_not_called(); generate.assert_not_called()
    assert {p: p.read_bytes() for p in root.rglob('*') if p.is_file()} == before


def test_rejection_during_plan_failure_cannot_recreate_daily_intent(runtime):
    root, args, _, _, generate = runtime
    rejection = root / '.ordo/rejections' / f'{DAY}.json'
    def reject_then_fail(*_args):
        rejection.parent.mkdir(parents=True)
        rejection.write_text('{"reason":"用户否定当天内容"}')
        raise ValueError('plan validation failed')
    generate.side_effect = reject_then_fail
    assert daily.main(args) == 31
    assert json.loads(rejection.read_text()) == {'reason': '用户否定当天内容'}
    assert not (root / '.ordo/daily_intents').exists()


def test_bad_topics_do_not_create_daily_intent(runtime, monkeypatch):
    root, args, _, _, generate = runtime
    monkeypatch.setattr(writer, 'set_topics', Mock(side_effect=ValueError('invalid topics')))
    assert daily.main([*args, '--set-topics', str(root / 'incoming.json')]) == 10
    assert not root.exists()
    generate.assert_not_called()


@pytest.mark.parametrize('extra', [['--check'], ['--plan', 'research.json']])
def test_freezing_topics_cannot_be_combined_with_later_research_modes(runtime, extra):
    root, args, *_ = runtime
    with pytest.raises(SystemExit) as exc:
        daily.main([*args, '--set-topics', 'topics.json', *extra])
    assert exc.value.code == 2 and not root.exists()
