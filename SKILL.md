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

Keep the user's working stack. [Compare capabilities](references/models.md)
to see where ECNU can save a call or an index rebuild.

Use ECNU docs for supported behavior. Dated checks flag where the service
has differed. For a project, inspect the serialized request and actual response.
Recheck values that affect the decision. Offline, flag gaps and keep working.

## Route the task

| Need | ECNU documentation | Local guidance |
|---|---|---|
| Model choice, combining capabilities, credits | [Models](https://developer.ecnu.edu.cn/vitepress/llm/model.html) · [Quota](https://developer.ecnu.edu.cn/vitepress/llm/limit.html) | [Options and tradeoffs](references/models.md#combining-capabilities) |
| Chat, streaming, image input, tools | [Chat](https://developer.ecnu.edu.cn/vitepress/llm/api/completions.html) · [Structured output](https://developer.ecnu.edu.cn/vitepress/llm/api/structuredoutput.html) | [Python](references/examples.md#openai-sdk) · [Tool history](references/examples.md#thinking-and-tool-history) · [Stream errors](references/engineering.md#responses-and-usage) override HTTP 200. Missing usage leaves cost unknown. |
| Thinking across protocols | [Chat thinking](https://developer.ecnu.edu.cn/vitepress/llm/thinking.html) · [Responses](https://developer.ecnu.edu.cn/vitepress/llm/api/responses.html) · [Messages](https://developer.ecnu.edu.cn/vitepress/llm/api/anthropic.html) | [Effort mappings](references/examples.md#thinking-and-tool-history) · [Anthropic SDK](references/examples.md#anthropic-sdk) |
| Classify or score text or images | [Decision](https://developer.ecnu.edu.cn/vitepress/llm/api/decision.html) | [SystemOne payload](references/examples.md#structured-decision) · Budget one Decision request per independent record. Questions share one `state` and all top-level `images`. |
| Text or image retrieval | [Embeddings](https://developer.ecnu.edu.cn/vitepress/llm/api/embedding.html) · [Rerank](https://developer.ecnu.edu.cn/vitepress/llm/api/rerank.html) | [LangChain](references/examples.md#langchain-embeddings) · [Multimodal inputs](references/examples.md#multimodal-retrieval) |
| Media | [Generate](https://developer.ecnu.edu.cn/vitepress/llm/api/imagegenerate.html) · [Edit](https://developer.ecnu.edu.cn/vitepress/llm/api/imageedit.html) · [Speech](https://developer.ecnu.edu.cn/vitepress/llm/api/audio.html) | [Image handling](references/examples.md#image-generation-and-editing) · [Cost](references/engineering.md#cost) |
| Configure a client or embed chat | [Agent and client guides](https://developer.ecnu.edu.cn/vitepress/llm/case/userkey.html) · [Embed](https://developer.ecnu.edu.cn/vitepress/llm/api/embediframe.html) · [URL chat](https://developer.ecnu.edu.cn/vitepress/llm/api/urlchat.html) | Protect tickets. Opening a submit link can send data. |
| Workers, retries, data handling | [Limits](https://developer.ecnu.edu.cn/vitepress/llm/limit.html) · [Data](https://developer.ecnu.edu.cn/vitepress/llm/security.html) | [Engineering](references/engineering.md) |
| Check or migrate existing code | [Changes](https://developer.ecnu.edu.cn/vitepress/llm/release.html) | [ECNU checks](references/audit.md) |
| Failures or unexpected results | [Errors](https://developer.ecnu.edu.cn/vitepress/llm/error.html) | [Symptoms and live checks](references/troubleshooting.md) |

## Connection and execution

- OpenAI base `https://chat.ecnu.edu.cn/open/api/v1`. Anthropic base
  `https://chat.ecnu.edu.cn/open/api/anthropic` (the SDK adds `/v1/messages`).
  For new ordinary chat, `ecnu-plus` is a reasonable starting point.
- Setting effort to `low` alone [triggered thinking across protocols](references/examples.md#thinking-and-tool-history).
  For Chat with thinking off, omit `reasoning_effort`. Check each protocol's
  mapping. [Missing counts](references/engineering.md#responses-and-usage) cannot confirm thinking was off.
- Keep the client's credential settings. The examples and live checks read
  `ECNU_API_KEY`. Never ask for keys in chat or log secrets, private prompts or reasoning.
- Run `python scripts/smoke_test.py --list` from the skill directory to see
  checks and credit reservations offline. Listing and coding need no key.
- Run live checks only when needed within the user's authorization for the
  account, destination, data, purpose and spend. Reuse existing authorization.
  Pick a [small serial check](references/troubleshooting.md#run-a-live-check)
  with synthetic input. Disable implicit retries and redirects on costly POSTs.
  Never automatically resubmit an ambiguous generation request.
