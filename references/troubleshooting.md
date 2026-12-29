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
evidence can leave the result inconclusive. Responses and Messages cases for
`low` and `medium` test acceptance. Read `thinking_observed` separately.
A null value means unknown. No token count proves which tier was applied.

## Run a live check

`scripts/smoke_test.py` in this skill's directory runs named cases serially,
with POST retries disabled, credits reserved before each request, and reports
reduced to structure and usage. It reads only `ECNU_API_KEY`. Check [prices](https://developer.ecnu.edu.cn/vitepress/llm/limit.html)
first. The plan uses the run start time. Each request reserves credits at
its own start time, including peak pricing for chat. The budget limits planned
spend. It cannot verify account debits or guarantee how a call crossing a
price boundary will be billed.

Use whichever Python launcher the machine has (`python3`, `python`, `py`, or
`uv run --no-project python`); `python3` is often missing on Windows.

SDK checks use `httpx2`. For OpenAI, prefer `openai>=3` or install
`openai[httpx2]>=2.47.0,<3` for a 2.x project. LangChain checks also require
`langchain-openai`. The `anthropic_sdk_plus` case requires `anthropic>=1.0.0`.
Raw HTTP checks use the Python standard library.

```bash
python scripts/smoke_test.py --help
python scripts/smoke_test.py --profile core --case models_valid --case effort_only_ecnu_plus --max-credits 1 --output .live-artifacts/check.json
```

Pick the case from the Evidence column, or a profile: `auth` (GET only),
`core`, `compatibility`, `billable` (image and TTS), or `all`. The default
50-credit planning cap grants no authorization. With all SDKs installed
and all earlier cases attempted, `all` fits the required image case off-peak
but skips it at peak under this cap. Optional speech cases can be skipped
even off-peak. Check the report for skips and keep one cumulative allowance
across reruns. Image and TTS cases need explicit authorization for those charges.

| Result | Meaning |
|---|---|
| `pass` | The response matched the documented expectation |
| `mismatch` | The response differs from the case expectation. Inspect the status and shape before attributing it to a known deviation |
| `inconclusive` | No supportable conclusion, such as a transport failure |
| `skipped` | No request ran |

Keep reports under the ignored `.live-artifacts/` directory. For automated checks,
`--strict` fails on mismatches, inconclusive results and skipped cases that
are required or explicitly requested.
