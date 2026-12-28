---
name: ecnu-api
description: >
  Discover and use ECNU / ChatECNU (华东师范大学大模型开放平台) capabilities,
  choose models, connect apps or agents, and diagnose or migrate integrations.
  Use when the task involves this platform, chat.ecnu.edu.cn/open/api,
  ECNU_API_KEY or ecnu-* models. Generic AI development and university
  information alone are outside scope.
---

# Building with ECNU

Keep the user's working stack. If they haven't chosen an endpoint,
[compare capabilities](references/models.md) including fixed-label decisions,
multimodal retrieval, image editing and speech. A single model may suffice.
For a specific integration or failure, go directly to the relevant row.

## Route the task

| Need | ECNU documentation | Local guidance |
|---|---|---|
| Model choice, combining capabilities, credits | [Models](https://developer.ecnu.edu.cn/vitepress/llm/model.html) · [Quota](https://developer.ecnu.edu.cn/vitepress/llm/limit.html) | [Options and tradeoffs](references/models.md#combining-capabilities) |
| Chat, streaming, image input, tools | [Chat](https://developer.ecnu.edu.cn/vitepress/llm/api/completions.html) · [Structured output](https://developer.ecnu.edu.cn/vitepress/llm/api/structuredoutput.html) | [Minimal Python](references/examples.md#openai-sdk) · [Tool history](references/examples.md#thinking-and-tool-history) |
| Thinking across protocols | [Chat thinking](https://developer.ecnu.edu.cn/vitepress/llm/thinking.html) · [Responses](https://developer.ecnu.edu.cn/vitepress/llm/api/responses.html) · [Messages](https://developer.ecnu.edu.cn/vitepress/llm/api/anthropic.html) | [Effort mappings](references/examples.md#thinking-and-tool-history) · [Anthropic SDK](references/examples.md#anthropic-sdk) |
| Classify, judge or score | [Decision](https://developer.ecnu.edu.cn/vitepress/llm/api/decision.html) | [SystemOne](references/examples.md#structured-decision) · One state per request, multiple questions about it |
| Text or image retrieval | [Embeddings](https://developer.ecnu.edu.cn/vitepress/llm/api/embedding.html) · [Rerank](https://developer.ecnu.edu.cn/vitepress/llm/api/rerank.html) | [LangChain](references/examples.md#langchain-embeddings) · [Multimodal inputs](references/examples.md#multimodal-retrieval) |
| Media | [Generate](https://developer.ecnu.edu.cn/vitepress/llm/api/imagegenerate.html) · [Edit](https://developer.ecnu.edu.cn/vitepress/llm/api/imageedit.html) · [Speech](https://developer.ecnu.edu.cn/vitepress/llm/api/audio.html) | [Image handling](references/examples.md#image-generation-and-editing) · [Cost](references/engineering.md#cost) |
| Configure a client or embed chat | [Agent guides](https://developer.ecnu.edu.cn/vitepress/llm/agent/claude-code.html) · [Other clients](https://developer.ecnu.edu.cn/vitepress/llm/case/userkey.html) · [Embed](https://developer.ecnu.edu.cn/vitepress/llm/api/embediframe.html) · [URL chat](https://developer.ecnu.edu.cn/vitepress/llm/api/urlchat.html) | Protect tickets. Opening a submit link can send data. |
| Workers, retries, data handling | [Limits](https://developer.ecnu.edu.cn/vitepress/llm/limit.html) · [Data](https://developer.ecnu.edu.cn/vitepress/llm/security.html) | [Engineering](references/engineering.md) |
| Check or migrate existing code | [Changes](https://developer.ecnu.edu.cn/vitepress/llm/release.html) | [ECNU checks](references/audit.md) |
| Failures or unexpected results | [Errors](https://developer.ecnu.edu.cn/vitepress/llm/error.html) | [Symptoms and live checks](references/troubleshooting.md) |

## Connection and execution

- OpenAI base `https://chat.ecnu.edu.cn/open/api/v1`. Anthropic base
  `https://chat.ecnu.edu.cn/open/api/anthropic` (the SDK adds `/v1/messages`).
  For new ordinary chat, `ecnu-plus` is a reasonable starting point.
- For Chat with thinking off, omit `reasoning_effort`. Effort alone has
  [triggered reasoning](references/troubleshooting.md#start-from-the-symptom).
  Check the actual protocol before migrating a working setting.
- ECNU's pages define support. Recheck changing values when they affect the
  task. If offline, identify any consequential uncertainty and keep working.
- Use `ECNU_API_KEY` or the project's secret manager. Never request a key in
  chat or log credentials, private prompts or reasoning. Code-only work needs no key.
- Run live checks only when needed within the user's authorization for the
  account, destination, data, purpose and spend. Reuse existing authorization.
  Pick a [small serial check](references/troubleshooting.md#run-a-live-check)
  with synthetic input. Disable implicit retries and redirects on costly POSTs.
  Never automatically resubmit an ambiguous generation request.
