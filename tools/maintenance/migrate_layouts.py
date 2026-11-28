#!/usr/bin/env python3
"""一次性迁移：为主题 JSON 增加 layout 维度并清理死样式 key。

每个主题声明一个 layout（决定渲染器构建哪些结构容器），styles 裁剪到该
layout 实际可达的 key（BASE_STYLE_KEYS + 该 layout 的复合容器 key），删除
callout*/footnote_* 等渲染器永不产出的死配置。幂等，可重复执行。

用法：
  .venv312/bin/python tools/maintenance/migrate_layouts.py
"""
from __future__ import annotations

import hashlib
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent.parent
sys.path.insert(0, str(ROOT))

from ordo_scribe.formatting.layouts import LAYOUT_IDS, reachable_style_keys  # noqa: E402
from ordo_scribe.formatting.themes import THEMES_DIR  # noqa: E402

# 主题 -> layout 映射（按视觉气质归类，池内跨布局轮换在 selector 层保证）。
LAYOUT_MAP: dict[str, str] = {
    # essay：留白 / 极简 / 安静随笔
    "elegant-blue": "essay",
    "elegant-green": "essay",
    "elegant-navy": "essay",
    "gzh-graphite-minimal": "essay",
    "gzh-zen-whitespace": "essay",
    "ink": "essay",
    "minimal-blue": "essay",
    "minimal-gold": "essay",
    "minimal-gray": "essay",
    "minimal-navy": "essay",
    "minimal-red": "essay",
    "wechat-native": "essay",
    # magazine：hero 标题 / 渐变 / 现代杂志
    "bauhaus": "magazine",
    "bytedance": "magazine",
    "chinese": "magazine",
    "coffee-house": "magazine",
    "focus-blue": "magazine",
    "focus-gold": "magazine",
    "focus-red": "magazine",
    "gzh-moyu-green": "magazine",
    "gzh-olive-journal": "magazine",
    "gzh-red-white": "magazine",
    "lavender-dream": "magazine",
    "magazine": "magazine",
    "midnight": "magazine",
    "mint-fresh": "magazine",
    "sspai": "magazine",
    "sunset-amber": "magazine",
    "terracotta": "magazine",
    # newspaper：报刊 / 编辑 / 票据
    "gzh-moyu-ticket": "newspaper",
    "newspaper": "newspaper",
    # card：聚焦 / 醒目 / 运动（h2 分节卡片）
    "bold-blue": "card",
    "bold-green": "card",
    "bold-navy": "card",
    "sports": "card",
    # tech：技术文档（代码块 chrome）
    "github": "tech",
}


def main() -> int:
    changed = 0
    for path in sorted(THEMES_DIR.glob("*.json")):
        theme_id = path.stem
        value = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(value, dict) or not isinstance(value.get("styles"), dict):
            print(f"跳过（格式无效）: {theme_id}")
            continue
        layout = value.get("layout") or LAYOUT_MAP.get(theme_id, "essay")
        if layout not in LAYOUT_IDS:
            print(f"跳过（未知 layout）: {theme_id}: {layout}")
            continue
        reachable = reachable_style_keys(layout)
        styles = {k: v for k, v in value["styles"].items() if k in reachable}
        dropped = set(value["styles"]) - set(styles)
        rebuilt = {k: value[k] for k in ("name", "description") if k in value}
        rebuilt["layout"] = layout
        rebuilt["colors"] = value.get("colors", {})
        rebuilt["styles"] = styles
        if "dark_mode" in value:
            rebuilt["dark_mode"] = value["dark_mode"]
        new_bytes = json.dumps(rebuilt, ensure_ascii=False, indent=2) + "\n"
        if new_bytes == path.read_text(encoding="utf-8"):
            continue
        path.write_text(new_bytes, encoding="utf-8")
        changed += 1
        if dropped:
            print(f"迁移 {theme_id:24s} layout={layout:10s} 删死 key={sorted(dropped)}")
        else:
            print(f"迁移 {theme_id:24s} layout={layout}")
    print(f"\n完成：更新 {changed} 个主题文件。")
    sspai = THEMES_DIR / "sspai.json"
    print("sspai.json sha256:", hashlib.sha256(sspai.read_bytes()).hexdigest())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
