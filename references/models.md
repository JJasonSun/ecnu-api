# Choosing ECNU capabilities

Keep a working integration unless a requirement justifies a change.
Check the [model table](https://developer.ecnu.edu.cn/vitepress/llm/model.html)
and the specific [endpoint](../SKILL.md#route-the-task) before relying on
a changing value. Upstream model cards do not establish ECNU API support.

## Current model snapshot

Checked 2026-12-29. Effort here refers to
[Chat Completions](https://developer.ecnu.edu.cn/vitepress/llm/thinking.html).
Both primary models support text, image input, tools and structured output.

| Model | Selection notes |
|---|---|
| `ecnu-plus` (Qwen4-35B-A3B) | General chat, lower token price. Effort `low` / `high` / `xhigh` |
| `ecnu-max` (DeepSeek-V4.1-Flash-1214) | Alternative for harder tasks. Effort `low` / `high` / `max` |
| `ecnu-decision` (d3-flash) | Text or images to fixed labels, yes/no or ordered scores with probabilities |
| `ecnu-embedding-small` (bge-m3) | Text, 1024 dimensions |
| `ecnu-embedding-vl` (Qwen3-VL-Embedding-8B) | Text, image or both. 4096 by default, 1024/2048 optional |
| `ecnu-rerank` / `ecnu-rerank-vl` | Text / multimodal query and candidates |
| `ecnu-image` | Generate or edit a single image |
| `ecnu-tts` | Speech from text, selectable voices and speed |

## Combining capabilities

- **Fixed labels.** [Decision](examples.md#structured-decision) can classify
  screenshots directly, saving an OCR call. For occasional explanations,
  give Chat the original evidence alongside the label. If every label needs
  prose, [structured Chat](https://developer.ecnu.edu.cn/vitepress/llm/api/structuredoutput.html)
  can return both together.
- **Existing text index.** If the right page ranks low on the shortlist,
  [VL reranking](examples.md#multimodal-retrieval) can read candidate images
  directly for a [per-call fee](https://developer.ecnu.edu.cn/vitepress/llm/limit.html).
  Keep the index. Reranking cannot recover missing candidates. If visual
  content matters for recall, consider a separate VL index even at the same dimension.
- **Uneven difficulty.** Vary [thinking effort](examples.md#thinking-and-tool-history)
  on one model when only some tasks need more reasoning. Leave room for the
  answer in the output budget.
- **Second opinion.** Max can review disputed pages after Plus. Both accept
  images. Disagreement flags a page for review but cannot identify the correct answer.
- **Revising an image.** [Editing](examples.md#image-generation-and-editing)
  uses the source image and passes the instruction through after safety checks.
  Generation expands the prompt. Both have the same [per-call price](engineering.md#cost).
- **Narration.** [TTS](https://developer.ecnu.edu.cn/vitepress/llm/api/audio.html)
  returns audio without documented word timings. Measure the clip for sync
  and reuse it when only the illustration changes.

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
