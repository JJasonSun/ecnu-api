# ECNU API Agent Skill

中文 · [English](#english)

面向华东师范大学大模型开放平台（ChatECNU）的非官方 Agent Skill。
结合官方文档和接口实测，帮助编程 Agent 选择模型与接口、减少多余调用、排查接入问题。

## 能帮你做什么

**作业截图分类**

> 用 `$ecnu-api` 帮我选接口。128 份作业截图要分别判断有无标题、属于哪个学科，只有少数需要解释。要调用几次？

[`ecnu-decision`](https://developer.ecnu.edu.cn/vitepress/llm/api/decision.html) 可以直接看图，省去 OCR。每份作业一次请求回答两题，共 **128 次**。需要解释时再调用对话模型。

**课件搜索排序**

> 文本检索能找到相关课件，但图表页排名靠后。用 `$ecnu-api` 看看能否让截图参与排序。只分析，不调用 API。

可以保留文本索引，让 [`ecnu-rerank-vl`](https://developer.ecnu.edu.cn/vitepress/llm/api/rerank.html) 根据截图重排候选页。若目标页没进入候选集，重排也找不回它，需要先调整检索方式。

## 安装与使用

```bash
npx skills add JJasonSun/ecnu-api
```

安装后，在支持 Skills 的 Agent 中试用上面的提示词。项目内更新用 `npx skills update -p ecnu-api`，全局更新将 `-p` 换成 `-g`。

分析方案、编写代码无需密钥。保留客户端现有的凭据配置。示例和实测脚本从 `ECNU_API_KEY` 读取令牌，联网调用可能消耗额度。
请勿在对话或仓库中暴露密钥、私人输入和原始响应。

## 官方文档与实测验证

| 想确认什么 | 去哪里看 |
|---|---|
| 平台支持什么 | 从 [Skill 入口](SKILL.md) 按任务查找[官方文档](https://developer.ecnu.edu.cn/vitepress/llm/model.html) |
| 接口实测表现如何 | 查看[带日期的记录和复现用例](references/troubleshooting.md) |
| 当前项目为什么出错 | 对照[接入示例](references/examples.md)，检查客户端实际发出的请求和收到的响应 |

在 Skill 目录运行以下命令，无需密钥即可离线查看用例、检查目的和预估额度。

```bash
python scripts/smoke_test.py --list
```

[模型选择](references/models.md) · [工程实践](references/engineering.md) · [迁移检查](references/audit.md) · [维护约定](AGENTS.md)

本社区项目与华东师范大学无隶属关系，未获学校官方背书。

---

## English

An unofficial Agent Skill for the ECNU / ChatECNU LLM Open Platform.
It uses ECNU docs and live test results to help coding agents choose models and endpoints, avoid unnecessary calls and debug integrations.

### What it helps with

**Classifying assignment screenshots**

> I need to check for a title and identify the subject of each of 128 assignments from screenshots. Only a few need explanations. Use `$ecnu-api` to suggest an endpoint and estimate the call count.

[`ecnu-decision`](https://developer.ecnu.edu.cn/vitepress/llm/api/decision.html) reads images directly, so you can skip OCR. Ask both questions in one request per assignment for **128 Decision calls**. Use Chat only for explanations.

**Ranking lecture slides**

> Text search finds the right slides, but those with charts rank low. Use `$ecnu-api` to see if screenshots could help. No live calls.

Keep the text index and use [`ecnu-rerank-vl`](https://developer.ecnu.edu.cn/vitepress/llm/api/rerank.html) to rerank slides by screenshot. It only sees the candidates you send. If the right slide is missing, improve retrieval first.

### Install and use

```bash
npx skills add JJasonSun/ecnu-api
```

Try the prompts above in an agent that supports Skills. Run `npx skills update -p ecnu-api` to update a project install. Use `-g` for a global install.

Planning and coding need no key. Keep the client's credential settings. Examples and live checks read `ECNU_API_KEY` and can consume credits.
Keep credentials, private inputs and raw responses out of chat and Git.

### Documentation and verification

| Question | Where to look |
|---|---|
| What does ECNU support? | Follow the [skill's task guide](SKILL.md) to the [official docs](https://developer.ecnu.edu.cn/vitepress/llm/model.html). |
| What happened in testing? | See [dated observations and reproducible checks](references/troubleshooting.md). |
| Why is my integration failing? | Compare the client's actual request and response with the [examples](references/examples.md). |

Run this in the skill directory to see what each check tests and its estimated cost in credits. It works offline without a key.

```bash
python scripts/smoke_test.py --list
```

[Model choices](references/models.md) · [Engineering](references/engineering.md) · [Migration checks](references/audit.md) · [Maintainer guide](AGENTS.md)

This community project is independent of East China Normal University and has no official endorsement.
