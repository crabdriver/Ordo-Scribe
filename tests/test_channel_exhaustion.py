"""渠道告警不能靠本机 key 和真实额度状态覆盖；全部输入在用例中声明。"""
import json
from datetime import datetime, timedelta, timezone

import pytest

from shared.cover_generation import all_channels_exhausted


@pytest.mark.parametrize(
    "configured,remaining_hours,expected",
    [
        ((), (1, 1), []),
        (("youmind",), (1, 1), ["youmind"]),
        (("youmind", "listenhub"), (1, 1), ["youmind", "listenhub"]),
        (("youmind", "listenhub"), (1, -1), []),
        (("youmind", "listenhub"), (1, None), []),
    ],
)
def test_alert_requires_every_configured_channel_to_be_exhausted(
    tmp_path, monkeypatch, configured, remaining_hours, expected,
):
    providers = {}
    for name, hours in zip(("youmind", "listenhub"), remaining_hours):
        monkeypatch.setenv(f"{name.upper()}_API_KEY", "test-key" if name in configured else "")
        if hours is not None:
            providers[name] = {"exhausted_until": (
                datetime.now(timezone.utc) + timedelta(hours=hours)
            ).isoformat()}
    state = tmp_path / "channels.json"
    state.write_text(json.dumps({"providers": providers}), encoding="utf-8")

    assert all_channels_exhausted(state) == expected


def test_unreadable_state_does_not_claim_quota_exhaustion(tmp_path, monkeypatch):
    monkeypatch.setenv("LISTENHUB_API_KEY", "test-key")
    monkeypatch.delenv("YOUMIND_API_KEY", raising=False)
    state = tmp_path / "channels.json"
    assert all_channels_exhausted(state) == []
    state.write_text("broken JSON", encoding="utf-8")
    assert all_channels_exhausted(state) == []
