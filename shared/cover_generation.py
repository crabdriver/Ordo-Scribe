from __future__ import annotations

import base64
import fcntl
import hashlib
import io
import json
import os
import shlex
import socket
import ssl
import subprocess
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable

from PIL import Image, ImageCms, ImageOps

IMAGE_ENDPOINT = "https://api.marswave.ai/openapi/v1/images/generation"
MAX_COVER_BYTES = 5 * 1024 * 1024

# 额度类错误标记：命中即视为「额度耗尽」，可切换渠道或退避重试。
# 匹配前会把错误文本转小写并把空格/连字符归一为下划线。
QUOTA_ERROR_MARKERS = (
    "insufficient_quota",
    "quota",
    "rate_limit",
    "额度",
    "余额不足",
    "insufficientcredits",
    "quotaexceeded",
    "dailylimitexceeded",
    "limitexceeded",
)
QUOTA_HTTP_CODES = (402, 429)


def is_quota_error_text(text: str) -> bool:
    """识别额度类错误文本（大小写/空格/连字符/下划线不敏感）。"""
    lowered = str(text).lower()
    underscored = lowered.replace(" ", "_").replace("-", "_")
    squashed = lowered.replace(" ", "").replace("-", "").replace("_", "")
    return any(
        marker in underscored or marker.replace("_", "") in squashed
        for marker in QUOTA_ERROR_MARKERS
    )


class CoverProviderError(RuntimeError):
    """封面渠道错误。quota=True 表示额度耗尽（可切换渠道/退避重试）。"""

    def __init__(self, message: str, *, provider: str, quota: bool = False) -> None:
        super().__init__(message)
        self.provider = provider
        self.quota = quota


class CoverProviderStateError(RuntimeError):
    """封面渠道状态损坏；禁止静默清空后继续调用付费 API。"""


_POST_RETRIES = 3
# 传输中断类异常：大图响应（base64 内嵌 PNG，数 MB~十几 MB）在读取时连接被截断。
# 命中即整体重试（重新发起生成请求），避免 IncompleteRead 直接判失败。
from http.client import IncompleteRead as _IncompleteRead

_TRANSIENT_ERRORS = (
    _IncompleteRead,
    ConnectionResetError,
    BrokenPipeError,
    TimeoutError,
    ConnectionError,
)


def _post_json(url: str, headers: dict[str, str], payload: dict[str, Any]) -> dict[str, Any]:
    body = json.dumps(payload).encode("utf-8")
    request = urllib.request.Request(url, data=body, headers=headers, method="POST")
    last_error: Exception | None = None
    for attempt in range(1, _POST_RETRIES + 1):
        try:
            with urllib.request.urlopen(request, timeout=180) as response:
                return json.loads(response.read().decode("utf-8"))
        except _TRANSIENT_ERRORS as exc:
            last_error = exc
            if attempt < _POST_RETRIES:
                print(f"listenhub 请求传输中断（第 {attempt} 次），重试: {type(exc).__name__}", flush=True)
                continue
            raise
    raise last_error  # pragma: no cover


def _image_data(response: dict[str, Any]) -> bytes:
    try:
        parts = response["candidates"][0]["content"]["parts"]
        inline_data = next(part["inlineData"] for part in parts if "inlineData" in part)
        if inline_data.get("mimeType") != "image/png":
            raise ValueError("图片接口没有返回 PNG")
        return base64.b64decode(inline_data["data"], validate=True)
    except (KeyError, IndexError, StopIteration, ValueError) as exc:
        raise RuntimeError("图片接口响应中缺少可用 PNG 图片") from exc


def ensure_unique_cover(path: Path, cover_root: Path) -> None:
    digest = hashlib.sha256(path.read_bytes()).digest()
    for existing in cover_root.glob("*/cover.png"):
        if existing.resolve() == path.resolve():
            continue
        if hashlib.sha256(existing.read_bytes()).digest() == digest:
            path.unlink(missing_ok=True)
            raise RuntimeError(f"封面与现有文章重复：{existing.parent.name}")


def normalize_cover(source: Path, target: Path) -> None:
    with Image.open(source) as image:
        if image.width < 2538 or image.height < 1080:
            raise RuntimeError("封面源图分辨率不足，禁止放大")
        normalized = ImageOps.fit(
            image.convert("RGB"),
            (2538, 1080),
            method=Image.Resampling.LANCZOS,
        )
    target.parent.mkdir(parents=True, exist_ok=True)
    srgb = ImageCms.ImageCmsProfile(ImageCms.createProfile("sRGB")).tobytes()
    normalized.save(
        target,
        format="PNG",
        optimize=True,
        compress_level=9,
        icc_profile=srgb,
    )
    if target.stat().st_size > MAX_COVER_BYTES:
        raise RuntimeError("封面文件超过 5 MB")
    with Image.open(target) as image:
        if image.size != (2538, 1080) or image.format != "PNG":
            raise RuntimeError("封面格式或尺寸校验失败")
        profile = image.info.get("icc_profile")
        if not profile or "srgb" not in ImageCms.getProfileDescription(
            ImageCms.ImageCmsProfile(io.BytesIO(profile))
        ).lower():
            raise RuntimeError("封面色彩空间不是 sRGB")


class ListenHubCoverClient:
    def __init__(
        self,
        *,
        api_key: str,
        endpoint: str = IMAGE_ENDPOINT,
        provider: str = "openai",
        model: str = "gpt-image-2",
        image_size: str = "4K",
        aspect_ratio: str = "21:9",
        request_json: Callable[[str, dict[str, str], dict[str, Any]], dict[str, Any]] = _post_json,
        normalize: Callable[[Path, Path], None] = normalize_cover,
    ) -> None:
        if not api_key:
            raise ValueError("缺少 LISTENHUB_API_KEY")
        self._api_key = api_key
        self._endpoint = endpoint
        self._provider = provider
        self._model = model
        self._image_size = image_size
        self._aspect_ratio = aspect_ratio
        self._request_json = request_json
        self._normalize = normalize

    def generate_cover(self, prompt: str, target: Path) -> Path:
        try:
            response = self._request_json(
                self._endpoint,
                {"Authorization": f"Bearer {self._api_key}", "Content-Type": "application/json"},
                {
                    "provider": self._provider,
                    "model": self._model,
                    "prompt": prompt,
                    "imageConfig": {"imageSize": self._image_size, "aspectRatio": self._aspect_ratio, "quality": "medium"},
                },
            )
        except CoverProviderError:
            raise
        except urllib.error.HTTPError as exc:
            body = ""
            try:
                body = exc.read().decode("utf-8", "replace")
            except Exception:
                pass
            quota = exc.code in QUOTA_HTTP_CODES or is_quota_error_text(body)
            raise CoverProviderError(
                f"listenhub HTTP {exc.code}: {body or exc}",
                provider="listenhub",
                quota=quota,
            ) from exc
        except Exception as exc:
            if is_quota_error_text(str(exc)):
                raise CoverProviderError(str(exc), provider="listenhub", quota=True) from exc
            if isinstance(exc, _TRANSIENT_ERRORS):
                # 传输中断（大图响应被截断等）：包装为非额度错误，让 Fallback 切换下一渠道
                raise CoverProviderError(
                    f"listenhub 传输中断: {type(exc).__name__}",
                    provider="listenhub",
                    quota=False,
                ) from exc
            raise
        target.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory() as temp_dir:
            source = Path(temp_dir) / "source.png"
            source.write_bytes(_image_data(response))
            self._normalize(source, target)
        return target


# ========== YouMind 封面渠道 ==========

YOUMIND_BASE_URL = "https://youmind.com"
YOUMIND_DEFAULT_PROXY = "http://127.0.0.1:7890"
YOUMIND_IMAGE_TOOL_NAMES = ("generate_image", "generateImage")

# Cloudflare error 1010 按浏览器签名拦截，urllib 默认 UA 会被拒。
YOUMIND_USER_AGENT = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/126.0.0.0 Safari/537.36"
)


def _youmind_post_json(
    proxy: str,
    timeout_s: float,
    url: str,
    headers: dict[str, str],
    payload: dict[str, Any],
) -> dict[str, Any]:
    """YouMind 默认 POST 实现：youmind.com 不可直连，必须走本地代理。"""
    opener = urllib.request.build_opener(
        urllib.request.ProxyHandler({"http": proxy, "https": proxy})
    )
    request = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers=headers,
        method="POST",
    )
    with opener.open(request, timeout=timeout_s) as response:
        return json.loads(response.read().decode("utf-8"))


def _youmind_download(proxy: str, timeout_s: float, url: str) -> bytes:
    """下载图片字节（CDN 同样必须走代理）。"""
    opener = urllib.request.build_opener(
        urllib.request.ProxyHandler({"http": proxy, "https": proxy})
    )
    request = urllib.request.Request(url, headers={"User-Agent": YOUMIND_USER_AGENT})
    last_error: Exception | None = None
    for attempt in range(3):
        try:
            with opener.open(request, timeout=timeout_s) as response:
                return response.read()
        except (_IncompleteRead, urllib.error.URLError, ssl.SSLError, TimeoutError) as exc:
            last_error = exc
            if attempt < 2:
                time.sleep(1 + attempt)
    raise last_error  # type: ignore[misc]


def _probe_youmind_proxy(proxy: str) -> None:
    parsed = urllib.parse.urlparse(proxy)
    if not parsed.hostname:
        raise OSError(f"无效代理地址: {proxy}")
    port = parsed.port or (443 if parsed.scheme == "https" else 80)
    with socket.create_connection((parsed.hostname, port), timeout=2):
        return


class YouMindCoverClient:
    """YouMind 图片生成渠道（getDefaultBoard → createChat → getChat 轮询 → listMessages 取图）。

    createChat 服务端阻塞、网关常在 ~60s 断连而后台继续生成：断连/超时按
    「未知」处理，用 listChats 找回最新 chat id 继续轮询。
    额度耗尽（HTTP 402/429 或额度错误码）抛 CoverProviderError(quota=True)。
    """

    def __init__(
        self,
        *,
        api_key: str,
        base_url: str = YOUMIND_BASE_URL,
        proxy: str = YOUMIND_DEFAULT_PROXY,
        board_id: str | None = None,
        timeout_s: float = 240,
        poll_interval_s: float = 5,
        post_json: Callable[[str, dict[str, str], dict[str, Any]], dict[str, Any]] | None = None,
        download: Callable[[str], bytes] | None = None,
        sleep: Callable[[float], None] = time.sleep,
        monotonic: Callable[[], float] = time.monotonic,
        utc_now: Callable[[], datetime] | None = None,
        proxy_probe: Callable[[], None] | None = None,
        normalize: Callable[[Path, Path], None] = normalize_cover,
    ) -> None:
        if not api_key:
            raise ValueError("缺少 YOUMIND_API_KEY")
        self._api_key = api_key
        self._base_url = base_url.rstrip("/")
        self._proxy = proxy
        self._board_id = board_id or None
        self._timeout_s = timeout_s
        self._poll_interval_s = poll_interval_s
        self._sleep = sleep
        self._monotonic = monotonic
        self._utc_now = utc_now or (lambda: datetime.now(timezone.utc))
        self._normalize = normalize
        using_default_http = post_json is None
        if post_json is None:
            post_json = lambda url, headers, payload: _youmind_post_json(  # noqa: E731
                self._proxy, self._timeout_s, url, headers, payload
            )
        if download is None:
            download = lambda url: _youmind_download(self._proxy, self._timeout_s, url)  # noqa: E731
        self._post_json = post_json
        self._download = download
        self._proxy_probe = (
            proxy_probe
            if proxy_probe is not None
            else (
                lambda: _probe_youmind_proxy(self._proxy)
                if using_default_http else None
            )
        )
        self._proxy_checked = False

    # ---- 内部 ----

    def _headers(self) -> dict[str, str]:
        return {
            "x-api-key": self._api_key,
            "Content-Type": "application/json",
            "x-use-camel-case": "true",
            # youmind.com 前置 Cloudflare 按客户端签名拦截（error 1010），
            # Python-urllib 默认 UA 会被 403，需伪装成浏览器。
            "User-Agent": YOUMIND_USER_AGENT,
        }

    def _api(self, api_name: str, payload: dict[str, Any]) -> dict[str, Any]:
        """POST 一个 openapi 接口；HTTP 错误翻译为 CoverProviderError。

        连接错误/超时（URLError、TimeoutError 等）按原样抛出，
        由调用方决定恢复策略（createChat 的断连即为此类）。
        """
        if not self._proxy_checked:
            try:
                self._proxy_probe()
            except Exception as exc:
                raise CoverProviderError(
                    f"youmind 代理不可用: {exc}",
                    provider="youmind",
                    quota=False,
                ) from exc
            self._proxy_checked = True
        url = f"{self._base_url}/openapi/v1/{api_name}"
        attempts = 1 if api_name == "createChat" else 3
        for attempt in range(attempts):
            try:
                return self._post_json(url, self._headers(), payload)
            except CoverProviderError:
                raise
            except urllib.error.HTTPError as exc:
                body = ""
                try:
                    body = exc.read().decode("utf-8", "replace")
                except Exception:
                    pass
                quota = exc.code in QUOTA_HTTP_CODES or is_quota_error_text(body)
                raise CoverProviderError(
                    f"youmind {api_name} HTTP {exc.code}: {body or exc}",
                    provider="youmind",
                    quota=quota,
                ) from exc
            except (_IncompleteRead, urllib.error.URLError, ssl.SSLError, TimeoutError):
                if attempt + 1 >= attempts:
                    raise
                self._sleep(1 + attempt)
        raise AssertionError("unreachable")

    def _resolve_board_id(self) -> str:
        if self._board_id:
            return self._board_id
        response = self._api("getDefaultBoard", {})
        board_id = response.get("id")
        if not board_id:
            raise CoverProviderError(
                "youmind getDefaultBoard 未返回 board id", provider="youmind", quota=False
            )
        self._board_id = board_id
        return board_id

    def _create_chat(self, board_id: str, prompt: str) -> str:
        try:
            before = self._api(
                "listChats", {"boardId": board_id, "pageSize": 20}
            )
        except CoverProviderError:
            raise
        except Exception as exc:
            raise CoverProviderError(
                f"youmind createChat 前无法读取 chat 基线: {exc}",
                provider="youmind",
                quota=False,
            ) from exc
        before_ids = {
            str(chat.get("id"))
            for chat in (before.get("data") or [])
            if chat.get("id")
        }
        request_started = self._utc_now().astimezone(timezone.utc)
        payload = {
            "boardId": board_id,
            "message": prompt,
            "tools": {"imageGenerate": {"useTool": "required"}},
        }
        try:
            response = self._api("createChat", payload)
            chat_id = response.get("id")
            if chat_id:
                return chat_id
        except CoverProviderError:
            raise  # 额度等明确错误不重试
        except Exception:
            pass  # 网关断连/超时：生成可能在后台继续，按请求窗口关联
        response = self._api("listChats", {"boardId": board_id, "pageSize": 20})
        chats = response.get("data") or []
        recovery_end = self._utc_now().astimezone(timezone.utc)
        matches = []
        for chat in chats:
            chat_id = str(chat.get("id") or "")
            chat_board = (
                chat.get("boardId")
                or chat.get("board_id")
                or (chat.get("board") or {}).get("id")
            )
            created = _parse_iso_utc(chat.get("createdAt") or chat.get("created_at"))
            if (
                chat_id
                and chat_id not in before_ids
                and str(chat_board or "") == board_id
                and created is not None
                and request_started - timedelta(seconds=5) <= created
                and created <= recovery_end + timedelta(minutes=5)
            ):
                matches.append(chat_id)
        if len(matches) != 1:
            raise CoverProviderError(
                "youmind createChat 断连后无法唯一关联新 chat",
                provider="youmind",
                quota=False,
            )
        return matches[0]

    def _wait_completed(self, chat_id: str) -> None:
        deadline = self._monotonic() + self._timeout_s
        while True:
            response = self._api("getChat", {"chatId": chat_id})
            status = response.get("status")
            if status == "completed":
                return
            if status == "errored":
                raise CoverProviderError(
                    "youmind 图片生成失败（chat errored）", provider="youmind", quota=False
                )
            if self._monotonic() >= deadline:
                raise CoverProviderError(
                    f"youmind 等待生成超时（>{self._timeout_s}s）",
                    provider="youmind",
                    quota=False,
                )
            self._sleep(self._poll_interval_s)

    def _extract_image_url(self, chat_id: str, *, max_attempts: int = 3) -> str:
        """从 chat 消息中提取生成图片 URL。

        长提示词下消息较多，图片块可能落在列表靠后位置：pageSize 取 100
        覆盖整页；chat 标记 completed 后图片块偶发延迟写入，未命中时
        轮询重试（间隔 5s，默认 3 次）而非立即报"缺少生成图片"。
        """
        last_error: CoverProviderError | None = None
        for attempt in range(1, max_attempts + 1):
            response = self._api("listMessages", {"chatId": chat_id, "pageSize": 100})
            for message in response.get("messages") or []:
                for block in message.get("blocks") or []:
                    if block.get("toolName") not in YOUMIND_IMAGE_TOOL_NAMES:
                        continue
                    if block.get("status") != "success":
                        continue
                    result = block.get("toolResult") or {}
                    originals = result.get("original_image_urls") or []
                    if originals:
                        return originals[0]
                    fallbacks = result.get("image_urls") or []
                    if fallbacks:
                        return fallbacks[0]
            last_error = CoverProviderError(
                "youmind 响应中缺少生成图片", provider="youmind", quota=False
            )
            if attempt < max_attempts:
                self._sleep(5)
        assert last_error is not None
        raise last_error

    # ---- 公开接口 ----

    def generate_cover(self, prompt: str, target: Path) -> Path:
        board_id = self._resolve_board_id()
        # YouMind 生图没有显式尺寸参数，必须在提示词里锁死画幅与分辨率，
        # 否则模型可能返回方图/小图，过不了 normalize 的 2538x1080 下限。
        sized_prompt = (
            f"{prompt}\n\n"
            "画面要求：21:9 超宽横幅构图，高分辨率（宽度不低于 3360px），"
            "画面中不要出现任何文字、字幕或水印。"
        )
        # 模型偶发忽略画幅要求返回小图：规范化失败时整体重来一次。
        # "缺少生成图片"（chat completed 但工具块未落库）同样重试一次，
        # 避免长提示词下偶发的图片块延迟/丢失直接判失败。
        last_error: CoverProviderError | None = None
        for attempt in (1, 2):
            try:
                return self._generate_once(board_id, sized_prompt, target)
            except CoverProviderError as exc:
                if exc.quota:
                    raise  # 额度错误立即上报，不消耗第二次额度
                last_error = exc
                if attempt == 1 and "规范化失败" not in str(exc) and "缺少生成图片" not in str(exc):
                    raise  # 只有尺寸/图片块类失败值得重试
        raise last_error  # type: ignore[misc]

    def _generate_once(self, board_id: str, sized_prompt: str, target: Path) -> Path:
        chat_id = self._create_chat(board_id, sized_prompt)
        self._wait_completed(chat_id)
        image_url = self._extract_image_url(chat_id)
        try:
            data = self._download(image_url)
        except CoverProviderError:
            raise
        except Exception as exc:
            raise CoverProviderError(
                f"youmind 图片下载失败: {exc}", provider="youmind", quota=False
            ) from exc
        target.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory() as temp_dir:
            source = Path(temp_dir) / "source.png"
            source.write_bytes(data)
            try:
                self._normalize(source, target)
            except Exception as exc:
                raise CoverProviderError(
                    f"youmind 图片规范化失败: {exc}", provider="youmind", quota=False
                ) from exc
        return target


# ========== 多模态兜底渠道（代理侧 ImageGen；env 门控） ==========

class MultimodalCoverClient:
    """第三道兜底：ListenHub/YouMind 双渠道额度均耗尽时，由多模态图像生成器产出封面。

    图像字节由外部命令生成（env MULTIMODAL_COVER_CMD 指定），本类只负责调用与规范化。
    命令契约：`<MULTIMODAL_COVER_CMD> --prompt "<prompt>" --out <tmp.png>`，
    成功退出 0 且 <tmp.png> 存在（>=2538x1080 无文字 PNG）。
    未配置 MULTIMODAL_COVER_CMD 时不注册（build_cover_client_from_env 跳过），零行为变化。
    一旦配置，FallbackCoverClient 自然落到本渠道，封面兜底全自动、无需代理介入。
    """

    def __init__(
        self,
        *,
        command: str,
        normalize: Callable[[Path, Path], None] = normalize_cover,
    ) -> None:
        if not command.strip():
            raise ValueError("缺少 MULTIMODAL_COVER_CMD")
        self._command = command
        self._normalize = normalize

    def generate_cover(self, prompt: str, target: Path) -> Path:
        target.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory() as temp_dir:
            source = Path(temp_dir) / "source.png"
            argv = shlex.split(self._command) + ["--prompt", prompt, "--out", str(source)]
            try:
                proc = subprocess.run(argv, capture_output=True, timeout=600)
            except (OSError, subprocess.SubprocessError) as exc:
                raise CoverProviderError(
                    f"multimodal 命令执行失败: {exc}", provider="multimodal", quota=False
                ) from exc
            if proc.returncode != 0:
                stderr = (proc.stderr or b"").decode("utf-8", "replace")[:300]
                raise CoverProviderError(
                    f"multimodal 命令返回 {proc.returncode}: {stderr}",
                    provider="multimodal",
                    quota=False,
                )
            if not source.exists():
                raise CoverProviderError(
                    "multimodal 命令未产出图片", provider="multimodal", quota=False
                )
            self._normalize(source, target)
        return target


# ========== 多渠道故障转移 ==========

def _parse_iso_local(value: Any) -> datetime | None:
    """解析 ISO 时间（容忍 Z / 偏移 / naive），统一转为本地 aware，失败返回 None。"""
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except (ValueError, TypeError):
        return None
    return parsed.astimezone()  # naive 按本地时间解释


def _parse_iso_utc(value: Any) -> datetime | None:
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except (ValueError, TypeError):
        return None
    if parsed.tzinfo is None:
        parsed = parsed.astimezone()
    return parsed.astimezone(timezone.utc)


def _next_month_start(now: datetime) -> datetime:
    """次月 1 日 00:00（本地）——ListenHub 为月度额度。"""
    if now.month == 12:
        return now.replace(year=now.year + 1, month=1, day=1, hour=0, minute=0, second=0, microsecond=0)
    return now.replace(month=now.month + 1, day=1, hour=0, minute=0, second=0, microsecond=0)


def _next_midnight_plus_hour(now: datetime) -> datetime:
    """次日 01:00（本地）——YouMind 为日额度，过午夜再加 1 小时缓冲。"""
    return (now + timedelta(days=1)).replace(hour=1, minute=0, second=0, microsecond=0)


class FallbackCoverClient:
    """按顺序尝试多个封面渠道；额度耗尽的渠道记录 exhausted_until 并在到期前跳过。

    只捕获 CoverProviderError：渠道实现应把可预期错误翻译成该类型；
    未包装的原生异常（编程错误、测试桩等）直接向上抛，不做跨渠道吞没。
    """

    def __init__(
        self,
        providers: list[tuple[str, Any]],
        state_path: Path,
        *,
        now: Callable[[], datetime] | None = None,
    ) -> None:
        if not providers:
            raise ValueError("FallbackCoverClient 至少需要一个渠道")
        self._providers = list(providers)
        self._state_path = Path(state_path)
        self._now = now or (lambda: datetime.now().astimezone())

    # ---- 状态持久化 ----

    @property
    def _lock_path(self) -> Path:
        return self._state_path.with_name(f"{self._state_path.name}.lock")

    @contextmanager
    def _state_lock(self):
        self._lock_path.parent.mkdir(parents=True, exist_ok=True)
        with self._lock_path.open("a+", encoding="utf-8") as handle:
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)

    def _load_state(self) -> dict[str, Any]:
        try:
            state = json.loads(self._state_path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return {"providers": {}}
        except (OSError, UnicodeError, json.JSONDecodeError) as exc:
            raise CoverProviderStateError(
                f"封面渠道状态损坏: {self._state_path}"
            ) from exc
        if not isinstance(state, dict) or not isinstance(
            state.get("providers", {}), dict
        ):
            raise CoverProviderStateError(
                f"封面渠道状态结构无效: {self._state_path}"
            )
        state.setdefault("providers", {})
        return state

    def _save_state(self, state: dict[str, Any]) -> None:
        self._state_path.parent.mkdir(parents=True, exist_ok=True)
        temp_path = None
        try:
            with tempfile.NamedTemporaryFile(
                mode="w",
                encoding="utf-8",
                dir=self._state_path.parent,
                prefix=f".{self._state_path.name}.",
                suffix=".tmp",
                delete=False,
            ) as temp:
                temp_path = Path(temp.name)
                json.dump(state, temp, ensure_ascii=False, indent=2)
                temp.flush()
                os.fsync(temp.fileno())
            os.replace(temp_path, self._state_path)
            temp_path = None
            directory_fd = os.open(self._state_path.parent, os.O_RDONLY)
            try:
                os.fsync(directory_fd)
            finally:
                os.close(directory_fd)
        finally:
            if temp_path is not None:
                temp_path.unlink(missing_ok=True)

    def _read_state(self) -> dict[str, Any]:
        with self._state_lock():
            return self._load_state()

    def _update_provider(self, name: str, record: dict | None) -> None:
        with self._state_lock():
            state = self._load_state()
            if record is None:
                state["providers"].pop(name, None)
            else:
                state["providers"][name] = record
            self._save_state(state)

    @staticmethod
    def _exhausted_until(name: str, now: datetime) -> datetime:
        if name == "listenhub":
            return _next_month_start(now)
        return _next_midnight_plus_hour(now)

    # ---- 公开接口 ----

    def generate_cover(self, prompt: str, target: Path) -> Path:
        now = self._now()
        if now.tzinfo is None:
            now = now.astimezone()
        else:
            now = now.astimezone()
        errors: list[CoverProviderError] = []
        quota_seen = False

        for name, client in self._providers:
            state = self._read_state()
            record = state["providers"].get(name) or {}
            until = _parse_iso_local(record.get("exhausted_until"))
            if until is not None and until > now:
                quota_seen = True
                print(f"  [封面] 跳过 {name}（额度恢复期至 {until.isoformat()}）", flush=True)
                continue
            try:
                result = client.generate_cover(prompt, target)
            except CoverProviderError as exc:
                errors.append(exc)
                if exc.quota:
                    quota_seen = True
                    exhausted_until = self._exhausted_until(name, now)
                    self._update_provider(
                        name,
                        {"exhausted_until": exhausted_until.isoformat()},
                    )
                    print(
                        f"  [封面] {name} 额度耗尽，恢复期至 {exhausted_until.isoformat()}，切换下一渠道",
                        flush=True,
                    )
                else:
                    print(f"  [封面] {name} 失败（{exc}），切换下一渠道", flush=True)
                continue
            # 成功：清除该渠道的额度记录
            if record:
                self._update_provider(name, None)
            return result

        if quota_seen:
            detail = "; ".join(f"{exc.provider}: {exc}" for exc in errors)
            raise CoverProviderError(
                f"所有封面渠道额度耗尽（insufficient_quota）：{detail}",
                provider="all",
                quota=True,
            )
        if errors:
            raise errors[-1]
        raise CoverProviderError("没有可用封面渠道", provider="all", quota=False)


# ========== 环境变量装配 ==========

def build_cover_client_from_env(
    env: Any = None,
    state_path: Path | None = None,
) -> Any:
    """按环境变量装配封面渠道。

    - 配置了哪个 key 就装配哪个渠道；COVER_PROVIDER_ORDER 控制顺序
      （逗号分隔，默认 listenhub,youmind），未知名称忽略。
    - 只配了一个渠道：直接返回该渠道（不包 Fallback）。
    - 配了多个：返回 FallbackCoverClient，状态持久化到 state_path
      （默认仓库根 .ordo/cover_provider_state.json）。
    - 一个都没配：ValueError。
    """
    if env is None:
        env = os.environ

    def _get(key: str, default: str = "") -> str:
        value = env.get(key)  # type: ignore[union-attr]
        if value is None or not str(value).strip():
            return default
        return str(value).strip()

    builders: dict[str, Callable[[], Any]] = {}

    listenhub_key = _get("LISTENHUB_API_KEY")
    if listenhub_key:
        def _build_listenhub() -> ListenHubCoverClient:
            base = _get("LISTENHUB_IMAGE_BASE_URL", "https://api.marswave.ai/openapi/v1")
            return ListenHubCoverClient(
                api_key=listenhub_key,
                endpoint=base + "/images/generation",
                provider=_get("LISTENHUB_IMAGE_PROVIDER", "openai"),
                model=_get("LISTENHUB_IMAGE_MODEL", "gpt-image-2"),
                image_size=_get("LISTENHUB_IMAGE_SIZE", "4K"),
                aspect_ratio=_get("LISTENHUB_IMAGE_ASPECT_RATIO", "21:9"),
            )

        builders["listenhub"] = _build_listenhub

    youmind_key = _get("YOUMIND_API_KEY")
    if youmind_key:
        def _build_youmind() -> YouMindCoverClient:
            return YouMindCoverClient(
                api_key=youmind_key,
                proxy=_get("YOUMIND_PROXY", YOUMIND_DEFAULT_PROXY),
                board_id=_get("YOUMIND_BOARD_ID") or None,
            )

        builders["youmind"] = _build_youmind

    multimodal_cmd = _get("MULTIMODAL_COVER_CMD")
    if multimodal_cmd:
        def _build_multimodal() -> MultimodalCoverClient:
            return MultimodalCoverClient(command=multimodal_cmd)

        builders["multimodal"] = _build_multimodal

    if not builders:
        raise ValueError("未配置任何封面渠道：缺少 LISTENHUB_API_KEY / YOUMIND_API_KEY")

    order = [
        name.strip()
        for name in _get("COVER_PROVIDER_ORDER", "listenhub,youmind,multimodal").split(",")
        if name.strip()
    ]
    names = [name for name in order if name in builders]
    names += [name for name in builders if name not in names]

    clients = [(name, builders[name]()) for name in names]
    if len(clients) == 1:
        return clients[0][1]
    if state_path is None:
        # 2026-08-14 自动化代理 修复：默认状态必须落在仓库根 .ordo（与 wechat_publisher
        # 显式传入的 scribe_root/.ordo 一致）。此前默认解析到 shared/.ordo，
        # 与真实额度状态文件分家——额度耗尽记录永远读不到，每次运行都重撞
        # 已耗尽渠道，导致「双渠道切换失效」的告警刷屏。
        state_path = (
            Path(__file__).resolve().parent.parent / ".ordo" / "cover_provider_state.json"
        )
    return FallbackCoverClient(clients, state_path)


def default_provider_state_path() -> Path:
    """统一封面渠道状态文件路径（仓库根 .ordo）。"""
    return Path(__file__).resolve().parent.parent / ".ordo" / "cover_provider_state.json"


def all_channels_exhausted(state_path: Path | None = None) -> list[str]:
    """返回「所有已配置渠道均处于额度恢复期内」的渠道名列表（2026-08-14 自动化代理）。

    单渠道耗尽不告警（另一渠道自动接管）；全部耗尽才值得人工注意。
    读取失败或未配置任何渠道时返回空列表。
    """
    try:
        configured = [
            name
            for name, key in (("youmind", "YOUMIND_API_KEY"), ("listenhub", "LISTENHUB_API_KEY"))
            if str(os.environ.get(key, "")).strip()
        ]
        if not configured:
            return []
        path = Path(state_path) if state_path else default_provider_state_path()
        data = json.loads(path.read_text(encoding="utf-8"))
        records = (data or {}).get("providers", {})
        now = datetime.now().astimezone()
        exhausted = []
        for name in configured:
            until = _parse_iso_local((records.get(name) or {}).get("exhausted_until"))
            if until is not None and until > now:
                exhausted.append(name)
        return exhausted if len(exhausted) == len(configured) else []
    except Exception:
        return []
