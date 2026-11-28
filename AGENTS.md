# Ordo Scribe

此仓库为开源归档。入口、配置和验证命令见 [README](README.md)。

- 每日写作入口为 tools/run_harness_daily.py，PDF 翻译入口为 tools/run_medium_translation.py。
- 入口加载 .env。库导入保持无副作用，测试隔离外部网络。
- 保留业务日、互斥锁、原子写盘、退稿拦截及正文终审摘要与封存校验。
- Scribe 制作封存包。平台投递由另行配置的兼容发布端完成，协议见 [交付说明](docs/delivery-contract.md)。
- 本地资料、生成内容、生产状态、账号配置和凭据放在 Git 忽略的路径中。
