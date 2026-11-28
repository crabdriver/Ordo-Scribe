"""Theme loading without publisher configuration or process side effects."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from .layouts import LAYOUT_IDS


PROJECT_ROOT = Path(__file__).resolve().parents[2]
THEMES_DIR = PROJECT_ROOT / "themes"
_THEME_ID = re.compile(r"[a-z0-9][a-z0-9-]*")


def load_theme(theme_id: str) -> dict[str, Any]:
    """Load one repository-owned theme by opaque identifier."""
    if not _THEME_ID.fullmatch(theme_id):
        raise ValueError(f"非法主题 ID: {theme_id!r}")
    path = THEMES_DIR / f"{theme_id}.json"
    if not path.is_file():
        raise ValueError(f"未知主题 ID: {theme_id}")
    value = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(value, dict) or not isinstance(value.get("styles"), dict):
        raise ValueError(f"主题格式无效: {theme_id}")
    layout = value.get("layout", "essay")
    if layout not in LAYOUT_IDS:
        raise ValueError(f"主题布局无效: {theme_id}: {layout!r}")
    return value
