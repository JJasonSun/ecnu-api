# Integration recipes

Use the relevant fragment in the existing stack. Examples that call a client
make real requests. Follow the [execution boundary](../SKILL.md#connection-and-execution).
The SDK snippets below use HTTPX2. For other versions keep the project's
transport and verify the actual serialized request and redirect policy.

## OpenAI SDK

For [Chat Completions](https://developer.ecnu.edu.cn/vitepress/llm/api/completions.html)
with OpenAI Python 3.x. Leave thinking and effort unset for ordinary chat on
the primary model. A client that injects effort needs [special care](#thinking-and-tool-history).

```python
import os
from openai import DefaultHttpx2Client, OpenAI

with OpenAI(
    api_key=os.environ["ECNU_API_KEY"],
    base_url="https://chat.ecnu.edu.cn/open/api/v1",
    timeout=60.0,
    max_retries=0,
    http_client=DefaultHttpx2Client(follow_redirects=False),
) as client:
    response = client.chat.completions.create(
        model="ecnu-plus",
        messages=[{"role": "user", "content": "Reply with a short greeting."}],
        max_tokens=128,
    )
if not response.choices or response.choices[0].finish_reason != "stop":
    raise RuntimeError("Incomplete response")
text = response.choices[0].message.content
if not text or not text.strip():
    raise RuntimeError("Empty response")
print(text)
```

## LangChain embeddings

For input errors, check that LangChain sends strings. With `langchain-openai`
and OpenAI 3.x, set `check_embedding_ctx_length=False` to prevent tokenization.
[ECNU's parameter table](https://developer.ecnu.edu.cn/vitepress/llm/api/embedding.html)
reserves `dimensions` for VL, so omit it on `ecnu-embedding-small` in new code.
ECNU's LangChain example sets `dimensions=1024`. In a 2026-12-29 HTTP check,
`embedding_array` returned 1024-dimensional vectors with and without this field.
Setting `dimensions=2048` or sending token IDs (`embedding_token_ids`) returned HTTP 400.

```python
import os
from langchain_openai import OpenAIEmbeddings
from openai import DefaultHttpx2Client

embeddings = OpenAIEmbeddings(
    api_key=os.environ["ECNU_API_KEY"],
    base_url="https://chat.ecnu.edu.cn/open/api/v1",
    model="ecnu-embedding-small",
    check_embedding_ctx_length=False,
    http_client=DefaultHttpx2Client(follow_redirects=False),
    timeout=60.0,
    max_retries=0,
)
texts = ["Hello world", "Example document"]
if not texts or any(not isinstance(text, str) for text in texts):
    raise ValueError("Expected a non-empty list of strings")
vectors = embeddings.embed_documents(texts)
if len(vectors) != len(texts) or any(len(vector) != 1024 for vector in vectors):
    raise RuntimeError("Unexpected embedding count or vector length")
print(f"Received {len(vectors)} vectors")
```

For longer inputs, follow the current endpoint's character limit and split
locally. Do not infer an undocumented batch maximum from per-call billing.
When using direct HTTP, align vectors with inputs by their returned `index`.

## Multimodal retrieval

Both VL endpoints accept text, one image per object, or both. Supply a PNG/JPEG
base64 data URL in `image`. A temporary image URL or Chat `image_url` block
won't fit. Check pixels and bytes before sending. Keeping the encoded data
URL within the published size cap covers both interpretations of that limit.

Build these payloads for [embedding](https://developer.ecnu.edu.cn/vitepress/llm/api/embedding.html)
and [rerank](https://developer.ecnu.edu.cn/vitepress/llm/api/rerank.html)
with an already validated `image_data_url`.

```python
item = {"text": "A red flower beside a green leaf", "image": image_data_url}
embedding_payload = {
    "model": "ecnu-embedding-vl",
    "input": [item, "A red flower"],
    "dimensions": 1024,
    "encoding_format": "float",
}
rerank_payload = {
    "model": "ecnu-rerank-vl",
    "query": "A red flower",
    "documents": [item, "A blue car"],
    "top_n": 2,
    "return_documents": False,
}
```

Send JSON to `/embeddings` and `/rerank` under the OpenAI base. The VL embedding
batch cap does not establish a rerank or small-model batch limit. Enforce
endpoint text limits even when the model context is larger. Check vector count,
dimension and indexes. Base64 vectors encode little-endian float32 values.

Map `results[].index` back to the candidates. Scores are model-specific.
Returning documents can echo entire images. [Reranking](models.md#combining-capabilities)
needs no new index but only sees the candidates supplied. For missing pages,
consider embedding images in a separate VL index. VL vectors cannot query a
small-model index even at 1024 dimensions.

## Image generation and editing

[Generation](https://developer.ecnu.edu.cn/vitepress/llm/api/imagegenerate.html)
uses JSON at `/images/generations` and [expands prompts](https://developer.ecnu.edu.cn/vitepress/llm/model.html).
Keep the original intent alongside `revised_prompt` for review.
[Editing](https://developer.ecnu.edu.cn/vitepress/llm/api/imageedit.html) uses
multipart with one image. Instructions pass through after safety review.
Only `n=1` works and `size` is ignored. Check dimensions and inspect areas
that should stay unchanged. URLs expire after 24 hours. A rejection may return
`err_message` and a masked prompt instead of image bytes.

For an approved `image_path` and `prompt`, request the bytes directly:

```python
import base64
import os
import requests

if not isinstance(prompt, str) or not prompt.strip() or len(prompt) > 1024:
    raise ValueError("Expected a non-empty editing instruction of at most 1024 characters")
with open(image_path, "rb") as source:
    response = requests.post(
        "https://chat.ecnu.edu.cn/open/api/v1/images/edits",
        headers={"Authorization": f"Bearer {os.environ['ECNU_API_KEY']}"},
        data={"model": "ecnu-image", "prompt": prompt, "response_format": "b64_json"},
        files={"image": source},
        timeout=120,
        allow_redirects=False,
    )
if not 200 <= response.status_code < 300:
    raise requests.HTTPError(f"Image edit failed with HTTP {response.status_code}", response=response)
body = response.json()
items = body.get("data") if isinstance(body, dict) and not body.get("err_message") else None
if not isinstance(items, list) or len(items) != 1 or not isinstance(items[0], dict):
    raise RuntimeError("Expected one edited image")
encoded = items[0].get("b64_json")
if not isinstance(encoded, str) or not encoded:
    raise RuntimeError("Image edit returned no image bytes")
edited_bytes = base64.b64decode(encoded, validate=True)
```

Decode the bytes with the application's image loader and inspect the result
before replacing any original.

## Structured decision

[Decision](https://developer.ecnu.edu.cn/vitepress/llm/api/decision.html)
uses `POST /systemone` under the OpenAI base. Check model assignment on 401.
Budget N requests for N independent records that need separate states.
Up to 64 questions share one state. Each question sees every image.
`state` (text or an object) is required even for screenshots. Put the description
there and image data only in the top-level `images` array as full base64 data URLs.

Give each question its own `instructions`. The gateway drops top-level
`instructions`. Use `noul` for yes/no. This example uses text alone.

```json
{
  "model": "ecnu-decision",
  "state": "Submitted answer: ...",
  "questions": {
    "topic": {"type": "choice", "instructions": "Which subject is this?",
              "criteria": {"math": "Mathematics", "physics": "Physics"}},
    "complete": {"type": "noul", "instructions": "Is every part answered?"},
    "quality": {"type": "score", "instructions": "Rate the argument.",
                "criteria": ["weak", "adequate", "strong"]}
  }
}
```

For yes/no, read `noul` (`probabilities.yes`). `confidence` is the largest
class probability and can be high for a clear **no**. A score is a
probability-weighted zero-based index. Validate thresholds against labelled
data. Check `gateway.requested_model` when the response shows a backend label.

Send the prepared `state` and `questions` above. Handle gateway `detail` and
backend `error` separately. Only rely on [temporary free pricing](https://developer.ecnu.edu.cn/vitepress/llm/limit.html)
while it applies.

```python
import os
import requests

if state is None or not isinstance(questions, dict) or not 1 <= len(questions) <= 64:
    raise ValueError("Provide one state and 1 to 64 questions keyed by ID")
response = requests.post(
    "https://chat.ecnu.edu.cn/open/api/v1/systemone",
    headers={"Authorization": f"Bearer {os.environ['ECNU_API_KEY']}"},
    json={"model": "ecnu-decision", "state": state, "questions": questions},
    timeout=190,  # the gateway itself times out at about 180 seconds
    allow_redirects=False,
)
if not 200 <= response.status_code < 300:
    raise RuntimeError(f"Decision request failed with HTTP {response.status_code}")
body = response.json()
answers = body.get("answers") if isinstance(body, dict) else None
if not isinstance(answers, dict) or set(answers) != set(questions):
    raise RuntimeError("Answers do not match the submitted question IDs")
for question_id, answer in answers.items():
    if not isinstance(answer, dict) or answer.get("type") != questions[question_id]["type"]:
        raise RuntimeError(f"Unexpected answer type for {question_id}")
    probabilities = answer.get("probabilities")
    values = list(probabilities.values()) if isinstance(probabilities, dict) else []
    confidence = answer.get("confidence")
    if not values or not all(type(v) in (int, float) and 0 <= v <= 1 for v in [*values, confidence]):
        raise RuntimeError(f"Invalid probabilities for {question_id}")
    if abs(sum(values) - 1) > 1e-3 or abs(confidence - max(values)) > 1e-3:
        raise RuntimeError(f"Inconsistent probabilities for {question_id}")
```

## Thinking and tool history

[Chat](https://developer.ecnu.edu.cn/vitepress/llm/thinking.html) uses `thinking.type`
and [model-specific](models.md#current-model-snapshot) `reasoning_effort`.
Pass extensions via OpenAI's `extra_body`. To keep thinking off, omit effort
and explicitly disable thinking if the client injects defaults. The
[alias](https://developer.ecnu.edu.cn/vitepress/llm/model.html) `ecnu-reasoner`
enables thinking on Max.

[Responses](https://developer.ecnu.edu.cn/vitepress/llm/api/responses.html)
maps `reasoning.effort` and [Messages](https://developer.ecnu.edu.cn/vitepress/llm/api/anthropic.html)
maps `output_config.effort`. Both explicitly document `medium` as a valid
input mapping to `high` on Plus when thinking is enabled. Leave it in place
when that is the intent. Use `none` to disable thinking on these protocols.
Acceptance alone cannot establish the effective tier.

In [2026-12-29 tests](https://github.com/ECNU/EduWork-ECNU/issues/110),
setting effort to `low` alone triggered thinking on Chat, Responses and Messages.

For a tool exchange, append the complete actual assistant message before the
matching tool results. ECNU documents preserving `reasoning_content` for
thinking-mode tool calls through subsequent user turns. Keep it only in process
memory. Returned fields [vary](engineering.md#responses-and-usage):
preserve what exists, do not fabricate a missing field, and do not infer thinking
was disabled from its absence.

Integration fragment for an existing **direct-HTTP** loop; `assistant_message`
is the original response message, `tool_results` contains already validated,
authorized tool results, and each result has a matching call ID:

```python
from copy import deepcopy

messages.append(deepcopy(assistant_message))
for call_id, result_text in tool_results:
    messages.append({
        "role": "tool",
        "tool_call_id": call_id,
        "content": result_text,
    })
# Send this continuing history, and retain it for the next user turn.
# Do not print or persist reasoning_content, reasoning, or private tool output.
```

For an OpenAI SDK Chat Completions response, first obtain `assistant_message`
for the fragment above:

```python
assistant_message = response.choices[0].message.model_dump(
    mode="json", exclude_unset=True
)
```

This retains returned extension fields without adding absent optional fields.
Only execute complete, validated tool arguments, not partial streamed JSON.
For other SDKs/frameworks, check their serialization; do not blindly convert
Responses or Anthropic blocks into Chat roles. An endpoint smoke pass is not
proof that a framework adapter works.

## Anthropic SDK

Use the [Messages base](https://developer.ecnu.edu.cn/vitepress/llm/api/anthropic.html)
with Anthropic Python 2.x.

```python
import os
import httpx2
from anthropic import Anthropic

with Anthropic(
    api_key=os.environ["ECNU_API_KEY"],
    base_url="https://chat.ecnu.edu.cn/open/api/anthropic",
    timeout=60.0,
    max_retries=0,
    http_client=httpx2.Client(follow_redirects=False),
) as client:
    message = client.messages.create(
        model="ecnu-plus",
        max_tokens=128,
        messages=[{"role": "user", "content": "Reply with a short greeting."}],
    )
text = "".join(block.text for block in message.content if block.type == "text")
if message.stop_reason != "end_turn" or not text.strip():
    raise RuntimeError("Incomplete or empty response")
print(text)
```

Use plain model names. The [Anthropic guide](https://developer.ecnu.edu.cn/vitepress/llm/api/anthropic.html)
retired the `[1m]` suffix. A client that compacts context early may need
its own [window setting](https://developer.ecnu.edu.cn/vitepress/llm/agent/claude-code.html).
With Anthropic 2.25.0 the example sends `Authorization: Bearer` in an
offline transport check. The guide uses `ANTHROPIC_AUTH_TOKEN`. Check the
actual header scheme on other versions without logging the credential.
