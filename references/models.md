# Models and account pointers

Keep the user's working model unless they need selection help. For a new
ordinary text task, `ecnu-plus` is the local starting default; consider
`ecnu-max` for more demanding tasks. This is a practical starting point, not
a measured quality or latency ranking.

## Account pages

| Question | Official page |
|---|---|
| Prices, peak hours, cache discount, 7-day quota, concurrency caps | [Quota and pricing](https://developer.ecnu.edu.cn/vitepress/llm/limit.html) |
| Creating keys, rotating them, checking running requests | [My token](https://developer.ecnu.edu.cn/vitepress/llm/authorization.html), [key and request controls](https://developer.ecnu.edu.cn/vitepress/llm/release.html) |
| Residency, cloud fallback, use of submitted data | [Data security](https://developer.ecnu.edu.cn/vitepress/llm/security.html), [developer agreement](https://developer.ecnu.edu.cn/vitepress/llm/tos.html) |
| What changed and when | [Release notes](https://developer.ecnu.edu.cn/vitepress/llm/release.html) |
| Reported incidents | [Service status](https://chat.ecnu.edu.cn/status) (requires ECNU single sign-on) |

## Current model snapshot

Checked against the [ECNU model table](https://developer.ecnu.edu.cn/vitepress/llm/model.html)
on 2026-12-29. Recheck before relying on a value. Effort here refers to
[Chat Completions](https://developer.ecnu.edu.cn/vitepress/llm/thinking.html).

| Model | Backend | Use for |
|---|---|---|
| `ecnu-plus` | Qwen4-35B-A3B | General text, tools, image input, JSON. 512K context, up to 256K output. Effort `low` / `high` / `xhigh` |
| `ecnu-max` | DeepSeek-V4.1-Flash-1214 | Harder text, code and image tasks. 512K context, up to 256K output. Effort `low` / `high` / `max` |
| `ecnu-embedding-small` | bge-m3 | Text-only, 1024-dimensional indexes |
| `ecnu-embedding-vl` | Qwen3-VL-Embedding-8B | Text, one image per item, or both; 4096 dimensions by default, 1024/2048 optional |
| `ecnu-rerank` | bge-reranker-v2-m3 | Text query and text candidates |
| `ecnu-rerank-vl` | Qwen3-VL-Reranker-8B | Text/image query and candidates |
| `ecnu-decision` | d3-flash | Classification, yes/no or ordered scoring over supplied material ([recipe](examples.md#structured-decision)) |
| `ecnu-image` | qwen-image-2.1 | Generate from text or edit one image ([recipe](examples.md#image-generation-and-editing)) |
| `ecnu-tts` | Fun-CosyVoice3-0.5B | Speech from up to 4096 characters, 16 voices |

With both thinking and effort omitted, thinking defaults to off on the two
primary models. Check [compatibility aliases](https://developer.ecnu.edu.cn/vitepress/llm/model.html)
before migrating a Chat Completions client. For Responses and Anthropic
Messages, follow the [protocol-specific guidance](examples.md#thinking-and-tool-history).
Use the primary names in new code.

Equal vector dimensions do not imply compatible embedding spaces: changing
embedding models requires re-embedding the indexed items and querying with that
same model and dimension. A reranker can change without replacing stored
vectors; its scores are not comparable across models.

## ECNU-specific boundaries

The response's `model` may echo a request name or show a backend label.
Use the [model list endpoint](https://developer.ecnu.edu.cn/vitepress/llm/api/models.html)
for discovery. Check capabilities in the model table and verify access with
the actual endpoint.

Upstream model cards explain model design but do not establish ECNU's request
fields, thinking defaults, context units, output limits, performance, or
deployment path. Do not copy upstream serving flags into requests.

For thinking controls, follow the [current recipe](examples.md#thinking-and-tool-history);
for concurrency, peak pricing and caching, see [engineering](engineering.md).

For a cost calculation, fetch current prices and state the input/output, cache
and peak-hour assumptions. Estimated usage is not verified account debit. A
code-only task does not require a cost calculation.

If the official pages are unreachable, do not present this snapshot as freshly
verified. Continue independent implementation work and name the value that
could not be rechecked.
