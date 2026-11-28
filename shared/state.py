"""共享原子写盘、写作状态加载及文章 ID 去重。"""
from __future__ import annotations

import json
import os
import re
import tempfile
from pathlib import Path
from typing import Any


def load_state(path: str | Path) -> dict[str, Any]:
    state_path = Path(path)
    if not state_path.exists():
        return {"topics": {}}
    data = json.loads(state_path.read_text(encoding="utf-8"))
    if not isinstance(data, dict) or not isinstance(data.get("topics"), dict):
        raise ValueError(f"热点写作状态格式无效：{state_path}")
    return data


def save_state(path: str | Path, state: dict[str, Any]) -> None:
    write_text_atomic(path, json.dumps(state, ensure_ascii=False, indent=2, sort_keys=True) + "\n")


def write_text_atomic(path: str | Path, text: str) -> None:
    """同目录写临时文件再替换；失败保留原文件并清理临时文件。"""
    # ponytail: 状态、回执和 frontmatter 共用原子替换；互斥仍由调用方负责。
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w", encoding="utf-8", dir=target.parent, prefix=f".{target.name}.", suffix=".tmp", delete=False
        ) as handle:
            temporary = Path(handle.name)
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, target)
        temporary = None
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def resolve_unique_article_id(polish_dir: str | Path, article_id: str) -> str:
    """磁盘上已存在同名稿件时递增 -rN 后缀，直到找到空闲文件名。

    write_text_atomic_exclusive 拒绝覆盖已有文件；若上次运行在"文件已写入、
    状态未记录"的窗口中断，磁盘会残留同名文件，不避让的话该选题每次运行
    都会 FileExistsError 卡死。
    """
    polish = Path(polish_dir)
    candidate = article_id
    while (polish / f"{candidate}.md").exists():
        match = re.search(r"-r(\d+)$", candidate)
        if match:
            candidate = f"{candidate[:match.start()]}-r{int(match.group(1)) + 1}"
        else:
            candidate = f"{candidate}-r2"
    return candidate
