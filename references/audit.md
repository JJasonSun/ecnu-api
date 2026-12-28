# Checking an existing ECNU integration

Follow the actual client, protocol, model and outgoing payload. Use the checks
relevant to the requested change. For a review, report concrete consequences
and uncertainties at the affected call sites. For a requested fix, preserve
working behavior and test the change in the user's project.

| Look for | What can change the decision |
|---|---|
| Shared base URL or model-name rewriting | Check the [two roots](../SKILL.md#connection-and-execution), [Chat aliases](https://developer.ecnu.edu.cn/vitepress/llm/model.html) and [Messages mappings](https://developer.ecnu.edu.cn/vitepress/llm/api/anthropic.html). Retire `[1m]` without assuming the client's window changes automatically. |
| One effort setting across clients | Check [protocol mappings](examples.md#thinking-and-tool-history). A valid mapped value may be undocumented on Chat. Effort alone can trigger thinking. |
| Old benchmarks, cached results or resumed jobs | Check [model drift](models.md#what-to-recheck). Matching names alone cannot establish comparability. |
| Missing tool history, partial streams, impossible charges | Preserve [returned messages](examples.md#thinking-and-tool-history) and distinguish [finish, failure and missing counters](engineering.md#responses-and-usage). |
| SDK inputs or index changes | Check [LangChain conversion](examples.md#langchain-embeddings), [input limits and vector spaces](examples.md#multimodal-retrieval). A successful request may still have [exceeded a limit](troubleshooting.md#start-from-the-symptom). |
| Classification sent to Chat | If fixed answers suffice, consider [Decision](examples.md#structured-decision). Check assignment, per-question instructions and `noul` for binary questions. |
| Temporary media URLs or repeated generation | Check [image storage](examples.md#image-generation-and-editing), [redirects and retries](engineering.md#retries), including those added by SDKs. |
| Parallel workers or scheduled batches | Compare total in-flight calls across processes and keys with [user/model caps](engineering.md#concurrency). Check [peak rates](engineering.md#cost) in Beijing time. |
| Personal token serving multiple users, exposed credentials or sensitive data | Check [token scope and data handling](engineering.md#credentials-and-data) before deployment. |

For an uncertain platform behavior, identify the smallest relevant
[check](troubleshooting.md#run-a-live-check) and follow the existing
[authorization scope](../SKILL.md#connection-and-execution).
