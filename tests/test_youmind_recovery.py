from __future__ import annotations

import urllib.error
from datetime import datetime, timedelta, timezone

import pytest

from shared.cover_generation import CoverProviderError, YouMindCoverClient


START = datetime(2026, 7, 24, 10, 0, tzinfo=timezone.utc)


def _client(post_json, **kwargs):
    return YouMindCoverClient(
        api_key="key",
        board_id="board-1",
        post_json=post_json,
        download=lambda _url: b"",
        sleep=lambda _seconds: None,
        utc_now=lambda: START,
        proxy_probe=lambda: None,
        **kwargs,
    )


def test_recovery_accepts_one_unique_new_chat():
    list_count = 0

    def post_json(url, headers, payload):
        nonlocal list_count
        api = url.rsplit("/", 1)[-1]
        if api == "listChats":
            list_count += 1
            if list_count == 1:
                return {"data": [{"id": "old"}]}
            return {"data": [{
                "id": "new",
                "boardId": "board-1",
                "createdAt": (START + timedelta(seconds=1)).isoformat(),
            }]}
        if api == "createChat":
            raise urllib.error.URLError("connection dropped")
        raise AssertionError(api)

    assert _client(post_json)._create_chat("board-1", "prompt") == "new"


def test_recovery_rejects_ambiguous_new_chats():
    list_count = 0

    def post_json(url, headers, payload):
        nonlocal list_count
        api = url.rsplit("/", 1)[-1]
        if api == "listChats":
            list_count += 1
            if list_count == 1:
                return {"data": []}
            return {"data": [
                {
                    "id": "new-1",
                    "boardId": "board-1",
                    "createdAt": START.isoformat(),
                },
                {
                    "id": "new-2",
                    "boardId": "board-1",
                    "createdAt": START.isoformat(),
                },
            ]}
        if api == "createChat":
            raise TimeoutError("gateway timeout")
        raise AssertionError(api)

    with pytest.raises(CoverProviderError, match="无法唯一关联"):
        _client(post_json)._create_chat("board-1", "prompt")


def test_recovery_rejects_wrong_board_or_old_chat():
    list_count = 0

    def post_json(url, headers, payload):
        nonlocal list_count
        api = url.rsplit("/", 1)[-1]
        if api == "listChats":
            list_count += 1
            if list_count == 1:
                return {"data": []}
            return {"data": [
                {
                    "id": "wrong-board",
                    "boardId": "board-2",
                    "createdAt": START.isoformat(),
                },
                {
                    "id": "too-old",
                    "boardId": "board-1",
                    "createdAt": (START - timedelta(minutes=5)).isoformat(),
                },
            ]}
        if api == "createChat":
            raise TimeoutError("gateway timeout")
        raise AssertionError(api)

    with pytest.raises(CoverProviderError, match="无法唯一关联"):
        _client(post_json)._create_chat("board-1", "prompt")


def test_proxy_probe_failure_prevents_any_youmind_http(tmp_path):
    calls = []

    def post_json(url, headers, payload):
        calls.append(url)
        return {}

    def fail_probe():
        raise OSError("connection refused")

    client = YouMindCoverClient(
        api_key="key",
        post_json=post_json,
        proxy_probe=fail_probe,
    )

    with pytest.raises(CoverProviderError, match="代理不可用"):
        client.generate_cover("prompt", tmp_path / "cover.png")

    assert calls == []
