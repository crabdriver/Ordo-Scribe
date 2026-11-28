from __future__ import annotations

import json
from ipaddress import IPv6Address
import os
import re
from pathlib import Path
from typing import Any, Dict, List, Union
from urllib.parse import urlparse


def parse_json_from_llm_text(raw: str) -> Union[dict, list]:
    """从 LLM 原始输出中提取并解析 JSON（支持 dict 和 list）。

    处理常见的 LLM 输出格式：
    - 纯 JSON
    - ```json ... ``` 代码块包裹
    - 前后带有解释文字的 JSON
    """
    text = raw.strip()
    # 1. 尝试提取 ```json ... ``` 代码块
    match = re.search(r"```(?:json)?\s*\n(.*?)\n\s*```", text, re.DOTALL)
    if match:
        text = match.group(1).strip()
    # 2. 如果不是以 { 或 [ 开头，尝试找到第一个 JSON 边界
    if not text.startswith(("{", "[")):
        obj_start = text.find("{")
        arr_start = text.find("[")
        if obj_start >= 0 and (arr_start < 0 or obj_start < arr_start):
            text = text[obj_start:]
        elif arr_start >= 0:
            text = text[arr_start:]
    # 3. 从末尾截断到最后一个 } 或 ]
    last_brace = text.rfind("}")
    last_bracket = text.rfind("]")
    end_pos = max(last_brace, last_bracket)
    if end_pos >= 0:
        text = text[: end_pos + 1]
    try:
        return json.loads(text, strict=False)
    except Exception as e:
        print(f"  ⚠️ JSON 解析失败 ({e})。解析文本内容前1000字：\n{text[:1000]}")
        raise



def _normalize_openai_base_url(base_url: str) -> str:
    """OpenAI SDK 需要 base_url 指向 …/v1；仅当 host 后无路径时自动补全。"""
    base_url = base_url.strip()
    path = (urlparse(base_url).path or "").rstrip("/")
    if path == "":
        return base_url.rstrip("/") + "/v1"
    return base_url


def render_prompt_template(template_path: Path, variables: Dict[str, Any]) -> str:
    """仅替换已知占位符 `{key}`，避免 str.format 与用户正文中的花括号冲突。"""
    text = template_path.read_text(encoding="utf-8")

    def replace_known_placeholder(match: re.Match[str]) -> str:
        key = match.group(1)
        if key not in variables:
            return match.group(0)
        return str(variables[key])

    return re.sub(r"\{([^{}]+)\}", replace_known_placeholder, text)


def normalize_no_proxy() -> None:
    """Normalize IPv6 literals only in this process; preserve proxy/bypass meaning."""
    for name in ('NO_PROXY', 'no_proxy'):
        original = os.environ.get(name)
        if original is None:
            continue
        entries = original.split(',')
        for index, entry in enumerate(entries):
            host = entry.strip()
            if host.startswith('[') and host.endswith(']'):
                try:
                    IPv6Address(host[1:-1])
                except ValueError:
                    continue
                # httpx2 otherwise wraps an already bracketed literal twice.
                entries[index] = host[1:-1]
        normalized = ','.join(entries)
        if normalized != original:
            os.environ[name] = normalized


class OpenAICompatibleTextClient:
    def __init__(self, *, api_key: str, base_url: str, model: str, thinking: str | None = None) -> None:
        if thinking not in (None, 'enabled', 'disabled'):
            raise ValueError('thinking 必须为 enabled/disabled')
        self._thinking = thinking
        try:
            from openai import OpenAI
        except ImportError as exc:  # pragma: no cover - dependency error path
            raise RuntimeError("请先安装 openai：pip install openai") from exc

        normalize_no_proxy()
        base_url = _normalize_openai_base_url(base_url)
        # 部分聚合网关（如 ikuncode）对 chat 接口做「客户端」校验：未在白名单的 User-Agent 会返回
        # 403 blocked 或 400 Client not allowed。未设置 CONTENT_LLM_USER_AGENT 时使用 OpenAI SDK 默认 UA
        #（可用 `python -c "import openai; print(openai.OpenAI(api_key='x',base_url='http://x/v1').user_agent)"` 查看）。
        # 设 CONTENT_LLM_USER_AGENT=- 显式不注入自定义头（同上）。
        ua = os.getenv("CONTENT_LLM_USER_AGENT", "").strip()
        if ua == "-":
            ua = ""
        kwargs: dict[str, Any] = dict(api_key=api_key, base_url=base_url, timeout=120.0)
        if ua:
            kwargs["default_headers"] = {"User-Agent": ua}
        self._client = OpenAI(**kwargs)
        self._model = model

    def render_prompt(self, template_path: Path, variables: Dict[str, Any]) -> str:
        """仅替换已知占位符 `{key}`，避免 str.format 与用户正文中的花括号冲突。"""
        return render_prompt_template(template_path, variables)

    def complete_text(self, *, system_prompt: str, user_prompt: str) -> str:
        # ponytail: 合规判定由内容 gate 执行，不发送结果无人读取的额外请求。
        max_tokens = int(os.getenv("CONTENT_LLM_MAX_TOKENS", "16384"))
        try:
            response = self._client.chat.completions.create(
                model=self._model,
                messages=[
                    {"role": "system", "content": system_prompt},
                    {"role": "user", "content": user_prompt},
                ],
                temperature=0.3,
                max_tokens=max_tokens,
                user="ordo-scribe-pipeline",
                **({'extra_body': {'thinking': {'type': self._thinking}}} if self._thinking is not None else {}),
            )
        except Exception as exc:
            err = str(exc).lower()
            if "blocked" in err or "client not allowed" in err:
                raise RuntimeError(
                    "上游网关拒绝了当前 HTTP 客户端（常见于 User-Agent / 客户端白名单）。"
                    "请到 ikuncode（或你使用的聚合网关）控制台，为该令牌关闭「客户端限制」"
                    "或把 OpenAI Python SDK 的 User-Agent（形如 OpenAI/Python x.y.z）加入允许列表；"
                    "也可在 .env 设置 CONTENT_LLM_USER_AGENT 为控制台允许的 UA。"
                ) from exc
            raise
        message = response.choices[0].message
        if getattr(response.choices[0], 'finish_reason', None) == 'length':
            raise RuntimeError('模型输出达到 token 上限，未获得完整结果；请调整该流程的 thinking 或输出预算')
        if hasattr(message, "refusal") and message.refusal:
            raise RuntimeError(f"模型拒绝了本次请求：{message.refusal}")
        return message.content or ""

    def complete_json(self, *, system_prompt: str, user_prompt: str) -> Dict[str, Any]:
        """请求 LLM 返回 JSON 对象。"""
        raw = self.complete_text(system_prompt=system_prompt, user_prompt=user_prompt).strip()
        data = parse_json_from_llm_text(raw)
        if isinstance(data, dict):
            return data
        raise ValueError("模型返回的不是 JSON 对象")

    def complete_json_array(self, *, system_prompt: str, user_prompt: str) -> List[Dict[str, Any]]:
        """请求 LLM 返回 JSON 数组。用于素材提取等需要返回列表的场景。"""
        raw = self.complete_text(system_prompt=system_prompt, user_prompt=user_prompt).strip()
        data = parse_json_from_llm_text(raw)
        # 支持 LLM 返回 {"materials": [...]} 格式
        if isinstance(data, dict):
            for key in ("materials", "items", "results", "data", "articles"):
                if key in data and isinstance(data[key], list):
                    return data[key]
            raise ValueError(f"模型返回了 JSON 对象但未包含可识别的数组字段，键值：{list(data.keys())}")
        if isinstance(data, list):
            return data
        raise ValueError("模型返回的不是 JSON 数组")
