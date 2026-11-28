"""Hot-list transport is isolated from credentials, article production and publication."""
from io import BytesIO
import json
from unittest.mock import Mock
from urllib.error import HTTPError, URLError

import pytest

from tools import fetch_redfox_hotspots as redfox


@pytest.fixture
def api(monkeypatch, tmp_path):
    monkeypatch.setattr(redfox.Path, 'home', lambda: tmp_path)
    monkeypatch.setenv('REDFOX_API_KEY', 'private-redfox-key')
    return tmp_path


def response(data, code=2000):
    return BytesIO(json.dumps({'code': code, 'data': data}).encode())


def test_keyword_hotspots_preserve_heat_and_source_without_exposing_key(api, monkeypatch):
    data = {'wbList': [{'title': '小店把失物挂门口', 'hotCount': '3012', 'gmtCreate': '2026-10-28 08:00:00'}]}
    network = Mock(return_value=response(data))
    monkeypatch.setattr(redfox, 'urlopen', network)
    result = redfox.fetch_candidates('2026-10-28', ['小店', '邻居'])
    request = network.call_args.args[0]
    assert request.get_method() == 'POST'
    assert request.full_url == 'https://redfox.hk/story/api/hotSpot/getListByPlatformWithKeyword'
    assert json.loads(request.data) == {
        'keywords': ['小店', '邻居'], 'startDate': '2026-10-22',
        'endDate': '2026-10-29', 'source': 'ordo-scribe-普通人小热点',
    }
    assert request.get_header('X-api-key') == 'private-redfox-key'
    assert result['batches'][0]['data'] == data
    assert 'private-redfox-key' not in json.dumps(result)
    assert '+08:00' in result['fetched_at']


def test_browse_uses_three_platform_lists_instead_of_top10(api, monkeypatch):
    network = Mock(side_effect=[response([]), response([]), response([])])
    monkeypatch.setattr(redfox, 'urlopen', network)
    result = redfox.fetch_candidates('2026-01-02', [])
    assert [batch['query']['platform'] for batch in result['batches']] == [5, 7, 10]
    assert result['start_date'] == '2025-12-27'
    assert result['end_date_exclusive'] == '2026-01-03'
    for call in network.call_args_list:
        request = call.args[0]
        assert request.get_method() == 'GET'
        assert '/hotSpot/getListByPlatform?' in request.full_url
        assert call.kwargs['timeout'] == 60


def test_existing_key_file_is_reused_and_env_takes_priority(api, monkeypatch):
    config = api / '.qoder/apis/redfox.json'
    config.parent.mkdir(parents=True)
    config.write_text('{"api_key":"file-key"}')
    assert redfox.load_api_key() == 'private-redfox-key'
    monkeypatch.delenv('REDFOX_API_KEY')
    assert redfox.load_api_key() == 'file-key'
    config.write_text('[]')
    with pytest.raises(ValueError, match='JSON 对象'):
        redfox.load_api_key()
    config.unlink()
    with pytest.raises(ValueError, match='缺少 REDFOX'):
        redfox.load_api_key()


@pytest.mark.parametrize('reply', [
    {'code': 4001, 'msg': 'private-redfox-key'},
    {'code': 2000, 'data': 'unexpected'},
    {'data': []}, [],
])
def test_bad_business_response_is_never_accepted(api, monkeypatch, reply):
    monkeypatch.setattr(redfox, 'urlopen', Mock(return_value=BytesIO(json.dumps(reply).encode())))
    with pytest.raises((ValueError, RuntimeError)) as error:
        redfox.fetch_candidates('2026-10-28', ['小店'])
    assert 'private-redfox-key' not in str(error.value)


@pytest.mark.parametrize('error', [
    HTTPError('https://redfox.hk', 401, 'private-redfox-key', {}, None),
    URLError('private-redfox-key'), TimeoutError('private-redfox-key'),
])
def test_transport_failure_has_no_retry_or_key_leak(api, monkeypatch, error):
    network = Mock(side_effect=error)
    monkeypatch.setattr(redfox, 'urlopen', network)
    with pytest.raises(RuntimeError) as caught:
        redfox.fetch_candidates('2026-10-28', ['邻居'])
    assert 'private-redfox-key' not in str(caught.value)
    assert network.call_count == 1


def test_cli_reports_failure_without_reading_real_dotenv_or_fallback(api, monkeypatch, capsys):
    import dotenv
    monkeypatch.setattr(dotenv, 'load_dotenv', lambda *a: None)
    network = Mock(side_effect=URLError('private-redfox-key'))
    monkeypatch.setattr(redfox, 'urlopen', network)
    assert redfox.main(['--day', '2026-10-28', '--keyword', '小店']) == 10
    out = capsys.readouterr()
    assert not out.out and '未切换搜索来源' in out.err and 'private-redfox-key' not in out.err
    network.reset_mock()
    assert redfox.main(['--day', '2026-10-28', '--keyword', ' ']) == 10
    assert redfox.main(['--day', '../bad']) == 10
    network.assert_not_called()
