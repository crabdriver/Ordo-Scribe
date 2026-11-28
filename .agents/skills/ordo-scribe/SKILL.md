---
name: ordo-scribe
description: 在 Ordo Scribe 中制作文章与 Medium PDF 译文，并完成审校、配图、排版和封存。
---

每日文章用 tools/run_harness_daily.py。按 [每日流程](../../../docs/harness-automation.md) 只读使用自备的资料，先固定主旨，再查证新闻并制作封存包。

PDF 翻译用 tools/run_medium_translation.py，流程见 [英文文章处理](../../../docs/medium-translation.md)。

两条制作入口均不执行发表。正文有修改时重新完整终审，封存由就绪校验控制。
