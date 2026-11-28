# 测试策略

## 运行与范围

统一使用项目 Python 3.12。定向回归关闭全局覆盖率门禁，全量必须同时通过全局和关键模块门禁：

```bash
python -m pytest -q --no-cov tests/test_wendao_writer.py
python -m pytest -q
python tools/maintenance/coverage_gate.py
```

全量范围为 `shared`、`ordo_scribe`，门槛 80%。关键地板按 `tools/maintenance/coverage_gate.py` 的完整路径检查：delivery 72%、readiness 83%、cover_generation 78%、llm 72%、新 writer 75%、cover_design 85%。旧创作模块删除后不再计算旧工作流地板；保留模块不能降低门槛。tools 的行为由入口用例验证。

## 修改方法

缺陷和关键行为先 RED→最小实现→GREEN；RED 必须对应真实缺失或错误行为。纯重构先记录基线再复跑，不人为制造失败。文档修改核对路径、命令及现有契约测试即可。

复用 pytest、fixtures、hypothesis；测试应检验外部可观察结果，不 mock 被测对象、不写恒真断言、不复制实现作为期望。局部通过不代表全量通过，更不代表真实生成或发表完成。

## 隔离

`tests/conftest.py` 默认关闭飞书，并阻断未 mock 的 Python DNS 与 TCP。模型、HTTP、封面与外部命令均在边界 fake/mock；状态和产物只写临时目录。库导入不读生产 `.env`，CLI 先载配置再确定路径。

`faulthandler_timeout=45` 输出卡顿堆栈；先定位漏 mock、锁或依赖，不重跑付费服务。外部命令不在 Python socket 护栏内，必须显式替身。

## 重点行为

- 新计划：当日、资料指纹、准确章节/观点引用、可复核热点出处、两个不同选题；无效输入不生成文章。
- 新写作器：润色后完整审核、有界返修、失败状态、封面恢复、相同计划重跑不重复生成、计划变化和包篡改不静默覆盖。
- 审批与封存：审核 JSON 严格解析；修改正文使审批失效；资源齐全、路径受限、尺寸与包摘要正确；实际 Publish 校验器交叉验证封面 ICC、低细节拒收及完整包可接收。
- 每日交付：最低两篇不被第一篇注册覆盖，半包/部分核验不成功；已有证据保留、跨仓锁防丢更新。
- 存储与渲染：原子替换失败保留旧文件；frontmatter 往返、重复键和极端输入；HTML/预览与主题可解析。
- 封面客户端：渠道错误、额度退避、状态损坏、网络结果和图片规范化，全部离线。
- 宝玉封面策划：阅读全文、选项约束、无效方案阻断生图、完整提示词先落盘、跨 JSON 往返的稳定摘要、失败复用与记录篡改拒绝；配置和所用参考绑定创作合同。假图只验证工程链路，不证明审美效果。

`tests/test_delivery_consumers.py` 调用相邻发布仓的真实回执函数与 Guard 解析器；只读源码、只写临时文件，不调用平台。技术合同见 [交付协议](delivery-contract.md)。

hypothesis 默认 profile 为 `max_examples=100`、`deadline=5000ms`、`derandomize=True`。属性测试保留在纯函数：frontmatter、审核协议、JSON/LLM 解析。不对外网或模型生成做随机质量结论。

每次报告记录命令、结果和未决项，历史测试数不写入现役规则。源文件中的私有数据不复制到测试或报告。
