#!/usr/bin/env python3
"""高风险模块独立覆盖率门禁（第一性原理审计：全局 80% 会掩盖关键路径裸奔）。

pytest-cov 只支持全局 fail_under；本脚本对最容易出错的交付/密封/封面/工作流模块
再设一道「不得回退」的下限，作为发布/CI 前的额外门禁：

    python -m pytest -q && python tools/maintenance/coverage_gate.py

退出码：0 全达标；1 有模块回退（打印明细）。
"""
from __future__ import annotations

import re
import subprocess
import sys

# 精确模块路径 → 最低覆盖率（%）；缺失模块同样阻断。
FLOORS = {
    "ordo_scribe/delivery.py": 72,            # 交付契约（DailyIntent/回执）
    "ordo_scribe/package/readiness.py": 83,   # 发布包就绪/哈希
    "shared/cover_generation.py": 78,         # 封面渠道生成
    "ordo_scribe/writer.py": 75,              # 新资料驱动的每日创作流程
    "ordo_scribe/cover_design.py": 85,         # 宝玉策划、提示词与断点一致性
    "shared/llm.py": 72,                      # LLM 客户端
}


def _report_pct() -> dict[str, float]:
    out = subprocess.run(
        [sys.executable, "-m", "coverage", "report"],
        capture_output=True, text=True, check=False,
    )
    # coverage report 形如：shared/cover_generation.py  504  101  79.96%   <missing>
    pct = {}
    for line in out.stdout.splitlines():
        m = re.match(r"^(?P<name>\S+)\s+\d+\s+\d+\s+(?P<pct>[\d.]+)%", line)
        if m:
            pct[m.group("name")] = float(m.group("pct"))
    return pct


def main() -> int:
    pct = _report_pct()
    if not pct:
        print("⚠️ 未找到 coverage 报告，请先 `pytest --cov`。")
        return 1
    issues = []
    for name, floor in FLOORS.items():
        if name not in pct:
            issues.append(f"  - {name}: 覆盖率报告缺失")
        elif pct[name] < floor:
            issues.append(f"  - {name}: {pct[name]:.2f}% < {floor}%")
    if issues:
        print("⚠️ 高风险模块覆盖率回退：")
        for line in issues:
            print(line)
        return 1
    print("✅ 高风险模块覆盖率达标")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
