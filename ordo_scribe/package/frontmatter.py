from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from shared.state import write_text_atomic


_KEY_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_-]*$")
_PLAIN_STRING_KEYS = {
    "article_id",
    "package_hash",
    "template_theme",
    "wechat_theme",
    "cover",
    "wechat_html",
    "preview",
    "content_review_status",
    "content_review_hash",
}


def _parse_scalar(raw: str) -> Any:
    value = raw.strip()
    if not value:
        return ""
    if value[0:1] == value[-1:] == "'":
        return value[1:-1].replace("''", "'")
    if value.startswith('"'):
        try:
            return json.loads(value)
        except json.JSONDecodeError as exc:
            raise ValueError(f"frontmatter 字符串无效: {value}") from exc
    if value == "true":
        return True
    if value == "false":
        return False
    if value == "null":
        return None
    if re.fullmatch(r"-?\d+", value):
        return int(value)
    return value


def _parse_mapping(lines: list[str]) -> dict[str, Any]:
    metadata: dict[str, Any] = {}
    current_mapping: dict[str, Any] | None = None
    current_key: str | None = None

    for raw_line in lines:
        line = raw_line.rstrip("\r\n")
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        if line.startswith((" ", "\t")):
            if current_mapping is None or current_key is None:
                raise ValueError(f"frontmatter 缩进字段没有父键: {line}")
            nested = line.strip()
            if ":" not in nested:
                raise ValueError(f"frontmatter 字段无效: {line}")
            key, raw_value = nested.split(":", 1)
            key = key.strip()
            if not _KEY_RE.fullmatch(key):
                raise ValueError(f"frontmatter 键无效: {key}")
            if key in current_mapping:
                raise ValueError(f"frontmatter 重复键: {current_key}.{key}")
            current_mapping[key] = _parse_scalar(raw_value)
            continue

        if ":" not in line:
            raise ValueError(f"frontmatter 字段无效: {line}")
        key, raw_value = line.split(":", 1)
        key = key.strip()
        if not _KEY_RE.fullmatch(key):
            raise ValueError(f"frontmatter 键无效: {key}")
        if key in metadata:
            raise ValueError(f"frontmatter 重复键: {key}")
        if raw_value.strip():
            metadata[key] = _parse_scalar(raw_value)
            current_mapping = None
            current_key = None
        else:
            current_mapping = {}
            current_key = key
            metadata[key] = current_mapping

    return metadata


def parse_frontmatter_document(text: str) -> tuple[dict[str, Any], str]:
    lines = text.splitlines(keepends=True)
    if not lines or lines[0].strip() != "---":
        raise ValueError("文档缺少 frontmatter 起始分隔符")

    end = None
    for index, line in enumerate(lines[1:], start=1):
        if line.strip() in {"---", "..."}:
            end = index
            break
    if end is None:
        raise ValueError("文档缺少 frontmatter 结束分隔符")

    metadata = _parse_mapping(lines[1:end])
    body = "".join(lines[end + 1 :])
    if body.startswith("\r\n"):
        body = body[2:]
    elif body.startswith("\n"):
        body = body[1:]
    return metadata, body


def _render_scalar(key: str, value: Any, *, nested: bool = False) -> str:
    if value is True:
        return "true"
    if value is False:
        return "false"
    if value is None:
        return "null"
    if isinstance(value, int):
        return str(value)
    if not isinstance(value, str):
        raise TypeError(f"frontmatter 不支持的值类型: {key}={type(value).__name__}")
    if (nested or key in _PLAIN_STRING_KEYS) and _plain_scalar_safe(value):
        return value
    # \x85/\u2028/\u2029 等在 ensure_ascii=False 下不会被 json 转义，
    # 必须强制 ASCII 转义，否则物理行仍会被 splitlines 拆断
    return json.dumps(value, ensure_ascii=bool(_LINE_BREAK_CHARS.intersection(value)))


# splitlines() 除 \n/\r 外还会把 \v、\f、\x1c-\x1e、\x85、\u2028/29 当行界，
# 裸渲染这些字符会让解析器"看见"不存在的换行，必须走 JSON 转义。
_LINE_BREAK_CHARS = frozenset("\n\r\v\f\x1c\x1d\x1e\x85\u2028\u2029")


def _plain_scalar_safe(value: str) -> bool:
    """裸值必须能被 _parse_scalar 精确还原，否则改走 JSON 引号。

    2026-08-19 属性测试抓到的真实 bug：嵌套/裸值键字符串 "true"、"123"、
    ""、"'x'" 被裸渲染后会被 _parse_scalar 误读为 bool/int/空映射/剥引号，
    update_frontmatter_atomic 往返后类型静默错乱。以 " 开头会被当作 JSON
    字符串（非法时抛 ValueError）；首尾都是 ' 会被剥成引号内文本。
    """
    if not value:
        return False
    if _LINE_BREAK_CHARS.intersection(value):
        return False
    if value != value.strip():
        # 裸渲染后 parse 会 strip 掉首尾空白，带边缘空白的值必须走 JSON 引号
        return False
    if re.fullmatch(r"(?:true|false|null|-?\d+)", value):
        return False
    if value.startswith('"'):
        return False
    if value.startswith("'") and value.endswith("'"):
        return False
    return True


def render_frontmatter_document(metadata: dict[str, Any], body: str) -> str:
    lines = ["---"]
    for key, value in metadata.items():
        if not _KEY_RE.fullmatch(key):
            raise ValueError(f"frontmatter 键无效: {key}")
        if isinstance(value, dict):
            lines.append(f"{key}:")
            for nested_key, nested_value in value.items():
                if not _KEY_RE.fullmatch(nested_key):
                    raise ValueError(f"frontmatter 键无效: {key}.{nested_key}")
                rendered = _render_scalar(nested_key, nested_value, nested=True)
                lines.append(f"  {nested_key}: {rendered}")
            continue
        lines.append(f"{key}: {_render_scalar(key, value)}")
    normalized_body = body
    if normalized_body.startswith("\r\n"):
        normalized_body = normalized_body[2:]
    elif normalized_body.startswith("\n"):
        normalized_body = normalized_body[1:]
    return "\n".join(lines) + "\n---\n\n" + normalized_body


def update_frontmatter_atomic(path: str | Path, updates: dict[str, Any]) -> None:
    target = Path(path)
    metadata, body = parse_frontmatter_document(target.read_text(encoding="utf-8"))
    metadata.update(updates)
    rendered = render_frontmatter_document(metadata, body)
    write_text_atomic(target, rendered)
