# Choosing ECNU capabilities

Keep a working integration unless a requirement justifies a change.
Check the [model table](https://developer.ecnu.edu.cn/vitepress/llm/model.html)
and the specific [endpoint](../SKILL.md#route-the-task) before relying on
a changing value. Upstream model cards do not establish ECNU API support.

## Current model snapshot

Checked 2026-12-29. Effort here refers to
[Chat Completions](https://developer.ecnu.edu.cn/vitepress/llm/thinking.html).
Both primary models support text, image input, tools and structured output.

| Model | Backend | Selection notes |
|---|---|---|
| `ecnu-plus` | Qwen4-35B-A3B | General chat, lower token price. Effort `low` / `high` / `xhigh` |
| `ecnu-max` | DeepSeek-V4.1-Flash-1214 | Alternative for harder tasks. Effort `low` / `high` / `max` |
| `ecnu-decision` | d3-flash | Fixed labels, yes/no or ordered scores with probabilities |
| `ecnu-embedding-small` | bge-m3 | Text, 1024 dimensions |
| `ecnu-embedding-vl` | Qwen3-VL-Embedding-8B | Text, image or both. 4096 by default, 1024/2048 optional |
| `ecnu-rerank` / `ecnu-rerank-vl` | bge-reranker-v2-m3 / Qwen3-VL-Reranker-8B | Text / multimodal query and candidates |
| `ecnu-image` | qwen-image-2.1 | Generate or edit a single image |
| `ecnu-tts` | Fun-CosyVoice3-0.5B | Speech from text, selectable voices and speed |

## Combining capabilities

Optional tradeoffs. An extra call needs a benefit for this task.

- **Second opinion.** Both chat models accept images. For example, use Plus
  for routine checks and pay for Max only on disputed pages. Disagreement
  highlights what to check. It doesn't tell you which model is right.
- **Different workloads.** One model can cover routine and demanding steps
  with different [effort settings](examples.md#thinking-and-tool-history).
  More thinking can consume the output budget before the final answer.
- **Labels and explanations.** [Decision](examples.md#structured-decision)
  gives labels and probabilities. Budget one `state` per independent record
  and add Chat for only the cases needing a written explanation.
  If every answer needs prose, a single structured chat call may be simpler.
- **Existing text index.** If the right page already makes the shortlist,
  [VL reranking](examples.md#multimodal-retrieval) can read its image
  directly for a [per-call fee](https://developer.ecnu.edu.cn/vitepress/llm/limit.html).
  No image embeddings or new index are needed. For missing pages consider
  a separate VL index, even at the same dimension.
- **Illustrated narration.** Chat can supply descriptions and narration.
  [Editing](examples.md#image-generation-and-editing) keeps the instruction
  literal. [TTS](https://developer.ecnu.edu.cn/vitepress/llm/api/audio.html)
  returns audio without documented word timings. Measure the clip for sync
  and reuse unchanged assets to avoid [per-call costs](engineering.md#cost).

## What to recheck

- A stable alias can change backend. For comparisons or resumed runs, check
  the dated model mapping for both generator and judge. A response label or
  [model list](https://developer.ecnu.edu.cn/vitepress/llm/api/models.html)
  alone cannot prove the effective backend, access or behavior.
- [Chat](https://developer.ecnu.edu.cn/vitepress/llm/api/completions.html)
  documents text and images. Native MP4 input is unverified. Selected frames
  can check static details, leaving motion and audio unchecked.
- [Prices, peak hours, concurrency and quotas](https://developer.ecnu.edu.cn/vitepress/llm/limit.html)
  · [Tokens](https://developer.ecnu.edu.cn/vitepress/llm/authorization.html)
  · [Changes](https://developer.ecnu.edu.cn/vitepress/llm/release.html)
  · [Service status](https://chat.ecnu.edu.cn/status) (campus sign-in)
