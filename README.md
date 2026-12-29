# ECNU API Agent Skill

[English](#english) · 中文

面向华东师范大学大模型开放平台（ChatECNU）的非官方 Agent Skill。
帮助编程 Agent 发现可用能力、适配现有项目，并排查 SDK、官方说明和实际服务之间的差异。

## 安装与使用

```bash
npx skills add JJasonSun/ecnu-api
```

用 `npx skills update -p ecnu-api` 更新项目安装的版本，全局安装则将 `-p` 换成 `-g`。

> 用 $ecnu-api 看看学校有哪些接口适合给学生反馈分类，只有少数结果需要生成解释。

> 用 $ecnu-api 检查现有检索项目。保留文本索引，看看能否让候选页的图片参与排序。只分析，不调用 API。

接入代码可以离线编写。保留客户端现有的凭据配置。示例和实测脚本通过 `ECNU_API_KEY` 读取密钥。
请勿在对话或仓库中暴露密钥、私人输入和原始响应。

## 官方文档与项目实践

[官方文档](https://developer.ecnu.edu.cn/vitepress/llm/model.html)定义平台支持的接口。
[Skill 入口](SKILL.md)按任务指向相应页面和本地经验。

- [模型选择](references/models.md)说明不同能力如何配合，以及何时可以省去额外调用。
- [接入示例](references/examples.md)和[工程实践](references/engineering.md)覆盖协议差异、计费和请求失败后的处理。
- [迁移检查](references/audit.md)和[排障](references/troubleshooting.md)帮助定位已有项目中的问题。实测观察附日期和复现用例，维护约定见 [AGENTS.md](AGENTS.md)。

本社区项目与华东师范大学无隶属关系，未获学校官方背书。

---

## English

An unofficial Agent Skill for the ECNU / ChatECNU LLM Open Platform.
Discover available capabilities, adapt an existing application and diagnose
differences between SDK behavior, ECNU documentation and the live service.

```bash
npx skills add JJasonSun/ecnu-api
```

Run `npx skills update -p ecnu-api` for a project install. Use `-g` for a global install.

> Use $ecnu-api to classify feedback with a fixed set of labels. Only a few cases need a written explanation.

> Use $ecnu-api to check whether images could improve ranking while keeping our existing text index. No live calls.

Write code offline. Keep the client's credential settings. Examples and live checks
read `ECNU_API_KEY`. Keep credentials, private inputs and raw responses out of chat and Git.

[ECNU documentation](https://developer.ecnu.edu.cn/vitepress/llm/model.html)
defines supported behavior. [Start here](SKILL.md) for [model choices](references/models.md),
[recipes](references/examples.md), [engineering tradeoffs](references/engineering.md),
[migrations](references/audit.md) and [dated observations](references/troubleshooting.md)
with reproducible checks. See [maintainer guidance](AGENTS.md).

This community project is independent of East China Normal University and has no official endorsement.
