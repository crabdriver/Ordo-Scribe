# 英文文章处理

将有权处理的英文 PDF 放入仓库根目录下的 medium-pdfs/。入口只扫描该目录顶层 PDF，忽略符号链接。发现同名中文稿时默认为 existing_draft，显式接管前保留原稿。原件、成稿和运行记录由收件目录的 Git 忽略规则保护。

## 自动制作

```bash
# 只读扫描：零写盘、零模型请求
python tools/run_medium_translation.py --scan
# 每轮最多处理两份；新件优先，再重试失败检查点
python tools/run_medium_translation.py --limit 2
# 用户明确授权接管既有译稿，并准备好 PDF/图表核对凭据后使用
python tools/run_medium_translation.py --adopt-existing --limit 5
```

显式接管仍保留原稿，生产副本放入各自 `production/<SHA-256>/`。须先在该目录准备 `adoption.json` 和 `source-reviewed.txt`，绑定原 PDF、原中文稿、提取全文及逐项核对过的内嵌图片摘要；图片信息需补充完整转录或保留原图并在正文解释。原资源复制到新包并核对摘要，随后重新全文终审，正文有改动就再审。没有这些凭据不得用参数绕过图片检查。

安装项目依赖（含 `pypdf>=6,<7`）后即可运行。脚本从仓库 `.env` 加载现有 `CONTENT_LLM_*` 和封面渠道，不在 import 时加载配置；全文翻译/审核提示词独立位于 `prompts/medium/`，不使用问道文章提示词。

翻译链使用 DeepSeek 官方 `thinking: disabled` 请求方式，仍对照全文独立终审；避免扩展思考消耗输出预算却没有成稿。该选项只由翻译客户端显式传入，不改变问道客户端的默认设置。若上游以 `finish_reason=length` 截断，公共客户端明确报错，不能把空内容或半份结果当成功。JSON 可解析外层代码围栏，但作者、正文、审核结果及摘要门禁不放宽。

PDF 最后修改超过120秒且读取前后大小/修改时间一致才收件。以文件内容 SHA-256 去重，同件改名不重译；相同文件名的新内容有独立身份。队列使用 flock 和原子写盘；正文全文审核通过才开始封面策划、生图、排版及封存。重试复用已审全文和封面方案；输入、模型、提示词或封面合同变化时阻断已有检查点，不能静默覆盖。三轮失败转 `needs_review`，等待人工核对，不无限消耗额度，也不阻塞后来的新件。

当前自动提取接受可完整提取文字的 PDF：加密、整页无文字、作者无法验证、全文超过60000字符阻断，保留原件供人工核对/OCR/拆分。PDF 内嵌图片不阻断：优先取第一张图裁成公众号封面（PNG 2538x1080、sRGB），无图时回退现有封面生图流程；图片不参与正文翻译，图片内的文字内容不当作正文。自动终审是模型逐段审核，不代表人工认可。

私有运行文件：

- `.automation/state.json`：按 SHA-256 保存尝试次数、原文件名、检查点、失败原因和制作状态。
- `production/<SHA-256>/source.txt`、`review.json`、`contract.json`：提取全文、逐次审核和输入配置摘要。
- `production/<SHA-256>/润色/medium-<SHA-256>.md` 及 `assets/medium-<SHA-256>/`：完整包、封面、封面方案、公众号 HTML 和预览。
- 每份 `production/<SHA-256>/` 自成生产根，登记独立 DailyIntent/ScribeReceipt，最低一篇；不进入问道生产根，不占用每日两篇。
- `.automation/handoff.json`：仅引用重新校验过的封存包与摘要，供 Publish 接入独立账号路由。`sealed` 只表示制作完成。
- `.automation/wechat-medium/route.json`：已实测账号的显式路由；启用时把账号名称、AppID 和 `draft` 模式写入交接清单。不在 Scribe 中读取发布密钥或调用微信 API。
- `.automation/wechat-medium/publish-state.json`：Publish 的独立投递状态；`started`/`submitted_unverified` 只核验、不重投，成功时写对应生产根的 PublishReceipt。

需恢复 `needs_review` 时，先查明原因并核对原件/检查点；在持有同一队列锁时修复记录。没有自动强制重译或绕过审核选项。

## 成稿要求

- 忠实、完整地表达原文，保留原有段落、论述及引文；中文自然可读，不套用问道创作、新闻改写或压缩表达规则。
- 核对原作者并记入 frontmatter；正文末尾不加作者署名。缺页、文字无法识别或作者不明时，先核实，不补造。
- 面向读者只呈现文章标题和正文。不添加“转载”“翻译”、译者、使用工具等说明，也不添加导语、总结或引导关注的话术。
- 超链接与营销内容一律不保留：正文里不出现 Markdown 链接或裸网址；作者自我介绍、请喝咖啡/打赏、订阅关注引导、鼓掌点赞留言请求、感谢阅读类结束语、作者末署名全部删除。提示词负责要求，写盘前由 `strip_links()` 和 `strip_promotions()` 兜底剥离；删这些不算漏译。
- 参考文献段落同样整段删除：`## 参考文献`/`参考资料`/`References`/`Sources`/`延伸阅读` 标题及其下方列表由 `strip_references()` 剥离；正文里的引号引文和小标题保留，删参考文献不算漏译。
- 去掉网页导航、平台页眉页脚和末尾赞赏/订阅推广；保留原文实质内容和正文中必要的出处信息。
- PDF 与核验依据留在内部文件中，不把处理记录插入成稿。

## 排版与预览

中文稿完成后，复用 `ordo_scribe.formatting.renderer.render_article_assets`；不在 Publish 中重建排版。默认使用 `gzh-zen-whitespace` 主题，不修改主题或文章内容。每篇资源放在 `medium-pdfs/assets/<原文件名>/`，其中 `article.wechat.html` 是公众号正文片段，`preview.html` 是本地预览。

例如在 Scribe 仓库根执行（仅本地渲染，不调用微信 API）：

```bash
python - <<'PY'
from pathlib import Path
from ordo_scribe.formatting.renderer import render_article_assets

source = Path('medium-pdfs/example-article.zh-CN.md')
name = source.name.removesuffix('.zh-CN.md')
render_article_assets(
    source.read_text(encoding='utf-8'),
    'gzh-zen-whitespace',
    source.parent / 'assets' / name,
)
PY
```

对照 PDF 核对完整性，再查看手机宽度下的字体、段距、引用和署名。HTML/预览不代表已封存、已获准发布或已送达平台。

## 交付给发布端

可选编排入口 tools/run_medium_pipeline.py 需要同级兼容 ordo-publish 仓库，也可用 --publish-repo 指定位置。先运行 --check 查看队列和发布条件。平台投递由发布端执行，需持有明确授权并验证账号路由。微信路由仅使用 draft 模式；其他平台由发布端配置。调度提示词示例见 [Harness 任务模板](../prompts/medium/harness-task.txt)。
