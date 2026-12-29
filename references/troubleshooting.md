# Troubleshooting and live checks

Fix the failing integration with the smallest change; do not audit every
endpoint. Capture only the endpoint, model, SDK version, status, content type,
request ID and a bounded, redacted error sample. Never capture credentials,
private prompts or reasoning.

## Start from the symptom

Each row links to the official docs or identifies a dated observation and
its [runner case](#run-a-live-check). Dates use Asia/Shanghai, reports use UTC.
The 2026-12-29 checks ran on Windows 11 (Python 3.14.2, OpenAI 3.76.1,
Anthropic 2.25.0, langchain-openai 1.8.11) with [direct HTTP follow-ups](https://github.com/ECNU/EduWork-ECNU/issues/110)
on macOS. Recheck after releases.

| Symptom | What is happening and what to do | Evidence |
|---|---|---|
| Chat accepts an undocumented effort | `ecnu-plus` accepted `medium` and `max`, and `ecnu-max` accepted `medium`. Effective tiers are unknown. Use [Chat tiers](https://developer.ecnu.edu.cn/vitepress/llm/thinking.html) for new code and check [compatibility mappings](examples.md#thinking-and-tool-history) separately | 2026-12-29 `effort_medium_ecnu_plus`, `effort_max_ecnu_plus`, `effort_undocumented_ecnu_max` |
| A 422 suggests unexpected effort tiers | `detail.allowed` lists accepted inputs. On Plus, `detail.native_allowed` lists `medium` where the [Chat contract](https://developer.ecnu.edu.cn/vitepress/llm/api/completions.html) lists `high`. Use documented tiers for selectors. Neither list proves the effective tier | 2026-12-29 `effort_invalid_ecnu_plus` |
| Reasoning tokens appear with no `thinking` field | Sending only `reasoning_effort` triggered thinking on both chat models despite the [documented default](https://developer.ecnu.edu.cn/vitepress/llm/thinking.html). Omit effort when thinking should be off and check [usage](engineering.md#responses-and-usage) | 2026-12-29 `effort_only_ecnu_max`, `effort_only_ecnu_plus` |
| Overlong [embedding input](https://developer.ecnu.edu.cn/vitepress/llm/api/embedding.html) succeeds | A successful response cannot rule out truncation. Chunk locally | 2026-12-29 `embedding_8193_chars` |
| Overlong [rerank document](https://developer.ecnu.edu.cn/vitepress/llm/api/rerank.html) succeeds | Rerank bounded chunks and map each result back to its document | 2026-12-29 `rerank_document_8193` |
| Identical `temperature` requests give different statuses | With thinking disabled, Plus returned both 200 and 400 for `temperature=2`. Enforce the [documented range](https://developer.ecnu.edu.cn/vitepress/llm/api/completions.html) locally. A 200 does not confirm the value was applied | 2026-12-29 `error_unsupported_parameter_value` |
| `401` / `403` | Check token status and the egress IP allowlist. For Decision, also verify model assignment | [docs](https://developer.ecnu.edu.cn/vitepress/llm/error.html), [Decision](https://developer.ecnu.edu.cn/vitepress/llm/api/decision.html) |
| `400` / `422` | Inspect `detail` and `error`. Check the requested protocol and field types. For Decision, use `noul` for yes/no questions | [docs](https://developer.ecnu.edu.cn/vitepress/llm/api/decision.html) |
| `429` | Check [in-flight requests](engineering.md#concurrency) and remaining quota before retrying | [docs](https://developer.ecnu.edu.cn/vitepress/llm/limit.html) |
| Timeout after a POST | Check running requests and follow the [retry guidance](engineering.md#retries) | [docs](https://developer.ecnu.edu.cn/vitepress/llm/release.html) |

For [stream and usage checks](engineering.md#responses-and-usage), missing
evidence can leave the result inconclusive. Responses and Messages probes
for `medium` check acceptance. A null `thinking_observed` means unknown.
No token count proves which tier was applied.

## Run a live check

From the skill directory, use any available Python launcher. List cases,
purposes and estimated reservations offline, without a key. For a live
check set `ECNU_API_KEY` and select only the relevant case IDs.

```bash
python scripts/smoke_test.py --list
python scripts/smoke_test.py --case effort_only_ecnu_plus --case effort_disabled_ecnu_plus --max-credits 1 --output .live-artifacts/check.json
```

- With no selection, `auth` only lists models (GET). A named case runs on
  its own. For the tool follow-up select both `chat_thinking_tool_first`
  and `chat_thinking_tool_continue` in one run.
- For broader checks use `--profile core` (standard library), `compatibility`
  (Messages and SDKs), `billable` (PCM and image) or `all`. Profiles include
  model discovery unless filtered with `--case`. Image and speech need explicit
  authorization. The image check verifies inline bytes and a file signature
  only. Vision compares an exact synthetic answer. Other descriptions cannot
  establish whether the input image reached the model.
- SDK cases use `httpx2` with `openai>=3` or `openai[httpx2]>=2.47.0,<3`,
  `langchain-openai` for LangChain and `anthropic>=1.0.0` for Messages SDK.
- Check [rates](https://developer.ecnu.edu.cn/vitepress/llm/limit.html).
  The default 50-credit cap grants no authorization. The runner reserves
  before each serial request at its start rate, without POST retries.
  Schema v3 reports planned and reserved credits. Actual charges are unknown.
  Count prior runs against the same user allowance.

`pass` means the case expectation was met. A `mismatch` can reproduce a
documented discrepancy. Inspect the status and shape. `inconclusive` means
insufficient evidence and `skipped` means no request ran. `--strict` requires
every selected case to pass. Keep sanitized reports under `.live-artifacts/`.
