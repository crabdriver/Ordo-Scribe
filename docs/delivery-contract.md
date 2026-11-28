# 交付协议 v1

两仓通过同一生产根下的文件交换。Scribe 生产和封存，ordo-publish 写平台核验结果。默认新根为 `outputs/wendao`；旧生产根的文章与回执不进入新任务。

| 凭据 | 路径 | 写者与含义 |
| --- | --- | --- |
| DailyIntent | `.ordo/daily_intents/YYYY-MM-DD.json` | Scribe 创建当日预期，Publish 更新核验集合 |
| ScribeReceipt | `.ordo/receipts/scribe/YYYY-MM-DD/article_id.json` | Scribe 已校验并密封包 |
| PublishReceipt | `.ordo/receipts/publish/YYYY-MM-DD/article_id.json` | Publish 已取得匹配的微信草稿证据 |

## 每天两篇

新任务开始调用 `start_daily_intent(..., min_verified_articles=2)`。`article_ids` 累计当日已封存且必需的文章；`verified_article_ids` 保存微信核验集合。最低篇数取显式计划篇数、必需文章数和 1 的最大值；后续注册第一篇不能降为 1。

发布端必须同时验证必需集合完整和最低篇数达标。第一篇封存并核验后仍未完成；第二篇封存但尚未核验时仍未完成。新增必需文章或提高最低篇数会重新打开未满足的整日状态，同时保留已有核验记录。迟到的生产失败不得覆盖完整的微信核验终态。

DailyIntent 的微信终态仅表示微信草稿已齐。知乎、今日头条、一点资讯、哔哩哔哩、简书正式发表及其证据由发布端各平台记录负责；不能拿微信终态代表六个平台全部完成。

## 包与字段

- 三类凭据 `schema_version=1`，`date` 对应上海业务日；文章身份是稳定 `article_id`。
- 包保留 `package_version=1`、标题、`auto_publish`、审批状态/版本/正文摘要、封面/HTML/预览路径及六平台封面映射。
- 最终正文非空、审批状态 passed 且摘要匹配。格式不强制加粗或固定标题层级。
- 只有 readiness gate 可写 ready：有效审批、完整资源与有效包摘要缺一不可。
- 封面封存前与 Publish 使用同一技术门槛：PNG、2538x1080、最多 5 MB、可解析且描述为 sRGB 的 ICC；按发布端相同的边缘/灰度统计拒绝低细节占位图。该检查不证明画面质量或无文字，不能替代内容审查。跨仓回归直接调用发布端实际校验器，防止上游 ready、下游拒收。
- `package_hash` 绑定 metadata/body/wechat_html/cover，不含预览文件字节与 ready 标记，不是带密钥签名。
- ScribeReceipt 含 title、`quality_status=passed`、`status=PACKAGE_SEALED`、资源路径、时间及 `generation_contract_hash`。
- `generation_contract_hash` 标识本次创作输入与配置，不能替代包摘要。历史值仍可由技术解析器读取，但新写作器不调用旧热点合同函数。
- 新封面记录 `cover-plan.json` 与 `prompts/01-cover.md`，方案输入摘要绑定已审全文、主旨及创作合同；元数据 `cover_prompt_sha256` 绑定实际生图提示词。创作合同同时纳入宝玉版本、使用的风格参考、配置与图片技术合同。Scribe 重试核对记录；Publish 的既有校验仍针对元数据和成品包，不独立检查策划文件，也不以提示词证明图片内容符合要求。
- PublishReceipt 含远端草稿 ID、正文指纹、核验时间、证据和 `status=WECHAT_DRAFT_VERIFIED`；证据必须匹配文章身份、标题及正文。未登记文章必须拒绝。

两仓修改 DailyIntent 共用 `.ordo/daily_intents/.YYYY-MM-DD.lock` 的 flock；原子替换防半文件，锁防丢更新。缺资料、空清单、半包或未知远端状态不能被补成成功。

## 验证

```bash
python -m pytest -q --no-cov tests/test_delivery_consumers.py tests/test_daily_delivery.py tests/test_package_readiness.py
```

跨仓用例从相邻 ordo-publish 读取真实回执函数和 Guard 解析器，在临时目录验证两篇要求、部分核验、新增文章、迟到失败与版本拒绝。所有平台证据为测试替身，不代表真实发表。独立导出需包含发布仓对应只读源码快照；协议变化须同时更新两端及回归。
