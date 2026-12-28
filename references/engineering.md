# Production engineering

Read this when an integration moves beyond a single test call: workers, batch
jobs, retries, cost control, or error handling. Recheck
[account limits](models.md#account-pages) before hard-coding values.

## Concurrency

ECNU [limits concurrent chat requests](https://developer.ecnu.edu.cn/vitepress/llm/limit.html)
per user and model. Excess calls receive `429` immediately. Budget across
all workers and keys of the user. Do not assume extra keys increase capacity.

- Gate each model with its own limiter sized at or below the cap. With several
  processes, use one shared limiter (or give each process a fixed share);
  a per-process semaphore alone oversubscribes.
- For endpoints without a published cap, run embedding, rerank, image, TTS and decision
  calls serially or with low parallelism and treat `429` as the limit signal.

## Retries follow side effects, not status codes

SDKs retry by default (`openai` and `anthropic` use `max_retries=2`, including
on timeouts). Set `max_retries=0` and decide per request:

| Failure | Action |
|---|---|
| `400` / `422` | Inspect `detail` or `error` and fix the request |
| `401` / `403` | Check the [token and IP allowlist](https://developer.ecnu.edu.cn/vitepress/llm/error.html). For [Decision](https://developer.ecnu.edu.cn/vitepress/llm/api/decision.html), verify model assignment too |
| `404` | Check the base URL, endpoint and requested model name |
| `429` | Wait for an in-flight request to finish, then retry a few times with jittered backoff; if it persists, stop and check the 7-day quota |
| Timeout, dropped connection or `5xx` on embedding, rerank or decision | A bounded retry is safe (no side effects); embedding and rerank are charged per attempt |
| Same on chat, image or TTS | Do not resubmit automatically. The request may have completed and been charged |

For `429`, compare your in-flight count with the usage dashboard. After a
timeout, use the [running request controls](https://developer.ecnu.edu.cn/vitepress/llm/release.html)
to check or stop your pending work. A missing entry or a stop action cannot
confirm how much was billed.

`classify_failure` encodes this table for a direct-HTTP client. `endpoint` is
the path after the API base, such as `/chat/completions`; `attempt` counts
earlier tries of the same request, so retries stop after `MAX_RETRIES`:

```python
IDEMPOTENT_ENDPOINTS = {"/embeddings", "/rerank", "/systemone"}
MAX_RETRIES = 3


def classify_failure(endpoint, status, body, transport_error=False, attempt=0):
    """Return (action, summary); action is retry, fix-request, check-account or stop."""
    text = body.decode("utf-8", "replace") if isinstance(body, bytes) else str(body or "")
    summary = f"HTTP {status}: {text[:200]}" if status else "no HTTP response"
    if transport_error or status is None or status >= 500:
        if status is not None and status < 600 and not text.lstrip().startswith(("{", "[")):
            summary += " (plain-text error; check the request values before retrying)"
        retryable = endpoint in IDEMPOTENT_ENDPOINTS and attempt < MAX_RETRIES
        return ("retry" if retryable else "stop"), summary
    if status == 429:
        if attempt >= MAX_RETRIES:
            # Concurrency and quota 429s look alike; a persistent one is likely the quota.
            return "check-account", summary + " (still 429 after retries; check the 7-day quota)"
        return "retry", summary + " (wait for an in-flight request to finish)"
    if status in (401, 403):
        return "check-account", summary + " (check token status, model access and IP allowlist)"
    return "fix-request", summary
```

Log `summary` after redaction; never retry in parallel.

## Timeouts and streaming

Set an explicit client timeout on every call. Thinking requests and long
outputs can take minutes; stream interactive chat so the user sees progress
and the connection is not idle. Allow for the [Decision gateway timeout](https://developer.ecnu.edu.cn/vitepress/llm/api/decision.html)
plus network time. The recipe uses 190 seconds.

## Cost

- Check the [current prices and Beijing peak window](https://developer.ecnu.edu.cn/vitepress/llm/limit.html)
  before scheduling. Weekday evening jobs can still cost double. Apply the
  multiplier to chat tokens only. Per-call prices stay fixed.
- Estimate cache misses, cache hits and output separately. If cached tokens
  are a subset of total input, subtract them before pricing misses. Keep
  shared instructions and tools at the beginning to improve prefix reuse.
- Count reasoning once within output. Sending effort alone can
  [trigger reasoning](troubleshooting.md#start-from-the-symptom).
- For systems serving ECNU students and staff, check eligibility for a
  [dedicated production token and quota](https://developer.ecnu.edu.cn/vitepress/llm/tos.html).

## Validate locally what the server accepts

Validate input length, sampling ranges and voices against the endpoint page.
For [effort](examples.md#thinking-and-tool-history), select the protocol
first, then the model. A [successful response](troubleshooting.md#start-from-the-symptom)
cannot rule out truncation or parameter remapping.

## Responses you should not over-trust

- Parse errors defensively. Handle a string, object or list in `detail`,
  a string or object in `error`, and non-JSON transport errors.
- Record the requested model separately from the response label. Check
  [documented capabilities](models.md#ecnu-specific-boundaries) before relying on a discovered ID.
- Check `usage.reasoning_tokens`, `usage.completion_tokens_details.reasoning_tokens`
  and `usage.output_tokens_details.reasoning_tokens` even when no reasoning text
  is present. Treat repeated counts as alternative reports of the same work.

## Secrets and data

Read the key from the environment or a secret manager. Use [separate keys](https://developer.ecnu.edu.cn/vitepress/llm/release.html)
for independently deployed clients. For routine rotation, verify the new key
on the protected endpoint before retiring the old one. Never log
`Authorization`, image URLs, embed tickets or `reasoning_content`. Models run
on campus servers, but the [security page](https://developer.ecnu.edu.cn/vitepress/llm/security.html)
allows temporary cloud fallback. Check it and the [developer agreement](https://developer.ecnu.edu.cn/vitepress/llm/tos.html) before
sending personal or confidential data.
