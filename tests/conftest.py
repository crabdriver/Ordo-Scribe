"""测试运行时环境/网络隔离及属性配置；收集阶段导入仍须遵守入口边界。"""
import os
import socket
import pytest
from hypothesis import settings


settings.register_profile("ordo", max_examples=100, deadline=5000, derandomize=True)
settings.load_profile("ordo")


@pytest.fixture(autouse=True)
def _isolate_environ():
    snapshot = dict(os.environ)
    yield
    os.environ.clear()
    os.environ.update(snapshot)


@pytest.fixture(autouse=True)
def _no_real_network(monkeypatch):
    """漏 mock 时立即失败，避免真实渠道轮询把回归拖成数分钟。"""
    # ponytail: 复用 pytest/stdlib；Failed 不会被业务代码的 except Exception 吞掉。
    def blocked(*args, **kwargs):
        pytest.fail("测试禁止真实网络；请 mock LLM/封面/HTTP 边界。")

    monkeypatch.setenv("ORDO_NO_FEISHU", "1")
    monkeypatch.setattr(socket, "getaddrinfo", blocked)
    monkeypatch.setattr(socket.socket, "connect", blocked)
    monkeypatch.setattr(socket.socket, "connect_ex", blocked)
