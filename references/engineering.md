# ECNU in running applications

## Concurrency

ECNU [counts chat requests in flight per user and model](https://developer.ecnu.edu.cn/vitepress/llm/limit.html).
Budget across workers and keys. A separate full allowance per process can
cause immediate 429s. Other endpoints may have different limits.

## Retries

Disable implicit SDK retries and automatic redirects where a second POST
matters. A 307 or 308 can replay a body even with `max_retries=0`.
See the [SDK examples](examples.md#openai-sdk).

- **429** indicates refusal. Wait for capacity and limit retries. Persistent
  429s warrant checking the [rolling quota](https://developer.ecnu.edu.cn/vitepress/llm/limit.html).
- **Timeout, disconnect or 5xx** can leave a generation pending. Do not
  automatically replay chat, image or TTS calls. For an accepted image,
  recover the returned asset instead of submitting another generation.
  A [running request](https://developer.ecnu.edu.cn/vitepress/llm/release.html)
  can be checked or stopped. Its disappearance doesn't establish the charge.
- Bounded retries can be appropriate for embeddings, rerank and Decision
  if the budget allows. A repeated lookup can still cost credits.
  [Decision](https://developer.ecnu.edu.cn/vitepress/llm/api/decision.html)
  has a gateway timeout. Allow for network overhead if waiting for it.

## Responses and usage

- [Errors](https://developer.ecnu.edu.cn/vitepress/llm/error.html) can include
  `detail`, `error` or plain text. Check status before decoding media. Raw
  [PCM](https://developer.ecnu.edu.cn/vitepress/llm/api/audio.html) needs
  `Content-Rate`, `Content-Channels` and `Content-Bits` from the response.
- For plain Chat text, require nonempty text, `finish_reason=stop` and
  `[DONE]` on a stream. An SSE error marks partial text as incomplete even
  with HTTP 200 and `[DONE]`. A charge is still possible. Without usage,
  record cost as unknown. After an error or disconnect, do not automatically resend.
- For [structured output](https://developer.ecnu.edu.cn/vitepress/llm/api/structuredoutput.html),
  check completion before parsing and validating the raw JSON.
- For thinking, check `usage.reasoning_tokens` and the corresponding
  `reasoning_tokens` under `completion_tokens_details` or `output_tokens_details`.
  Count repeated reports once. In [2026-12-29 tests](https://github.com/ECNU/EduWork-ECNU/issues/110),
  ECNU Messages returned thinking blocks without a separate reasoning token
  count. Treat a missing count as unknown, even when no thinking block appears.
  If input or output totals are missing, record the cost as unknown. The
  runner reserves an allowance for planning. Check the account for actual spend.

## Cost

Use [current rates and Beijing peak hours](https://developer.ecnu.edu.cn/vitepress/llm/limit.html).
Separate input misses, cache hits and output including reasoning. Subtract
cache hits from input only when included in that total. Peak pricing applies
to chat tokens, including some evening hours. Stable prefixes can improve reuse.

Image and speech prices per call stay fixed across peak hours. Count
successful image generations/edits and speech calls separately. For
media-heavy jobs, avoiding a redraw or reusing a narration may save more than
shortening prompts. Usage estimates cannot verify account debits.

## Credentials and data

[Personal tokens](https://developer.ecnu.edu.cn/vitepress/llm/tos.html) are
for individual use. Check dedicated token eligibility for a shared service.
[Separate keys](https://developer.ecnu.edu.cn/vitepress/llm/release.html) can
isolate rotations. Keep keys, tickets, private content and media URLs out of logs.
Check [data handling](https://developer.ecnu.edu.cn/vitepress/llm/security.html)
before sending sensitive material. Campus deployment allows temporary cloud fallback.
