"""回归测试自身的外部依赖隔离；RED 阶段也不触达真实网络。"""
import os
import socket

import pytest


@pytest.mark.parametrize("method", ["connect", "connect_ex"])
def test_unmocked_connection_fails_immediately(method):
    connection = socket.socket()
    connection.close()  # 旧实现只会报坏文件描述符，不能真正连出。
    with pytest.raises(pytest.fail.Exception, match="测试禁止真实网络"):
        getattr(connection, method)(("127.0.0.1", 9))


def test_unmocked_dns_fails_before_resolving(monkeypatch):
    monkeypatch.setattr(socket._socket, "getaddrinfo", lambda *args: [])
    with pytest.raises(pytest.fail.Exception, match="测试禁止真实网络"):
        socket.getaddrinfo("example.invalid", 443)


def test_notifications_disabled_by_default():
    disabled = os.getenv("ORDO_NO_FEISHU")
    assert disabled == "1"


def test_property_defaults_are_reproducible():
    from hypothesis import settings

    assert settings.default.derandomize is True
    assert settings.default.deadline.total_seconds() == 5
