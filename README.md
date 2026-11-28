# Ordo Scribe

面向中文文章的制作工具，包含资料驱动写作、Medium PDF 翻译、审校、封面生成、公众号 HTML 排版和交付包校验。此仓库是停用后的开源归档。运行下列命令前，由使用者准备自己的资料、配置和账号。

## 安装

需要 Python 3.10+ 和支持 flock 的系统（如 macOS 或 Linux）。从仓库根目录运行。

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -e '.[test]'
cp .env.example .env
```

模型和封面服务配置见 [.env.example](.env.example)。初次验证可运行离线测试。

## 每日文章与 PDF 翻译

- 将有权使用的材料放入资料库/观点.md。公开的 [资料格式示例](资料库/观点.example.md) 展示可定位的标题和列表结构。
- 每日流程先固定两篇主旨，再补充已查证的新闻。输出默认放在 outputs/wendao，可用 --root 指定其他目录。选题、计划格式及命令见 [每日文章创作流程](docs/harness-automation.md)。
- 将有权处理的 PDF 放入 medium-pdfs/，运行 python tools/run_medium_translation.py --scan 检查队列。翻译、排版预览和接管已有译稿见 [英文文章处理](docs/medium-translation.md)。
- 两条制作入口都只生成封存包。可选的 Medium 编排脚本需要独立部署兼容发布端并配置账号，运行方式见交付文档。

## 封面与封存包

所有平台共用 `assets/<article_id>/cover.png`：PNG、sRGB，精确 `2538x1080`，比例 `2.35:1`，不超过 `5 MB`。中央 `1920x1080` 为安全区，核心主体放在中央约 `1600x800`，左右各 `309 px` 保留可裁剪背景，主体距左右边缘至少 `350 px`。封面不出现标题、Logo、水印或其他文字；源图不足目标尺寸时禁止放大。详细规格见 [封面要求](prompts/generate_cover.md)。

封面采用宝玉 `baoyu-cover-image` 的视觉参考，通过 `ordo_scribe/cover_design.py` 接入现役 Python 写作器。终审后，DeepSeek 根据完整文章策划画面；默认从视觉隐喻/叙事场景、暖色/雅致/复古配色、手绘/绘画/丝网印刷笔触中选一组，全部无字。配置在 `prompts/wendao/cover-settings.json`，策划要求在同目录 `cover-design.md`。

上游固定为 MIT 授权的 [JimLiu/baoyu-skills](https://github.com/JimLiu/baoyu-skills/tree/1567581c26ec29f4216c6e6835415bf30343b0e3/skills/baoyu-cover-image)，完整参考与许可证保存在 `vendor/baoyu-cover-image/`。这里只适配其视觉策划方法，不执行上游交互式工作流；自动任务不逐次确认、不依赖 Codex 工具，也不另开生图渠道。每篇增加一次现有 `CONTENT_LLM_*` 客户端调用。

生图前保存 `assets/<article_id>/cover-plan.json` 和 `assets/<article_id>/prompts/01-cover.md`，后者是传给生图服务的完整提示词。配置、所用上游参考和技术规格均进入创作摘要；重试复用匹配的方案和已审正文，记录缺失或被修改则保留现场。封面由 `shared/cover_generation.py` 按现有渠道生成和规范化。HTML 使用固定配置的合法主题；排版不再决定文章应当怎样写。

新包先写 `publish_ready: false`。最后一次正文修改须经过终审，审批摘要绑定正文；封面失败、审批无效或任一资源缺失均保持未就绪。`prepare_and_mark_ready` 渲染 HTML/预览并验证资源，最后计算 `package_hash` 并写 `publish_ready: true`。

`package_hash` 使用 SHA256 校验元数据、正文、微信 HTML 和封面；不包含预览文件字节及 `publish_ready`。标题最多 30 字。正文不要求固定标题层级或强制加粗。封存后正文变化会使审批失效，不能只补一个哈希。

每日两篇均封存并登记，才算 Scribe 完成。微信草稿和其余平台的真实发表由发布端分别核验；详见 [交付协议](docs/delivery-contract.md)。

## 离线验证

```bash
python -m pytest -q
python tools/maintenance/coverage_gate.py
```

独立克隆会跳过需要同级 ordo-publish 源码的跨仓回归。[测试策略](docs/testing_strategy.md)说明隔离方式。

## 许可证

Ordo Scribe 按 AGPL-3.0-or-later 发布。宝玉封面设计参考沿用其 [MIT 许可证](vendor/baoyu-cover-image/LICENSE)。六款 gzh-* 主题基于甲木（Jiamu）与摸鱼小李（Moyu Xiaoli）的主题色板和排版，并适配为 Ordo JSON 主题。上游同样按 AGPL-3.0-or-later 授权。版权 © 2026 Jiamu 与 Moyu Xiaoli。[项目许可证](LICENSE)、[主题上游许可](https://github.com/isjiamu/gzh-design-skill/blob/750a50dffdc4abb5e853b98136dad13a57e64ce3/LICENSE)。
