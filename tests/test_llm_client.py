"""shared/llm.py 客户端行为测试（OpenAICompatibleTextClient，mock openai SDK）。

覆盖此前 39% 缺口中的网络边界：无冗余请求、拒绝响应、网关白名单错误、
JSON 对象/数组契约、base_url 归一化、MAX_TOKENS 透传。不触达任何真实网络。
"""
from __future__ import annotations

import sys
import types

import pytest

from shared.llm import OpenAICompatibleTextClient


class _FakeModerations:
    def __init__(self, *, raise_error=True):
        self._raise = raise_error
        self.calls = 0

    def create(self, **kwargs):
        self.calls += 1
        if self._raise:
            raise RuntimeError("moderations not supported")
        return types.SimpleNamespace(results=[]),


class _FakeMessage:
    def __init__(self, content, refusal=None):
        self.content = content
        self.refusal = refusal


class _FakeChoice:
    def __init__(self, message):
        self.message = message


class _FakeCompletions:
    def __init__(self, response=None, error=None):
        self._response = response
        self._error = error

    def create(self, **kwargs):
        if self._error is not None:
            raise self._error
        return self._response


class _FakeChat:
    def __init__(self, completions):
        self.completions = completions


class _FakeOpenAI:
    """记录构造参数，暴露 moderations + chat.completions 假对象。"""
    def __init__(self, *, completions, moderations=None, **kwargs):
        self.init_kwargs = kwargs
        self.moderations = moderations or _FakeModerations()
        self.chat = _FakeChat(completions)


def _install_fake(monkeypatch, completions, moderations=None):
    fake_module = types.ModuleType("openai")
    fake_module.OpenAI = lambda **kwargs: _FakeOpenAI(completions=completions, moderations=moderations, **kwargs)
    monkeypatch.setitem(sys.modules, "openai", fake_module)


def _client(monkeypatch, completions, moderations=None, **env):
    _install_fake(monkeypatch, completions, moderations)
    env.setdefault("CONTENT_LLM_USER_AGENT", "-")
    for key, value in env.items():
        monkeypatch.setenv(key, value)
    return OpenAICompatibleTextClient(api_key="k", base_url="http://llm.test", model="m")


def _response(content="## 标题\n正文", refusal=None):
    return types.SimpleNamespace(choices=[_FakeChoice(_FakeMessage(content, refusal))])


def test_complete_text_makes_no_unused_moderation_request(monkeypatch):
    client = _client(monkeypatch, _FakeCompletions(response=_response("结果文本")))
    assert client.complete_text(system_prompt="s", user_prompt="u") == "结果文本"
    assert client._client.moderations.calls == 0


def test_thinking_is_explicit_and_truncation_is_not_empty_success(monkeypatch):
    calls=[]
    response=_response('{"pass":true,"issues":[]}')
    class Recording:
        def create(self,**kwargs):
            calls.append(kwargs)
            return response
    _install_fake(monkeypatch,Recording())
    client=OpenAICompatibleTextClient(api_key='k',base_url='http://llm.test',model='m',thinking='disabled')
    assert client.complete_text(system_prompt='s',user_prompt='u')
    assert calls[-1]['extra_body']=={'thinking':{'type':'disabled'}}
    default=OpenAICompatibleTextClient(api_key='k',base_url='http://llm.test',model='m')
    default.complete_text(system_prompt='s',user_prompt='u')
    assert 'extra_body' not in calls[-1]
    response.choices[0].finish_reason='length'
    response.choices[0].message.content=''
    with pytest.raises(RuntimeError,match='token 上限'):
        client.complete_text(system_prompt='s',user_prompt='u')
    with pytest.raises(ValueError,match='thinking'):
        OpenAICompatibleTextClient(api_key='k',base_url='http://llm.test',model='m',thinking='invalid')


def test_complete_text_refusal_raises(monkeypatch):
    client = _client(monkeypatch, _FakeCompletions(response=_response(refusal="内容违规")))
    with pytest.raises(RuntimeError, match="拒绝"):
        client.complete_text(system_prompt="s", user_prompt="u")


def test_complete_text_blocked_gateway_error_raises_hint(monkeypatch):
    error = RuntimeError("Error code: 403 - blocked by gateway")
    client = _client(monkeypatch, _FakeCompletions(error=error))
    with pytest.raises(RuntimeError, match="白名单"):
        client.complete_text(system_prompt="s", user_prompt="u")


def test_complete_text_other_errors_propagate(monkeypatch):
    client = _client(monkeypatch, _FakeCompletions(error=ConnectionError("reset")))
    with pytest.raises(ConnectionError):
        client.complete_text(system_prompt="s", user_prompt="u")


def test_base_url_normalized_to_v1(monkeypatch):
    _install_fake(monkeypatch, _FakeCompletions(response=_response()))
    client = OpenAICompatibleTextClient(api_key="k", base_url="http://llm.test", model="m")
    assert client._client.init_kwargs["base_url"] == "http://llm.test/v1"


def test_max_tokens_env_passed_through(monkeypatch):
    captured = {}

    class _CaptureCompletions:
        def create(self, **kwargs):
            captured.update(kwargs)
            return _response()

    client = _client(monkeypatch, _CaptureCompletions(), CONTENT_LLM_MAX_TOKENS="2048")
    client.complete_text(system_prompt="s", user_prompt="u")
    assert captured["max_tokens"] == 2048
    assert captured["temperature"] == 0.3
    assert captured["user"] == "ordo-scribe-pipeline"


def test_complete_json_object_ok(monkeypatch):
    client = _client(monkeypatch, _FakeCompletions(response=_response('{"a": 1}')))
    assert client.complete_json(system_prompt="s", user_prompt="u") == {"a": 1}


def test_complete_json_non_object_raises(monkeypatch):
    client = _client(monkeypatch, _FakeCompletions(response=_response("[1, 2]")))
    with pytest.raises(ValueError, match="JSON 对象"):
        client.complete_json(system_prompt="s", user_prompt="u")


def test_complete_json_array_wrapped_field(monkeypatch):
    client = _client(monkeypatch, _FakeCompletions(response=_response('{"items": [{"x": 1}]}')))
    assert client.complete_json_array(system_prompt="s", user_prompt="u") == [{"x": 1}]


def test_complete_json_array_object_without_array_field_raises(monkeypatch):
    client = _client(monkeypatch, _FakeCompletions(response=_response('{"a": 1}')))
    with pytest.raises(ValueError, match="未包含可识别的数组字段"):
        client.complete_json_array(system_prompt="s", user_prompt="u")


def test_complete_json_array_scalar_raises(monkeypatch):
    client = _client(monkeypatch, _FakeCompletions(response=_response("123")))
    with pytest.raises(ValueError, match="JSON 数组"):
        client.complete_json_array(system_prompt="s", user_prompt="u")


def test_missing_openai_package_raises_runtime_error(monkeypatch):
    import builtins
    real_import = builtins.__import__

    def fake_import(name, *args, **kwargs):
        if name == "openai":
            raise ImportError("No module named 'openai'")
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", fake_import)
    with pytest.raises(RuntimeError, match="请先安装 openai"):
        OpenAICompatibleTextClient(api_key="k", base_url="http://x", model="m")
