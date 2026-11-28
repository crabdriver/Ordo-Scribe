"""关键模块缺失、同名伪装和低覆盖都必须阻断；不改变地板。"""
from tools.maintenance import coverage_gate as gate
import pytest


REPORT = {
    "ordo_scribe/delivery.py": 72,
    "ordo_scribe/package/readiness.py": 83,
    "shared/cover_generation.py": 78,
    "ordo_scribe/writer.py": 75,
    "ordo_scribe/cover_design.py": 85,
    "shared/llm.py": 72,
}


def test_all_modules_at_floor_pass(monkeypatch):
    monkeypatch.setattr(gate, "_report_pct", lambda: REPORT)
    assert gate.main() == 0


@pytest.mark.parametrize("module", REPORT)
@pytest.mark.parametrize("failure", ["missing", "below", "wrong_path"])
def test_incomplete_or_low_report_fails(monkeypatch, capsys, module, failure):
    report = dict(REPORT)
    if failure == "below":
        report[module] -= 0.01
    else:
        report.pop(module)
        if failure == "wrong_path":
            report[f"archive/{module}"] = 100
    monkeypatch.setattr(gate, "_report_pct", lambda: report)
    assert gate.main() == 1
    assert module in capsys.readouterr().out


def test_empty_report_fails(monkeypatch):
    monkeypatch.setattr(gate, "_report_pct", lambda: {})
    assert gate.main() == 1
