"""兼容 shim：cover_generation 已迁移到 shared/cover_generation.py。

ordo-publish 的 wechat_publisher.py 通过 `import cover_generation`（根目录）
访问本模块。迁移后本文件转发到 shared.cover_generation，保持跨仓库兼容。
"""
from shared.cover_generation import *  # noqa: F401,F403
from shared.cover_generation import (  # noqa: F401
    CoverProviderError,
    build_cover_client_from_env,
)
