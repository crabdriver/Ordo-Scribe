"""封面多渠道故障转移（cover_generation.py）。

- YouMind 额度识别：HTTP 402（额度错误码）/ 429 → CoverProviderError(quota=True)
- YouMind 正常链路：createChat 断连 → listChats 找回 → getChat 轮询完成
  → listMessages 取 generate_image 块的 original_image_urls → 下载 → normalize
- FallbackCoverClient：主渠道额度耗尽 → 自动切备用渠道；状态持久化
  exhausted_until，到期前跳过该渠道；全部额度耗尽 → quota 错误且消息含
  insufficient_quota；非额度失败同样穿透到下一渠道
"""
from __future__ import annotations

import io
import json
import threading
import urllib.error
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from shared import cover_generation
from shared.cover_generation import (
    CoverProviderError,
    CoverProviderStateError,
    FallbackCoverClient,
    YouMindCoverClient,
    _youmind_download,
    is_quota_error_text,
)


def _http_error(code: int, body: str = "") -> urllib.error.HTTPError:
    return urllib.error.HTTPError(
        "https://youmind.com/openapi/v1/x",
        code,
        "err",
        hdrs=None,
        fp=io.BytesIO(body.encode("utf-8")),
    )


def _no_sleep(_seconds: float) -> None:
    return None


# ── is_quota_error_text ───────────────────────────────────────


@pytest.mark.parametrize("text", [
    "Error code: 429 - insufficient_quota",
    "InsufficientCreditsException",
    "Quota Exceeded Exception",
    "daily-limit-exceeded",
    "余额不足，请充值",
    "额度已耗尽",
])
def test_quota_text_detected(text):
    assert is_quota_error_text(text) is True


def test_non_quota_text_not_detected():
    assert is_quota_error_text("connection reset by peer") is False


# ── YouMind 额度识别 ──────────────────────────────────────────


@pytest.mark.parametrize("code,body", [
    (402, '{"code":"InsufficientCreditsException"}'),
    (402, '{"code":"QuotaExceededException"}'),
    (429, "rate limit"),
])
def test_youmind_quota_http_errors_raise_quota(tmp_path, code, body):
    def post_json(url, headers, payload):
        raise _http_error(code, body)

    client = YouMindCoverClient(
        api_key="key", post_json=post_json, download=lambda url: b"png", sleep=_no_sleep
    )
    with pytest.raises(CoverProviderError) as exc_info:
        client.generate_cover("prompt", tmp_path / "cover.png")
    assert exc_info.value.provider == "youmind"
    assert exc_info.value.quota is True


def test_youmind_hard_http_error_not_quota(tmp_path):
    def post_json(url, headers, payload):
        raise _http_error(500, "internal error")

    client = YouMindCoverClient(
        api_key="key", post_json=post_json, download=lambda url: b"png", sleep=_no_sleep
    )
    with pytest.raises(CoverProviderError) as exc_info:
        client.generate_cover("prompt", tmp_path / "cover.png")
    assert exc_info.value.quota is False


def test_youmind_read_api_retries_transport_but_createchat_does_not():
    calls = []

    def post_json(url, headers, payload):
        api = url.rsplit("/", 1)[-1]
        calls.append(api)
        if api == "getDefaultBoard" and calls.count(api) < 3:
            raise urllib.error.URLError("SSL EOF")
        if api == "createChat":
            raise urllib.error.URLError("connection dropped")
        return {"id": "board-1"}

    client = YouMindCoverClient(
        api_key="key",
        post_json=post_json,
        download=lambda url: b"png",
        sleep=_no_sleep,
    )

    assert client._api("getDefaultBoard", {}) == {"id": "board-1"}
    assert calls.count("getDefaultBoard") == 3
    with pytest.raises(urllib.error.URLError):
        client._api("createChat", {})
    assert calls.count("createChat") == 1


def test_youmind_image_download_retries_incomplete_read(monkeypatch):
    calls = 0

    class Response:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def read(self):
            if calls < 3:
                raise cover_generation._IncompleteRead(b"partial", 100)
            return b"complete-image"

    class Opener:
        def open(self, request, timeout):
            nonlocal calls
            calls += 1
            return Response()

    monkeypatch.setattr(cover_generation.urllib.request, "build_opener", lambda *args: Opener())
    monkeypatch.setattr(cover_generation.time, "sleep", _no_sleep)

    assert _youmind_download("http://127.0.0.1:7890", 10, "https://cdn.test/a.png") == b"complete-image"
    assert calls == 3


# ── YouMind 正常链路（createChat 断连 → listChats 找回）────────


def test_youmind_happy_path_recovers_from_createchat_drop(tmp_path):
    calls = []

    def post_json(url, headers, payload):
        calls.append((url, payload))
        api = url.rsplit("/", 1)[-1]
        if api == "getDefaultBoard":
            return {"id": "board-1"}
        if api == "createChat":
            # 网关 ~60s 断连，后台继续生成
            raise urllib.error.URLError("Remote end closed connection")
        if api == "listChats":
            list_calls = sum(
                1 for called_url, _ in calls
                if called_url.rsplit("/", 1)[-1] == "listChats"
            )
            if list_calls == 1:
                return {"data": [{"id": "old-chat"}]}
            return {"data": [{
                "id": "chat-1",
                "boardId": "board-1",
                "status": "running",
                "createdAt": datetime.now(timezone.utc).isoformat(),
                "title": "x",
            }]}
        if api == "getChat":
            return {"id": "chat-1", "status": "completed"}
        if api == "listMessages":
            return {
                "messages": [
                    {
                        "role": "assistant",
                        "blocks": [
                            {
                                "toolName": "generate_image",
                                "status": "success",
                                "toolResult": {
                                    "original_image_urls": ["https://cdn.gooo.ai/orig.png"],
                                    "image_urls": ["https://cdn.gooo.ai/small.jpg"],
                                },
                            }
                        ],
                    }
                ]
            }
        raise AssertionError(f"unexpected api: {api}")

    downloaded = []
    normalized = []

    def download(url):
        downloaded.append(url)
        return b"png-bytes"

    def normalize(source, target):
        normalized.append(source.read_bytes())
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(b"normalized")

    client = YouMindCoverClient(
        api_key="key",
        post_json=post_json,
        download=download,
        sleep=_no_sleep,
        normalize=normalize,
    )
    target = tmp_path / "assets" / "a" / "cover.png"
    result = client.generate_cover("a 21:9 cover", target)

    assert result == target
    apis = [url.rsplit("/", 1)[-1] for url, _ in calls]
    assert apis == [
        "getDefaultBoard", "listChats", "createChat", "listChats",
        "getChat", "listMessages",
    ]
    # createChat 带上了强制生图工具
    assert calls[2][1]["tools"] == {"imageGenerate": {"useTool": "required"}}
    # 优先用原图而非压缩图
    assert downloaded == ["https://cdn.gooo.ai/orig.png"]
    assert normalized == [b"png-bytes"]
    assert target.read_bytes() == b"normalized"


def test_youmind_falls_back_to_compressed_image_url(tmp_path):
    def post_json(url, headers, payload):
        api = url.rsplit("/", 1)[-1]
        if api == "getDefaultBoard":
            return {"id": "board-1"}
        if api == "listChats":
            return {"data": []}
        if api == "createChat":
            return {"id": "chat-1"}
        if api == "getChat":
            return {"status": "completed"}
        if api == "listMessages":
            return {
                "messages": [
                    {
                        "role": "assistant",
                        "blocks": [
                            {
                                "toolName": "generateImage",
                                "status": "success",
                                "toolResult": {"image_urls": ["https://cdn.gooo.ai/small.jpg"]},
                            }
                        ],
                    }
                ]
            }
        raise AssertionError(api)

    downloaded = []
    client = YouMindCoverClient(
        api_key="key",
        post_json=post_json,
        download=lambda url: downloaded.append(url) or b"png",
        sleep=_no_sleep,
        normalize=lambda source, target: target.write_bytes(b"x"),
    )
    client.generate_cover("p", tmp_path / "cover.png")
    assert downloaded == ["https://cdn.gooo.ai/small.jpg"]


def test_youmind_errored_chat_raises_non_quota(tmp_path):
    def post_json(url, headers, payload):
        api = url.rsplit("/", 1)[-1]
        if api == "getDefaultBoard":
            return {"id": "board-1"}
        if api == "listChats":
            return {"data": []}
        if api == "createChat":
            return {"id": "chat-1"}
        if api == "getChat":
            return {"status": "errored"}
        raise AssertionError(api)

    client = YouMindCoverClient(
        api_key="key", post_json=post_json, download=lambda url: b"png", sleep=_no_sleep
    )
    with pytest.raises(CoverProviderError) as exc_info:
        client.generate_cover("p", tmp_path / "cover.png")
    assert exc_info.value.quota is False


# ── FallbackCoverClient ───────────────────────────────────────


class _Boom:
    def __init__(self, *, provider, quota):
        self.provider = provider
        self.quota = quota
        self.calls = 0

    def generate_cover(self, prompt, target):
        self.calls += 1
        raise CoverProviderError(
            f"{self.provider} failed", provider=self.provider, quota=self.quota
        )


class _OK:
    def __init__(self, marker=b"ok"):
        self.calls = 0
        self.marker = marker

    def generate_cover(self, prompt, target):
        self.calls += 1
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(self.marker)
        return target


def test_fallback_quota_primary_switches_and_persists(tmp_path):
    listenhub = _Boom(provider="listenhub", quota=True)
    youmind = _OK(marker=b"youmind-cover")
    state_path = tmp_path / "state.json"
    client = FallbackCoverClient([("listenhub", listenhub), ("youmind", youmind)], state_path)

    target = tmp_path / "cover.png"
    result = client.generate_cover("p", target)

    assert result == target
    assert target.read_bytes() == b"youmind-cover"
    state = json.loads(state_path.read_text(encoding="utf-8"))
    until = datetime.fromisoformat(state["providers"]["listenhub"]["exhausted_until"])
    assert until > datetime.now().astimezone()

    # 第二次调用：listenhub 处于额度恢复期，整个跳过
    client.generate_cover("p", tmp_path / "cover2.png")
    assert listenhub.calls == 1
    assert youmind.calls == 2


def test_fallback_exhaustion_windows(tmp_path):
    from datetime import timedelta

    listenhub = _Boom(provider="listenhub", quota=True)
    youmind = _Boom(provider="youmind", quota=True)
    client = FallbackCoverClient(
        [("listenhub", listenhub), ("youmind", youmind)], tmp_path / "state.json"
    )
    with pytest.raises(CoverProviderError):
        client.generate_cover("p", tmp_path / "cover.png")
    state = json.loads((tmp_path / "state.json").read_text(encoding="utf-8"))
    now = datetime.now().astimezone()
    # listenhub 月度额度：记录到次月 1 日 00:00
    listenhub_until = datetime.fromisoformat(state["providers"]["listenhub"]["exhausted_until"])
    assert listenhub_until > now
    assert listenhub_until.day == 1 and listenhub_until.hour == 0
    # youmind 日额度：记录到次日 01:00，一定早于次月 1 日 00:00 或相等边界内
    youmind_until = datetime.fromisoformat(state["providers"]["youmind"]["exhausted_until"])
    assert youmind_until > now
    assert youmind_until - now <= timedelta(days=1, hours=1)


def test_fallback_all_quota_raises_insufficient_quota(tmp_path):
    client = FallbackCoverClient(
        [
            ("listenhub", _Boom(provider="listenhub", quota=True)),
            ("youmind", _Boom(provider="youmind", quota=True)),
        ],
        tmp_path / "state.json",
    )
    with pytest.raises(CoverProviderError) as exc_info:
        client.generate_cover("p", tmp_path / "cover.png")
    assert exc_info.value.quota is True
    assert exc_info.value.provider == "all"
    assert "insufficient_quota" in str(exc_info.value)


def test_fallback_non_quota_failure_falls_through(tmp_path):
    listenhub = _Boom(provider="listenhub", quota=False)
    youmind = _OK()
    state_path = tmp_path / "state.json"
    client = FallbackCoverClient([("listenhub", listenhub), ("youmind", youmind)], state_path)

    result = client.generate_cover("p", tmp_path / "cover.png")

    assert result.read_bytes() == b"ok"
    # 非额度失败不写 exhausted_until（无需持久化时可以不写状态文件）
    if state_path.exists():
        state = json.loads(state_path.read_text(encoding="utf-8"))
        assert "exhausted_until" not in state["providers"].get("listenhub", {})


def test_fallback_all_non_quota_reraises_last_error(tmp_path):
    client = FallbackCoverClient(
        [
            ("listenhub", _Boom(provider="listenhub", quota=False)),
            ("youmind", _Boom(provider="youmind", quota=False)),
        ],
        tmp_path / "state.json",
    )
    with pytest.raises(CoverProviderError) as exc_info:
        client.generate_cover("p", tmp_path / "cover.png")
    assert exc_info.value.provider == "youmind"
    assert exc_info.value.quota is False


def test_fallback_success_clears_exhaustion_record(tmp_path):
    state_path = tmp_path / "state.json"
    quota = _Boom(provider="listenhub", quota=True)
    ok = _OK()
    client = FallbackCoverClient([("listenhub", quota), ("youmind", ok)], state_path)
    client.generate_cover("p", tmp_path / "cover.png")
    assert "listenhub" in json.loads(state_path.read_text(encoding="utf-8"))["providers"]

    # listenhub 恢复后：成功一次即清除额度记录
    recovered = _OK(marker=b"listenhub-cover")
    client2 = FallbackCoverClient([("listenhub", recovered), ("youmind", ok)], state_path)
    # 人为让额度记录到期
    state = json.loads(state_path.read_text(encoding="utf-8"))
    state["providers"]["listenhub"]["exhausted_until"] = "2000-01-01T00:00:00+00:00"
    state_path.write_text(json.dumps(state, ensure_ascii=False), encoding="utf-8")
    client2.generate_cover("p", tmp_path / "cover2.png")
    assert (tmp_path / "cover2.png").read_bytes() == b"listenhub-cover"
    assert "listenhub" not in json.loads(state_path.read_text(encoding="utf-8"))["providers"]


def test_corrupt_provider_state_fails_closed_without_rewrite(tmp_path):
    state_path = tmp_path / "state.json"
    original = b"{broken-json"
    state_path.write_bytes(original)
    client = FallbackCoverClient(
        [("listenhub", _OK())],
        state_path,
    )

    with pytest.raises(CoverProviderStateError, match="损坏"):
        client.generate_cover("p", tmp_path / "cover.png")

    assert state_path.read_bytes() == original


def test_concurrent_quota_updates_keep_both_providers(tmp_path):
    barrier = threading.Barrier(2)
    state_path = tmp_path / "state.json"
    errors = []

    class BarrierQuota(_Boom):
        def generate_cover(self, prompt, target):
            barrier.wait(timeout=5)
            return super().generate_cover(prompt, target)

    def run(name):
        client = FallbackCoverClient(
            [(name, BarrierQuota(provider=name, quota=True))],
            state_path,
        )
        try:
            client.generate_cover("p", tmp_path / f"{name}.png")
        except CoverProviderError as exc:
            errors.append(exc)

    threads = [
        threading.Thread(target=run, args=("listenhub",)),
        threading.Thread(target=run, args=("youmind",)),
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=10)

    assert len(errors) == 2
    state = json.loads(state_path.read_text(encoding="utf-8"))
    assert set(state["providers"]) == {"listenhub", "youmind"}


def test_aware_utc_exhaustion_compares_with_local_now(tmp_path):
    state_path = tmp_path / "state.json"
    until = datetime(2026, 7, 25, 1, 0, tzinfo=timezone.utc)
    state_path.write_text(
        json.dumps({
            "providers": {
                "listenhub": {"exhausted_until": until.isoformat()}
            }
        }),
        encoding="utf-8",
    )
    provider = _OK()
    local_now = datetime(2026, 7, 25, 8, 0, tzinfo=timezone(timedelta(hours=8)))
    client = FallbackCoverClient(
        [("listenhub", provider)],
        state_path,
        now=lambda: local_now,
    )

    with pytest.raises(CoverProviderError, match="所有封面渠道额度耗尽") as exc_info:
        client.generate_cover("p", tmp_path / "cover.png")

    assert exc_info.value.quota is True
    assert provider.calls == 0
