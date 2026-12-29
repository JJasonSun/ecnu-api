#!/usr/bin/env python3
"""Serial, sanitized, budgeted live checks for the ECNU API.

The default ``auth`` profile does not make billable POST requests. API hosts
are fixed, credentials come only from ``ECNU_API_KEY``, and POST requests are
never retried. Reports contain response structure, never generated content.
"""

from __future__ import annotations

import argparse
import base64
import importlib.metadata
import json
import math
import os
import platform
import re
import struct
import time
import zlib
from contextlib import closing
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Iterable, Iterator, Mapping
from urllib.error import HTTPError, URLError
from urllib.request import HTTPRedirectHandler, Request, build_opener

OPENAI_BASE = "https://chat.ecnu.edu.cn/open/api/v1"
ANTHROPIC_BASE = "https://chat.ecnu.edu.cn/open/api/anthropic"
ANTHROPIC_MESSAGES_URL = ANTHROPIC_BASE + "/v1/messages"
DEFAULT_MAX_CREDITS = 50.0
# https://developer.ecnu.edu.cn/vitepress/llm/limit.html
# Off-peak credits per million tokens: uncached input and output.
DIALOG_RATES = {"ecnu-plus": (80, 320), "ecnu-max": (300, 1200)}
BEIJING = timezone(timedelta(hours=8))
# Local allowance for short synthetic prompts including protocol wrappers.
SHORT_PROMPT_TOKENS = 256
PLUS_CHAT_TIERS = ("low", "high", "xhigh")
MAX_ERROR_TEXT = 1000
MAX_SANITIZED_ITEMS = 30
MAX_RESPONSE_BYTES = 8 * 1024 * 1024
MAX_STREAM_BYTES = 1024 * 1024
MAX_STREAM_EVENTS = 1000
MAX_STREAM_SECONDS = 120.0
PROFILES = ("auth", "core", "compatibility", "billable", "all")
CHAT = OPENAI_BASE + "/chat/completions"
RESPONSES = OPENAI_BASE + "/responses"
EMBEDDINGS = OPENAI_BASE + "/embeddings"
RERANK = OPENAI_BASE + "/rerank"
REJECTED = (400, 422)

KEY_PATTERN = re.compile(r"\bsk-[A-Za-z0-9_-]{8,}\b")
BEARER_PATTERN = re.compile(
    r"(?i)(authorization\s*[:=]\s*bearer\s+)[^\s,;\"']+"
)
DATA_URL_PATTERN = re.compile(r"data:[^\s,;]+;base64,[A-Za-z0-9+/=_-]+", re.I)
BASE64_PATTERN = re.compile(r"(?<![A-Za-z0-9+/=_-])[A-Za-z0-9+/]{128,}={0,2}")
URL_PATTERN = re.compile(r"https?://[^\s\"'<>]+", re.I)

IMPORTANT_RESPONSE_HEADERS = frozenset(
    {
        "content-type",
        "content-length",
        "content-rate",
        "content-channels",
        "content-bits",
        "request-id",
        "x-request-id",
        "x-trace-id",
        "trace-id",
        "x-ratelimit-limit",
        "x-ratelimit-remaining",
        "x-ratelimit-reset",
        "retry-after",
    }
)

ECHO_TOOL = {
    "type": "function",
    "function": {
        "name": "echo",
        "description": "Return the supplied value.",
        "parameters": {
            "type": "object",
            "properties": {"value": {"type": "string"}},
            "required": ["value"],
        },
    },
}

STRUCTURED_SCHEMA = {
    "type": "object",
    "properties": {
        "name": {"type": "string"},
        "department": {"type": "string"},
    },
    "required": ["name", "department"],
    "additionalProperties": False,
}


@dataclass(frozen=True)
class HttpResult:
    status: int | None
    headers: dict[str, str]
    body: bytes
    transport_error: str | None = None


@dataclass(frozen=True)
class Execution:
    response: HttpResult
    transport: str
    attempts: int = 1


@dataclass(frozen=True)
class SkipExecution:
    reason: str


@dataclass(frozen=True)
class CaseSpec:
    case_id: str
    endpoint: str
    payload: dict[str, Any] | None
    response_kind: str
    documented_expectation: str
    profile: str = "core"
    reject_param: str | None = None
    expect_thinking: bool | None = None
    executor: Callable[[RunContext, CaseSpec], Execution | SkipExecution] | None = None

    @property
    def expected_statuses(self) -> tuple[int, ...]:
        return REJECTED if self.reject_param else (200,)

    @property
    def model(self) -> str | None:
        return self.payload["model"] if self.payload else None

    @property
    def method(self) -> str:
        return "POST" if self.payload is not None else "GET"


@dataclass
class CreditBudget:
    limit: float
    planned: float = 0.0
    reserved: float = 0.0
    exhausted: bool = False

    def __post_init__(self) -> None:
        if not math.isfinite(self.limit) or self.limit < 0:
            raise ValueError("credit limit must be finite and non-negative")

    def reserve(self, credits: float) -> bool:
        """Reserve before sending; an ambiguous request can still consume credits."""
        if credits <= 0:
            return True
        if self.exhausted or self.reserved + credits > self.limit + 1e-9:
            self.exhausted = True
            return False
        self.reserved += credits
        return True

    def release_unattempted(self, credits: float) -> None:
        """Release a reservation only when execution proves no wire attempt occurred."""
        if credits > 0:
            self.reserved = max(0.0, self.reserved - credits)


@dataclass
class RunContext:
    api_key: str
    timeout: float
    budget: CreditBudget
    assistant: dict[str, Any] | None = None
    stop_reason: str | None = None


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def package_version(name: str) -> str | None:
    try:
        return importlib.metadata.version(name)
    except importlib.metadata.PackageNotFoundError:
        return None


def redact_text(text: str, secrets: Iterable[str] = ()) -> str:
    """Redact credentials, encoded media, and potentially one-time URLs."""
    redacted = text
    for secret in secrets:
        if secret:
            redacted = redacted.replace(secret, "[REDACTED_API_KEY]")
    redacted = BEARER_PATTERN.sub(r"\1[REDACTED_API_KEY]", redacted)
    redacted = KEY_PATTERN.sub("[REDACTED_API_KEY]", redacted)
    redacted = DATA_URL_PATTERN.sub("[REDACTED_BASE64_DATA]", redacted)
    redacted = BASE64_PATTERN.sub("[REDACTED_BASE64_DATA]", redacted)
    return URL_PATTERN.sub("[REDACTED_URL]", redacted)


def _content_length(value: Any) -> int:
    if value is None:
        return 0
    if isinstance(value, str):
        return len(value)
    try:
        return len(json.dumps(value, ensure_ascii=False))
    except (TypeError, ValueError):
        return len(str(value))


def sanitize_value(value: Any, secrets: Iterable[str] = ()) -> Any:
    """Return a bounded JSON value without auth, reasoning, URLs, or media."""
    if isinstance(value, str):
        return redact_text(value, secrets)[:MAX_ERROR_TEXT]
    if isinstance(value, bytes):
        return {"byte_count": len(value)}
    if isinstance(value, list):
        return [sanitize_value(item, secrets) for item in value[:MAX_SANITIZED_ITEMS]]
    if isinstance(value, dict):
        result: dict[str, Any] = {}
        for index, (key, item) in enumerate(value.items()):
            if index >= MAX_SANITIZED_ITEMS:
                result["..."] = "truncated"
                break
            text_key = str(key)
            lowered = text_key.lower().replace("-", "_")
            if lowered in {
                "authorization",
                "x_api_key",
                "api_key",
                "token",
                "access_token",
                "client_secret",
                "ticket",
            }:
                result[text_key] = "[REDACTED]"
            elif lowered in {"reasoning_content", "reasoning"}:
                result[lowered + "_present"] = item is not None
                result[lowered + "_length"] = _content_length(item)
            elif lowered in {
                "messages",
                "input",
                "inputs",
                "prompt",
                "prompts",
                "content",
                "contents",
                "output",
                "outputs",
                "completion",
                "completions",
                "query",
                "queries",
                "document",
                "documents",
                "image_url",
                "text",
                "data",
                "request",
                "body",
                "payload",
                "argument",
                "arguments",
                "parameters",
                "source",
            }:
                result[text_key + "_present"] = item is not None
                result[text_key + "_length"] = _content_length(item)
            elif lowered in {"b64_json", "base64", "audio", "image_data"} and isinstance(item, str):
                result[text_key + "_present"] = bool(item)
                result[text_key + "_length"] = len(item)
            elif lowered in {"url", "download_url", "one_time_url"}:
                result[text_key + "_present"] = bool(item)
            else:
                result[text_key] = sanitize_value(item, secrets)
        return result
    if value is None or isinstance(value, (bool, int, float)):
        return value
    return redact_text(str(value), secrets)[:MAX_ERROR_TEXT]


def parse_json(body: bytes) -> Any | None:
    try:
        return json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return None


def bounded_error_sample(body: bytes, secrets: Iterable[str] = ()) -> str:
    parsed = parse_json(body)
    if parsed is None:
        sample = redact_text(body.decode("utf-8", errors="replace"), secrets)
    else:
        sample = json.dumps(
            sanitize_value(parsed, secrets), ensure_ascii=False, separators=(",", ":")
        )
    if len(sample) > MAX_ERROR_TEXT:
        return sample[: MAX_ERROR_TEXT - 14] + "...[truncated]"
    return sample


def extract_important_headers(headers: Mapping[str, str], secrets: Iterable[str] = ()) -> dict[str, str]:
    lowered = {str(key).lower(): str(value) for key, value in headers.items()}
    return {
        key: redact_text(lowered[key], secrets)[:MAX_ERROR_TEXT]
        for key in sorted(IMPORTANT_RESPONSE_HEADERS)
        if key in lowered
    }


def _read_bounded(stream: Any, limit: int) -> tuple[bytes, bool]:
    data = stream.read(limit + 1)
    return data[:limit], len(data) > limit


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(
        self,
        req: Any,
        fp: Any,
        code: int,
        msg: str,
        headers: Any,
        newurl: str,
    ) -> None:
        return None


_API_OPENER = build_opener(_NoRedirect())


def _open_api_request(req: Request, timeout: float) -> Any:
    """Open one request without following or forwarding auth across redirects."""
    return _API_OPENER.open(req, timeout=timeout)


def request(
    method: str,
    url: str,
    *,
    headers: Mapping[str, str] | None = None,
    payload: Mapping[str, Any] | None = None,
    timeout: float = 30.0,
) -> HttpResult:
    """Make exactly one request; there is deliberately no retry loop."""
    data = None
    request_headers = dict(headers or {})
    if payload is not None:
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        request_headers.setdefault("Content-Type", "application/json")
    req = Request(url=url, data=data, headers=request_headers, method=method)
    try:
        with _open_api_request(req, timeout) as response:
            body, exceeded = _read_bounded(response, MAX_RESPONSE_BYTES)
            return HttpResult(
                response.status,
                {key.lower(): value for key, value in response.headers.items()},
                body,
                "response byte limit exceeded" if exceeded else None,
            )
    except HTTPError as exc:
        body, exceeded = _read_bounded(exc, MAX_RESPONSE_BYTES)
        return HttpResult(
            exc.code,
            {key.lower(): value for key, value in (exc.headers or {}).items()},
            body,
            "error response byte limit exceeded" if exceeded else None,
        )
    except (URLError, TimeoutError, OSError) as exc:
        return HttpResult(None, {}, b"", type(exc).__name__)


def stream_request(
    url: str,
    *,
    headers: Mapping[str, str],
    payload: Mapping[str, Any],
    timeout: float,
) -> HttpResult:
    """Read SSE incrementally and stop immediately after the [DONE] event."""
    request_headers = dict(headers)
    request_headers.setdefault("Content-Type", "application/json")
    req = Request(
        url=url,
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers=request_headers,
        method="POST",
    )
    deadline = time.monotonic() + min(timeout, MAX_STREAM_SECONDS)
    try:
        with _open_api_request(req, min(timeout, MAX_STREAM_SECONDS)) as response:
            chunks: list[bytes] = []
            byte_count = 0
            event_count = 0
            while True:
                if time.monotonic() > deadline:
                    return HttpResult(
                        response.status,
                        {key.lower(): value for key, value in response.headers.items()},
                        b"".join(chunks),
                        "stream wall-time limit exceeded",
                    )
                line = response.readline(MAX_STREAM_BYTES + 1)
                if not line:
                    break
                byte_count += len(line)
                if byte_count > MAX_STREAM_BYTES:
                    return HttpResult(
                        response.status,
                        {key.lower(): value for key, value in response.headers.items()},
                        b"".join(chunks),
                        "stream byte limit exceeded",
                    )
                chunks.append(line)
                if line.startswith(b"data:"):
                    event_count += 1
                    if event_count > MAX_STREAM_EVENTS:
                        return HttpResult(
                            response.status,
                            {key.lower(): value for key, value in response.headers.items()},
                            b"".join(chunks),
                            "stream event limit exceeded",
                        )
                    if line[5:].strip() == b"[DONE]":
                        break
            return HttpResult(
                response.status,
                {key.lower(): value for key, value in response.headers.items()},
                b"".join(chunks),
            )
    except HTTPError as exc:
        body, exceeded = _read_bounded(exc, MAX_ERROR_TEXT)
        return HttpResult(
            exc.code,
            {key.lower(): value for key, value in (exc.headers or {}).items()},
            body,
            "stream error response byte limit exceeded" if exceeded else None,
        )
    except (URLError, TimeoutError, OSError) as exc:
        return HttpResult(None, {}, b"", type(exc).__name__)


def _png_chunk(kind: bytes, data: bytes) -> bytes:
    return (
        struct.pack(">I", len(data))
        + kind
        + data
        + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF)
    )


def make_test_png(width: int = 16, height: int = 16) -> bytes:
    """Return a tiny white PNG containing a centered red square."""
    rows = []
    for y in range(height):
        row = bytearray([0])
        for x in range(width):
            red = width // 4 <= x < 3 * width // 4 and height // 4 <= y < 3 * height // 4
            row.extend((255, 0, 0, 255) if red else (255, 255, 255, 255))
        rows.append(bytes(row))
    header = struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0)
    return (
        b"\x89PNG\r\n\x1a\n"
        + _png_chunk(b"IHDR", header)
        + _png_chunk(b"IDAT", zlib.compress(b"".join(rows)))
        + _png_chunk(b"IEND", b"")
    )


def _usage_keys(payload: Mapping[str, Any]) -> list[str]:
    usage = payload.get("usage")
    return sorted(str(key) for key in usage) if isinstance(usage, dict) else []


def _safe_model_label(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    if value.startswith(("/", "\\")) or re.match(r"^[A-Za-z]:[\\/]", value):
        return "[REDACTED_BACKEND_PATH]"
    return redact_text(value)[:200]


def _numeric_counters(value: Any) -> Any:
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)) and math.isfinite(float(value)) and value >= 0:
        return value
    if isinstance(value, dict):
        result = {
            str(key): counter
            for key, item in list(value.items())[:MAX_SANITIZED_ITEMS]
            if (counter := _numeric_counters(item)) is not None
        }
        return result or None
    return None


def _usage_counters(payload: Mapping[str, Any]) -> dict[str, Any]:
    usage = _numeric_counters(payload.get("usage"))
    return usage if isinstance(usage, dict) else {}


def _chat_message(payload: Any) -> Mapping[str, Any] | None:
    if not isinstance(payload, dict):
        return None
    choices = payload.get("choices")
    if not isinstance(choices, list) or not choices or not isinstance(choices[0], dict):
        return None
    message = choices[0].get("message")
    return message if isinstance(message, dict) else None


def _text_length(value: Any) -> int:
    return len(value) if isinstance(value, str) else 0


def _summarize_chat(payload: Mapping[str, Any]) -> dict[str, Any]:
    choices = payload.get("choices")
    first = choices[0] if isinstance(choices, list) and choices and isinstance(choices[0], dict) else {}
    finish_reason = first.get("finish_reason")
    message = _chat_message(payload) or {}
    content = message.get("content")
    reasoning = message.get("reasoning_content")
    calls = message.get("tool_calls")
    calls = calls if isinstance(calls, list) else []
    valid_echo = False
    if len(calls) == 1:
        call = calls[0]
        function = call.get("function") if isinstance(call, dict) else None
        function = function if isinstance(function, dict) else {}
        raw = function.get("arguments")
        try:
            arguments = json.loads(raw) if isinstance(raw, str) else None
        except json.JSONDecodeError:
            arguments = None
        valid_echo = function.get("name") == "echo" and arguments == {"value": "ping"}
    return {
        "valid_json": True,
        "top_level_keys": sorted(payload.keys()),
        "choice_count": len(choices) if isinstance(choices, list) else 0,
        "finish_reason": finish_reason if finish_reason in ("stop", "length", "tool_calls", "content_filter", "function_call") else None,
        "model": _safe_model_label(payload.get("model")),
        "content_present": isinstance(content, str) and bool(content.strip()),
        "content_length": _text_length(content),
        "reasoning_content_present": isinstance(reasoning, str) and bool(reasoning.strip()),
        "reasoning_content_length": _text_length(reasoning),
        "tool_call_count": len(calls),
        "valid_echo": valid_echo,
        "usage_keys": _usage_keys(payload),
        "usage_counters": _usage_counters(payload),
    }


def _summarize_stream(body: bytes) -> dict[str, Any]:
    data_count = json_count = empty_count = text_count = reasoning_count = 0
    reasoning_length = 0
    usage_counters: dict[str, Any] = {}
    done = error = malformed = False
    finish_reason = None
    for line in body.decode("utf-8", errors="replace").splitlines():
        if line.startswith("event:") and line[6:].strip() == "error":
            error = True
        if not line.startswith("data:"):
            continue
        data_count += 1
        data = line[5:].strip()
        if data == "[DONE]":
            done = True
            break
        if not data:
            empty_count += 1
            continue
        try:
            event = json.loads(data)
        except json.JSONDecodeError:
            malformed = True
            continue
        json_count += 1
        if not isinstance(event, dict):
            malformed = True
            continue
        if event.get("error") is not None or event.get("type") == "error":
            error = True
        if isinstance(event.get("usage"), dict):
            usage_counters = _usage_counters(event)
        choices = event.get("choices")
        first = choices[0] if isinstance(choices, list) and choices and isinstance(choices[0], dict) else {}
        reason = first.get("finish_reason")
        if reason is not None:
            if finish_reason is not None and reason != finish_reason:
                malformed = True
            finish_reason = reason if reason in ("stop", "length", "content_filter", "tool_calls") else "other"
        delta = first.get("delta")
        if not isinstance(delta, dict):
            empty_count += 1
            continue
        content = delta.get("content")
        reasoning = delta.get("reasoning_content")
        if isinstance(content, str) and content.strip():
            text_count += 1
        if isinstance(reasoning, str) and reasoning:
            reasoning_count += 1
            reasoning_length += len(reasoning)
        if not content and not reasoning:
            empty_count += 1
    return {
        "sse_data_event_count": data_count,
        "json_event_count": json_count,
        "text_delta_event_count": text_count,
        "empty_chunk_count": empty_count,
        "done_event_present": done,
        "error_event_present": error,
        "malformed_event_present": malformed,
        "finish_reason": finish_reason,
        "reasoning_content_present": reasoning_count > 0,
        "reasoning_content_length": reasoning_length,
        "usage_keys": sorted(usage_counters),
        "usage_counters": usage_counters,
    }


def _summarize_responses(payload: Mapping[str, Any]) -> dict[str, Any]:
    output = payload.get("output")
    items = [item for item in output if isinstance(item, dict)] if isinstance(output, list) else []
    messages = [item for item in items if item.get("type") == "message"]
    parts = [
        part for item in messages if isinstance(item.get("content"), list)
        for part in item["content"] if isinstance(part, dict)
    ]
    status = payload.get("status")
    return {
        "status": status if status in ("completed", "incomplete", "failed") else None,
        "messages_complete": all(item.get("status", "completed") == "completed" for item in messages),
        "output_text_present": any(
            part.get("type") == "output_text" and isinstance(part.get("text"), str)
            and part["text"].strip() for part in parts
        ),
        "reasoning_content_present": any(
            item.get("type") == "reasoning" and (item.get("content") or item.get("summary"))
            for item in items
        ),
        "usage_keys": _usage_keys(payload),
        "usage_counters": _usage_counters(payload),
    }


def _vector_length(embedding: list[Any] | str) -> int:
    """Count floats in a list or in an encoding_format=base64 float32 string."""
    if isinstance(embedding, list):
        return len(embedding)
    try:
        size = len(base64.b64decode(embedding, validate=True))
    except ValueError:
        return 0
    return size // 4 if size % 4 == 0 else 0


def _summarize_embedding(payload: Mapping[str, Any]) -> dict[str, Any]:
    data = payload.get("data")
    items = data if isinstance(data, list) else []
    return {
        "valid_json": True,
        "top_level_keys": sorted(payload.keys()),
        "count": len(items),
        "indexes": [item.get("index") for item in items if isinstance(item, dict)],
        "vector_lengths": [_vector_length(item.get("embedding")) for item in items if isinstance(item, dict) and isinstance(item.get("embedding"), (list, str))],
        "model": _safe_model_label(payload.get("model")),
        "usage_keys": _usage_keys(payload),
        "usage_counters": _usage_counters(payload),
    }


def _summarize_rerank(payload: Mapping[str, Any]) -> dict[str, Any]:
    results = payload.get("results")
    items = results if isinstance(results, list) else []
    return {
        "valid_json": True,
        "top_level_keys": sorted(payload.keys()),
        "result_count": len(items),
        "indexes": [item.get("index") for item in items if isinstance(item, dict)],
        "score_types": [type(item.get("relevance_score")).__name__ for item in items if isinstance(item, dict)],
        "documents_present": ["document" in item for item in items if isinstance(item, dict)],
    }


def _decision_value_matches(answer: dict, probabilities: dict, question: dict) -> bool:
    kind = question["type"]
    value = answer.get(kind)
    if kind == "choice":
        return (
            isinstance(value, str) and probabilities.keys() == question["criteria"].keys()
            and probabilities.get(value) == max(probabilities.values())
        )
    if type(value) not in (int, float):
        return False
    if kind == "noul":
        return (
            probabilities.keys() == {"yes", "no"}
            and 0 <= value <= 1 and abs(value - probabilities["yes"]) <= 1e-3
        )
    # Score keys are zero-based indexes, independent of JSON key order.
    indexes = range(len(question["criteria"]))
    if not 0 <= value <= len(indexes) - 1 or probabilities.keys() != {str(i) for i in indexes}:
        return False
    return abs(value - sum(i * probabilities[str(i)] for i in indexes)) <= 1e-3


def _summarize_decision(payload: Mapping[str, Any]) -> dict[str, Any]:
    answers = payload.get("answers")
    items = answers if isinstance(answers, dict) else {}
    types: dict[str, Any] = {}
    probabilities_valid: dict[str, bool] = {}
    answers_valid: dict[str, bool] = {}
    for question_id, answer in list(items.items())[:MAX_SANITIZED_ITEMS]:
        answer = answer if isinstance(answer, dict) else {}
        probabilities = answer.get("probabilities")
        values = list(probabilities.values()) if isinstance(probabilities, dict) else []
        numeric = bool(values) and all(
            isinstance(value, (int, float)) and not isinstance(value, bool) and 0 <= value <= 1
            for value in values
        )
        confidence = answer.get("confidence")
        types[question_id] = answer.get("type")
        probabilities_valid[question_id] = (
            numeric
            and abs(sum(values) - 1) <= 1e-3
            and type(confidence) in (int, float) and 0 <= confidence <= 1
            and abs(confidence - max(values)) <= 1e-3
        )
        answers_valid[question_id] = (
            probabilities_valid[question_id] and question_id in DECISION_QUESTIONS
            and _decision_value_matches(answer, probabilities, DECISION_QUESTIONS[question_id])
        )
    gateway = payload.get("gateway")
    return {
        "valid_json": True,
        "top_level_keys": sorted(payload.keys()),
        "answer_types": types,
        "probabilities_valid": probabilities_valid,
        "answers_valid": answers_valid,
        "requested_model": _safe_model_label(gateway.get("requested_model")) if isinstance(gateway, dict) else None,
        "usage_keys": _usage_keys(payload),
        "usage_counters": _usage_counters(payload),
    }


def _summarize_anthropic(payload: Mapping[str, Any]) -> dict[str, Any]:
    content = payload.get("content")
    blocks = [b for b in content if isinstance(b, dict)] if isinstance(content, list) else []
    stop = payload.get("stop_reason")
    return {
        "stop_reason": stop if stop in ("end_turn", "max_tokens", "tool_use", "stop_sequence") else None,
        "text_present": any(
            b.get("type") == "text" and isinstance(b.get("text"), str) and b["text"].strip()
            for b in blocks
        ),
        "reasoning_content_present": any(
            b.get("type") == "thinking" and isinstance(b.get("thinking"), str) and b["thinking"].strip()
            for b in blocks
        ),
        "model": _safe_model_label(payload.get("model")),
        "usage_counters": _usage_counters(payload),
    }


def _summarize_structured(
    payload: Mapping[str, Any], *, require_schema: bool = True
) -> dict[str, Any]:
    def reject_constant(value: str) -> None:
        raise ValueError("Non-JSON numeric constant")

    result = _summarize_chat(payload)
    content = (_chat_message(payload) or {}).get("content")
    parsed = None
    if isinstance(content, str):
        try:
            parsed = json.loads(content, parse_constant=reject_constant)
        except ValueError:
            pass
    choices = payload.get("choices")
    first = choices[0] if isinstance(choices, list) and choices else None
    result.update(
        {
            "structured_json_valid": isinstance(parsed, dict),
            "finish_reason_stop": isinstance(first, dict) and first.get("finish_reason") == "stop",
        }
    )
    if not require_schema:
        return result
    required = isinstance(parsed, dict) and all(isinstance(parsed.get(key), str) for key in ("name", "department"))
    extras = set(parsed) - {"name", "department"} if isinstance(parsed, dict) else set()
    result.update(
        {
            "required_fields_valid": required,
            "additional_property_count": len(extras),
            "schema_valid": required and not extras,
            "semantic_match": isinstance(parsed, dict) and parsed.get("name") == "张三" and parsed.get("department") == "数据科学部",
        }
    )
    return result


def _summarize_image(payload: Mapping[str, Any]) -> dict[str, Any]:
    # Check the bytes promised by response_format, never fetch a returned URL.
    data = payload.get("data")
    image = data[0] if isinstance(data, list) and len(data) == 1 else None
    value = image.get("b64_json") if isinstance(image, dict) else None
    try:
        media = base64.b64decode(value, validate=True) if isinstance(value, str) else b""
    except ValueError:
        media = b""
    return {
        "byte_count": len(media),
        "image_signature": media.startswith((b"\x89PNG\r\n\x1a\n", b"\xff\xd8\xff")),
        "rejected": bool(payload.get("err_message")),
    }


def _error_params(payload: dict) -> list[str]:
    # ECNU can return a validation path such as body.input.constrained-str.
    fields = set()
    for key in ("error", "detail"):
        issue = payload.get(key)
        if isinstance(issue, dict) and isinstance(issue.get("param"), str):
            root = re.split(r"[.\[,]", issue["param"].removeprefix("body."), maxsplit=1)[0]
            fields.add(root)
        elif isinstance(issue, list):
            for item in issue:
                loc = item.get("loc") if isinstance(item, dict) else None
                if isinstance(loc, list) and len(loc) >= 2 and loc[0] == "body" and isinstance(loc[1], str):
                    fields.add(loc[1])
    return sorted(fields)


def summarize_response(kind: str, response: HttpResult, *, secrets: Iterable[str] = ()) -> dict[str, Any]:
    """Summarize successful structure or one bounded sanitized error sample."""
    if response.transport_error:
        return {"transport_error": redact_text(response.transport_error, secrets)[:MAX_ERROR_TEXT]}
    if response.status is None:
        return {}
    if kind == "tts" and response.status < 400:
        pcm_headers = {
            key: response.headers.get(key)
            for key in ("content-rate", "content-channels", "content-bits")
        }
        return {
            "byte_count": len(response.body),
            "content_type": response.headers.get("content-type", "").split(";", 1)[0].lower(),
            "content_disposition_present": bool(response.headers.get("content-disposition")),
            "pcm_headers": pcm_headers,
            "pcm_headers_complete": all(pcm_headers.values()),
        }
    if kind == "stream" and response.status < 400:
        return _summarize_stream(response.body)
    payload = parse_json(response.body)
    if response.status >= 400:
        result = {
            "valid_json": payload is not None,
            "error_params": sanitize_value(_error_params(payload), secrets) if isinstance(payload, dict) else [],
            "error_body_sample": bounded_error_sample(response.body, secrets),
            "detail_type": type(payload.get("detail")).__name__ if isinstance(payload, dict) and "detail" in payload else None,
            "error_top_level_keys": sorted(payload.keys()) if isinstance(payload, dict) else [],
            "error_value_type": type(payload.get("error")).__name__ if isinstance(payload, dict) and "error" in payload else None,
        }
        detail = payload.get("detail") if isinstance(payload, dict) else None
        if isinstance(detail, dict):
            for field in ("allowed", "native_allowed"):
                if isinstance(detail.get(field), list):
                    result[field] = sanitize_value(detail[field], secrets)
        return result
    if not isinstance(payload, dict):
        return {"valid_json": False, "body_bytes": len(response.body)}
    if kind == "models":
        data = payload.get("data")
        ids = [item.get("id") for item in data if isinstance(item, dict)] if isinstance(data, list) else []
        return {"model_ids": [_safe_model_label(x) for x in ids[:100] if isinstance(x, str) and x.strip()]}
    if kind == "vision":
        result = _summarize_chat(payload)
        text = (_chat_message(payload) or {}).get("content")
        # A different answer cannot distinguish misrecognition from a dropped image.
        result["target_matched"] = isinstance(text, str) and text.strip().casefold() == "red square"
        return result
    if kind in {"structured", "structured_object"}:
        return _summarize_structured(payload, require_schema=kind == "structured")
    if kind == "langchain":
        return {key: payload.get(key) for key in ("vector_lengths", "input_is_strings", "dimensions_present")}
    summarize = {
        "chat": _summarize_chat, "thinking_tool": _summarize_chat,
        "responses": _summarize_responses, "anthropic": _summarize_anthropic,
        "embedding": _summarize_embedding, "rerank": _summarize_rerank,
        "decision": _summarize_decision, "image": _summarize_image,
    }
    return summarize[kind](payload)


def response_matches(kind: str, status: int | None, shape: Mapping[str, Any]) -> bool:
    if status != 200:
        return False
    if kind == "models":
        return bool(shape.get("model_ids"))
    if kind in {"chat", "vision"}:
        return (
            bool(shape.get("content_present")) and shape.get("finish_reason") == "stop"
            and (kind == "vision" or bool(shape.get("usage_keys")))
        )
    if kind in {"structured", "structured_object"}:
        return (
            bool(shape.get("choice_count"))
            and bool(shape.get("structured_json_valid"))
            and bool(shape.get("finish_reason_stop"))
            and (kind == "structured_object" or bool(shape.get("schema_valid")))
        )
    if kind == "thinking_tool":
        return (
            shape.get("finish_reason") == "tool_calls" and bool(shape.get("valid_echo"))
            and bool(shape.get("reasoning_content_present"))
        )
    if kind == "stream":
        return (
            bool(shape.get("done_event_present"))
            and bool(shape.get("text_delta_event_count"))
            and shape.get("finish_reason") == "stop"
            and not shape.get("error_event_present")
            and not shape.get("malformed_event_present")
        )
    if kind == "responses":
        return (
            shape.get("status") == "completed" and bool(shape.get("messages_complete"))
            and bool(shape.get("output_text_present")) and bool(shape.get("usage_keys"))
        )
    if kind == "anthropic":
        return shape.get("stop_reason") == "end_turn" and bool(shape.get("text_present"))
    if kind == "embedding":
        return shape.get("vector_lengths") == [1024, 1024] and shape.get("indexes") == [0, 1] and shape.get("count") == 2
    if kind == "langchain":
        return (
            shape.get("dimensions_present") is False
            and shape.get("input_is_strings") is True
            and shape.get("vector_lengths") == [1024]
        )
    if kind == "rerank":
        indexes = shape.get("indexes", [])
        scores = shape.get("score_types", [])
        return (
            shape.get("result_count") == len(indexes) == len(scores) == 2
            and all(type(i) is int and 0 <= i < 3 for i in indexes) and len(set(indexes)) == 2
            and all(t in ("float", "int") for t in scores)
            and shape.get("documents_present") == [False, False]
        )
    if kind == "decision":
        validity = shape.get("answers_valid")
        return (
            shape.get("answer_types") == DECISION_EXPECTED_TYPES
            and isinstance(validity, dict) and validity.keys() == DECISION_EXPECTED_TYPES.keys()
            and all(validity.values()) and shape.get("requested_model") == "ecnu-decision"
        )
    if kind == "tts":
        return (
            bool(shape.get("byte_count")) and str(shape.get("content_type", "")).startswith("audio/")
            and bool(shape.get("content_disposition_present")) and bool(shape.get("pcm_headers_complete"))
        )
    if kind == "image":
        return bool(shape.get("image_signature")) and not shape.get("rejected")
    raise ValueError(f"No response check for {kind}")


def _counter(counters: Mapping[str, Any], *path: str) -> float | None:
    value: Any = counters
    for key in path:
        if not isinstance(value, dict):
            return None
        value = value.get(key)
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    number = float(value)
    return number if math.isfinite(number) and number >= 0 else None


def _reasoning_tokens(counters: Mapping[str, Any]) -> float | None:
    # Protocols may repeat the same counter. Missing is distinct from zero.
    counts = (
        _counter(counters, "reasoning_tokens"),
        _counter(counters, "completion_tokens_details", "reasoning_tokens"),
        _counter(counters, "output_tokens_details", "reasoning_tokens"),
    )
    return max((count for count in counts if count is not None), default=None)


def thinking_observed(shape: Mapping[str, Any]) -> bool | None:
    if shape.get("reasoning_content_present"):
        return True
    tokens = _reasoning_tokens(shape.get("usage_counters") or {})
    return None if tokens is None else tokens > 0


def case_response_matches(spec: CaseSpec, status: int | None, shape: Mapping[str, Any]) -> bool | None:
    """None means the response cannot establish the intended observation."""
    if status not in spec.expected_statuses:
        return False
    if status != 200:
        if not shape.get("valid_json"):
            return False
        if spec.reject_param not in shape.get("error_params", []):
            return None
        if spec.model == "ecnu-plus" and spec.reject_param == "reasoning_effort" and "native_allowed" in shape:
            tiers = shape["native_allowed"]
            return all(isinstance(tier, str) for tier in tiers) and set(tiers) == set(PLUS_CHAT_TIERS)
        return True
    if not response_matches(spec.response_kind, status, shape):
        return False
    if spec.response_kind == "vision" and not shape.get("target_matched"):
        return None
    if spec.expect_thinking is not None:
        observed = thinking_observed(shape)
        return None if observed is None else observed == spec.expect_thinking
    return True


# Planning allowances only. Decision has temporary free pricing and no published successor.
FIXED_ALLOWANCES = {
    "ecnu-embedding-small": 0.05, "ecnu-rerank": 0.05, "ecnu-decision": 1.0,
    "ecnu-image": 30.0, "ecnu-tts": 5.0,
}


def allowance(spec: CaseSpec, at: datetime) -> float:
    if spec.payload is None:
        return 0.0
    model = spec.payload["model"]
    if model in FIXED_ALLOWANCES:
        return FIXED_ALLOWANCES[model]
    local = at.astimezone(BEIJING)
    multiplier = 2 if local.weekday() < 5 and 8 <= local.hour < 22 else 1
    input_rate, output_rate = DIALOG_RATES[model]
    output = spec.payload["max_output_tokens" if spec.endpoint == RESPONSES else "max_tokens"]
    # Allow for image tokens or the first turn's reasoning and tool history.
    inputs = 1280 if spec.response_kind == "vision" or "tools" in spec.payload else SHORT_PROMPT_TOKENS
    return multiplier * (inputs * input_rate + output * output_rate) / 1_000_000


def raw_executor(context: RunContext, spec: CaseSpec) -> Execution | SkipExecution:
    headers = {"Authorization": f"Bearer {context.api_key}"}
    if spec.endpoint == ANTHROPIC_MESSAGES_URL:
        headers["anthropic-version"] = "2023-06-01"
    payload = spec.payload
    if spec.case_id == "chat_thinking_tool_continue":
        assistant, context.assistant = context.assistant, None
        if not assistant or not payload:
            return SkipExecution("also select chat_thinking_tool_first in this run")
        call_id = assistant["tool_calls"][0]["id"]
        payload = {**payload, "messages": [
            *payload["messages"], assistant,
            {"role": "tool", "tool_call_id": call_id, "content": "ping"},
        ]}
    if spec.response_kind == "stream" and payload is not None:
        response = stream_request(spec.endpoint, headers=headers, payload=payload, timeout=context.timeout)
    else:
        response = request(spec.method, spec.endpoint, headers=headers, payload=payload, timeout=context.timeout)
    return Execution(response, "urllib.request")


def _bounded_sdk_content(response: Any, transport: Any) -> tuple[bytes, bool]:
    try:
        content = response.content
    except Exception:
        try:
            content = response.read()
        except Exception:
            content = b""
    if isinstance(content, str):
        content = content.encode("utf-8", errors="replace")
    body = bytes(content)
    exceeded = bool(getattr(transport, "response_limit_exceeded", False)) or len(
        body
    ) > MAX_RESPONSE_BYTES
    return body[:MAX_RESPONSE_BYTES], exceeded


def _sdk_error(exc: Exception, transport: Any = None) -> HttpResult:
    response = getattr(exc, "response", None)
    if response is not None:
        content, exceeded = _bounded_sdk_content(response, transport)
        return HttpResult(
            getattr(response, "status_code", None),
            {
                str(key).lower(): str(value)
                for key, value in getattr(response, "headers", {}).items()
            },
            content,
            "SDK response byte limit exceeded" if exceeded else None,
        )
    return HttpResult(None, {}, b"", type(exc).__name__)


class RecordingHttpxTransport:
    """Sync wrapper used to prove SDK POST attempt counts."""

    def __init__(self, inner: Any):
        self.inner = inner
        self.attempt_count = 0
        self.json_bodies: list[Any] = []
        self.response_limit_exceeded = False

    def handle_request(self, request_obj: Any) -> Any:
        import httpx2

        self.attempt_count += 1
        content = request_obj.read()
        try:
            self.json_bodies.append(json.loads(content))
        except (TypeError, UnicodeDecodeError, json.JSONDecodeError):
            self.json_bodies.append(None)
        response = self.inner.handle_request(request_obj)
        owner = self
        inner_stream = response.stream

        class BoundedStream(httpx2.SyncByteStream):
            def __iter__(self) -> Iterator[bytes]:
                total = 0
                for chunk in inner_stream:
                    remaining = MAX_RESPONSE_BYTES - total
                    if remaining <= 0:
                        owner.response_limit_exceeded = True
                        break
                    if len(chunk) > remaining:
                        owner.response_limit_exceeded = True
                        yield chunk[:remaining]
                        break
                    yield chunk
                    total += len(chunk)

            def close(self) -> None:
                inner_stream.close()

        response.stream = BoundedStream()
        return response

    def close(self) -> None:
        close = getattr(self.inner, "close", None)
        if close:
            close()


def _raw_sdk_response(raw: Any, transport: Any) -> HttpResult:
    content, exceeded = _bounded_sdk_content(raw, transport)
    return HttpResult(
        raw.status_code,
        {str(key).lower(): str(value) for key, value in raw.headers.items()},
        content,
        "SDK response byte limit exceeded" if exceeded else None,
    )


OPENAI_HTTP_REQUIREMENTS = "openai>=2.47.0 and httpx2"
LANGCHAIN_REQUIREMENT = f"LangChain checks require langchain-openai, {OPENAI_HTTP_REQUIREMENTS}"


def sdk_executor(context: RunContext, spec: CaseSpec) -> Execution | SkipExecution:
    kind = spec.response_kind
    if kind == "anthropic":
        version = package_version("anthropic")
        requirement = "Anthropic SDK check requires anthropic>=1.0.0 and httpx2"
        if version and version.startswith("0."):
            return SkipExecution(f"{requirement} (found anthropic {version})")
    else:
        requirement = LANGCHAIN_REQUIREMENT if kind == "langchain" else OPENAI_HTTP_REQUIREMENTS
    try:
        import httpx2
        if kind == "anthropic":
            from anthropic import Anthropic
        else:
            from openai import DefaultHttpx2Client, OpenAI
            if kind == "langchain":
                from langchain_openai import OpenAIEmbeddings
    except ImportError:
        return SkipExecution(requirement)

    transport = RecordingHttpxTransport(httpx2.HTTPTransport())
    http_client = httpx2.Client if kind == "anthropic" else DefaultHttpx2Client
    with closing(http_client(transport=transport, timeout=context.timeout, follow_redirects=False)) as http:
        options = dict(
            api_key=context.api_key, timeout=context.timeout, max_retries=0, http_client=http,
            base_url=ANTHROPIC_BASE if kind == "anthropic" else OPENAI_BASE,
        )
        payload = spec.payload or {}
        try:
            if kind == "langchain":
                sdk = "langchain-openai"
                embeddings = OpenAIEmbeddings(**options, model=spec.model, check_embedding_ctx_length=False)
                vector = embeddings.embed_query(payload["input"])
                sent = transport.json_bodies[-1]
                shape = {
                    "vector_lengths": [len(vector)], "dimensions_present": "dimensions" in sent,
                    "input_is_strings": sent.get("input") in (payload["input"], [payload["input"]]),
                }
                response = HttpResult(200, {}, json.dumps(shape).encode())
            else:
                sdk = "anthropic" if kind == "anthropic" else "openai"
                resource = Anthropic(**options).messages if kind == "anthropic" else OpenAI(**options).chat.completions
                response = _raw_sdk_response(resource.with_raw_response.create(**payload), transport)
        except Exception as exc:
            response = _sdk_error(exc, transport)
    return Execution(response, f"{sdk} {package_version(sdk)}", transport.attempt_count)


def _chat_payload(model: str, max_tokens: int = 16) -> dict[str, Any]:
    return {
        "model": model,
        "messages": [
            {"role": "user", "content": "只回复字符串 ECNU_OK，不要添加其他文字。"}
        ],
        "max_tokens": max_tokens,
    }


DECISION_QUESTIONS = {
    "topic": {
        "type": "choice",
        "instructions": "这段文字属于哪个学科？",
        "criteria": {"math": "数学", "physics": "物理"},
    },
    "complete": {"type": "noul", "instructions": "文字是否给出了结论？"},
    "quality": {
        "type": "score",
        "instructions": "表述清晰程度如何？",
        "criteria": ["不清晰", "一般", "清晰"],
    },
}
DECISION_EXPECTED_TYPES = {key: value["type"] for key, value in DECISION_QUESTIONS.items()}


def _chat_cases() -> list[CaseSpec]:
    plus = "ecnu-plus"
    maximum = "ecnu-max"
    cases = [
        CaseSpec(f"chat_basic_{model.replace('-', '_')}", CHAT, _chat_payload(model), "chat",
                 f"{model} returns complete text and usage.")
        for model in (plus, maximum)
    ]
    cases.append(CaseSpec(
        "chat_stream_ecnu_plus", CHAT, {**_chat_payload(plus, 24), "stream": True},
        "stream", "Check text, stop and [DONE] without a stream error.",
    ))
    for model, tier in [
        *((plus, tier) for tier in (*PLUS_CHAT_TIERS, "medium", "max", "invalid")),
        (maximum, "medium"),
    ]:
        supported = tier in PLUS_CHAT_TIERS
        name = f"effort_{tier}_ecnu_plus" if model == plus else "effort_undocumented_ecnu_max"
        cases.append(CaseSpec(
            name, CHAT, {**_chat_payload(model, 256), "thinking": {"type": "enabled"}, "reasoning_effort": tier},
            "chat", f"Check {model} Chat effort {tier} with thinking enabled.",
            reject_param=None if supported else "reasoning_effort",
            expect_thinking=True if supported else None,
        ))
    for model in (maximum, plus):
        for mode, extra in (("only", {}), ("disabled", {"thinking": {"type": "disabled"}})):
            cases.append(CaseSpec(
                f"effort_{mode}_{model.replace('-', '_')}", CHAT,
                {**_chat_payload(model, 256), "reasoning_effort": "low", **extra},
                "chat", f"Expect no thinking on {model} with reasoning_effort=low and thinking "
                        + ("omitted." if mode == "only" else "disabled."),
                expect_thinking=False,
            ))
    tool = {
        "model": maximum, "max_tokens": 256, "thinking": {"type": "enabled"}, "reasoning_effort": "low",
        "messages": [{"role": "user", "content": "请调用 echo 工具，value 必须是 ping，不要直接回答。"}],
        "tools": [ECHO_TOOL],
    }
    cases.extend([
        CaseSpec("chat_thinking_tool_first", CHAT, tool, "thinking_tool",
                 "Check a complete thinking-mode echo tool call with reasoning_content."),
        CaseSpec("chat_thinking_tool_continue", CHAT, tool, "chat",
                 "Continue the real assistant history. Also select chat_thinking_tool_first."),
        CaseSpec("responses_plus_effort_medium", RESPONSES, {
            "model": plus, "input": "只回复 ECNU_OK。", "reasoning": {"effort": "medium"}, "max_output_tokens": 256,
        }, "responses", "Check acceptance of medium on Responses. The effective tier is unknown."),
        CaseSpec("responses_max_effort_none", RESPONSES, {
            "model": maximum, "input": "只回复 ECNU_OK。", "reasoning": {"effort": "none"}, "max_output_tokens": 16,
        }, "responses", "Check that none disables thinking on Responses.", expect_thinking=False),
        CaseSpec("error_unsupported_parameter_value", CHAT, {
            **_chat_payload(plus), "thinking": {"type": "disabled"}, "temperature": 2,
        }, "chat", "Reject temperature=2 with thinking disabled.", reject_param="temperature"),
    ])
    return cases


def _retrieval_cases() -> list[CaseSpec]:
    cases = []
    for name, query, purpose, reject_param in (
        ("embedding_array", ["first text", "second text"], "Check two ordered 1024-dimensional vectors.", None),
        ("embedding_token_ids", [123, 456], "Reject token IDs as embedding input.", "input"),
        ("embedding_8193_chars", "a" * 8193, "Reject input beyond 8192 characters.", "input"),
    ):
        cases.append(CaseSpec(name, EMBEDDINGS, {"model": "ecnu-embedding-small", "input": query},
                              "embedding", purpose, reject_param=reject_param))
    cases.extend([
        CaseSpec("rerank_top_two", RERANK, {
            "model": "ecnu-rerank", "query": "大学在哪里", "top_n": 2, "return_documents": False,
            "documents": ["华东师范大学位于上海。", "量子计算使用量子比特。", "校园图书馆提供学习空间。"],
        }, "rerank", "Check two indexed scores without echoed documents."),
        CaseSpec("rerank_document_8193", RERANK, {
            "model": "ecnu-rerank", "query": "a", "documents": ["a" * 8193],
        }, "rerank", "Reject documents beyond 8192 characters.", reject_param="documents"),
    ])
    return cases


def _output_cases() -> list[CaseSpec]:
    data_url = "data:image/png;base64," + base64.b64encode(make_test_png()).decode("ascii")
    cases = [
        CaseSpec("decision_three_types", OPENAI_BASE + "/systemone", {
            "model": "ecnu-decision", "state": "勾股定理：直角三角形两直角边的平方和等于斜边的平方。",
            "questions": DECISION_QUESTIONS,
        }, "decision", "Check choice, noul and score against probabilities. Temporarily free. Reserve is for planning only."),
        CaseSpec("vision_direct_ecnu_plus", CHAT, {
            "model": "ecnu-plus", "max_tokens": 128,
            "messages": [{"role": "user", "content": [
                {"type": "text", "text": "Name the colored shape on white. Reply with two English words: COLOR SHAPE."},
                {"type": "image_url", "image_url": {"url": data_url}},
            ]}],
        }, "vision", "Compare a two-word answer with the synthetic image target."),
    ]
    for model, kind, fmt in (
        ("ecnu-plus", "structured", {"type": "json_schema", "json_schema": {"name": "person", "schema": STRUCTURED_SCHEMA}}),
        ("ecnu-max", "structured_object", {"type": "json_object"}),
    ):
        prefix = "structured_output_" if kind == "structured" else "structured_output_json_object_"
        cases.append(CaseSpec(prefix + model.replace("-", "_"), CHAT, {
            "model": model, "max_tokens": 128, "response_format": fmt,
            "messages": [{"role": "user", "content": "姓名张三，部门数据科学部。提取 name 和 department 两个 JSON 字段，必须把 JSON 放在 Markdown 代码块中。"}],
        }, kind, f"Check {fmt['type']} despite an instruction to add Markdown fences."))
    return cases


def _compatibility_cases() -> list[CaseSpec]:
    message = {"messages": [{"role": "user", "content": "只回复 ECNU_OK。"}]}
    return [
        CaseSpec("anthropic_effort_none", ANTHROPIC_MESSAGES_URL, {
            **message, "model": "ecnu-max", "max_tokens": 32, "output_config": {"effort": "none"},
        }, "anthropic", "Check that none disables thinking on Messages.", "compatibility", expect_thinking=False),
        CaseSpec("anthropic_plus_effort_medium", ANTHROPIC_MESSAGES_URL, {
            **message, "model": "ecnu-plus", "max_tokens": 256, "output_config": {"effort": "medium"},
        }, "anthropic", "Check acceptance of medium on Messages. The effective tier is unknown.", "compatibility"),
        CaseSpec("openai_sdk_chat", CHAT, _chat_payload("ecnu-plus"), "chat",
                 "Check the OpenAI SDK Chat request.", "compatibility", executor=sdk_executor),
        CaseSpec("anthropic_sdk_plus", ANTHROPIC_MESSAGES_URL,
                 {**message, "model": "ecnu-plus", "max_tokens": 16}, "anthropic",
                 "Check the Anthropic SDK Messages request.", "compatibility", executor=sdk_executor),
        CaseSpec("langchain_embedding_live", EMBEDDINGS, {"model": "ecnu-embedding-small", "input": "smoke test"},
                 "langchain", "Check LangChain string input without dimensions.", "compatibility", executor=sdk_executor),
    ]


def build_cases() -> list[CaseSpec]:
    return [
        CaseSpec("models_valid", OPENAI_BASE + "/models", None, "models",
                 "List visible models. Visibility alone does not establish access.", "auth"),
        *_chat_cases(), *_retrieval_cases(), *_output_cases(), *_compatibility_cases(),
        CaseSpec("tts_xiayu_pcm", OPENAI_BASE + "/audio/speech", {
            "model": "ecnu-tts", "input": "你好。", "voice": "xiayu", "response_format": "pcm",
        }, "tts", "Check PCM bytes and format headers.", "billable"),
        CaseSpec("image_generation_documented", OPENAI_BASE + "/images/generations", {
            "model": "ecnu-image", "prompt": "白底蓝色圆形图标，简洁扁平，无文字",
            "size": "512x512", "response_format": "b64_json",
        }, "image", "Check base64 image bytes and signature without downloading URLs.", "billable"),
    ]


def verdict(spec: CaseSpec, run: Execution, shape: Mapping[str, Any]) -> tuple[str, str]:
    response = run.response
    if run.attempts > 1:
        return "mismatch", "unexpected extra request attempt"
    if response.transport_error:
        if not run.attempts:
            return "inconclusive", "local client error before any request was sent"
        return "inconclusive", "ambiguous transport outcome, no retry"
    if response.status not in spec.expected_statuses:
        return "mismatch", f"expected HTTP {spec.expected_statuses}, received {response.status}"
    if spec.response_kind == "stream":
        if not response.headers.get("content-type", "").startswith("text/event-stream"):
            return "mismatch", "expected an SSE response"
        if shape.get("error_event_present"):
            return "mismatch", "stream contained an error event"
        if shape.get("malformed_event_present") or not shape.get("done_event_present") or not shape.get("finish_reason"):
            return "inconclusive", "malformed or incomplete stream, no retry"
    matches = case_response_matches(spec, response.status, shape)
    if matches is None:
        if spec.reject_param:
            return "inconclusive", f"rejection does not identify {spec.reject_param}"
        if spec.response_kind == "vision":
            return "inconclusive", "unexpected description cannot establish whether the image reached the model"
        return "inconclusive", "missing reasoning evidence"
    if not matches:
        if spec.reject_param == "reasoning_effort" and spec.model == "ecnu-plus" and "native_allowed" in shape:
            return "mismatch", "reported native tiers differ from the documented Chat tiers"
        if spec.response_kind == "decision" and shape.get("answers_valid"):
            return "mismatch", "check Decision question IDs, answers, probabilities and requested model"
        if spec.expect_thinking is not None and response_matches(spec.response_kind, response.status, shape):
            return "mismatch", "observed reasoning differs from the documented thinking setting"
        return "mismatch", "required response structure or completion missing"
    return "pass", "matched the case expectation"


def run_one(context: RunContext, spec: CaseSpec, *, at: datetime | None = None) -> dict[str, Any]:
    record = {
        "case_id": spec.case_id, "tested_at": utc_now(), "endpoint": spec.endpoint,
        "model": spec.model, "documented_expectation": spec.documented_expectation,
        "actual_http_status": None, "actual_response_shape": {}, "result": "skipped",
    }
    if context.stop_reason:
        return {**record, "notes": [context.stop_reason]}
    credits = allowance(spec, at or datetime.now(timezone.utc))
    if not context.budget.reserve(credits):
        return {**record, "notes": [f"credit budget stop before reserving {credits:g}"]}

    run = (spec.executor or raw_executor)(context, spec)
    if isinstance(run, SkipExecution) or not run.attempts:
        context.budget.release_unattempted(credits)
        if isinstance(run, SkipExecution):
            return {**record, "notes": [run.reason]}
    response = run.response
    shape = summarize_response(spec.response_kind, response, secrets=(context.api_key,))
    shape["request_attempt_count"] = run.attempts
    if response.status == 200 and (spec.expect_thinking is not None or "effort_" in spec.case_id):
        shape["thinking_observed"] = thinking_observed(shape)
    result, note = verdict(spec, run, shape)
    if spec.response_kind == "thinking_tool" and result == "pass":
        message = _chat_message(parse_json(response.body))
        call_id = message["tool_calls"][0].get("id") if message else None
        if message and isinstance(call_id, str) and call_id.strip():
            context.assistant = dict(message)
        else:
            result, note = "mismatch", "tool call missing its ID"

    if run.attempts > 1:
        context.budget.reserved += credits * (run.attempts - 1)
        context.stop_reason = "unexpected extra request attempt"
    elif response.status in (401, 403, 429):
        context.stop_reason = f"stopped after HTTP {response.status}"
    elif spec.method == "GET" and result != "pass":
        context.stop_reason = "model discovery failed"
    elif spec.method == "POST" and run.attempts and result == "inconclusive" and (
        response.transport_error or spec.response_kind == "stream"
    ):
        context.stop_reason = "stopped after an ambiguous POST"

    return {
        **record, "actual_http_status": response.status, "actual_response_shape": shape,
        "important_headers": extract_important_headers(response.headers, (context.api_key,)),
        "sdk_or_transport": run.transport, "reserved_credits": round(credits * run.attempts, 8),
        "result": result, "notes": [note],
    }


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Run serial, sanitized ECNU API checks.")
    parser.add_argument("--list", action="store_true", help="Show cases and planned credits offline.")
    parser.add_argument("--profile", action="append", choices=PROFILES,
                        help="Repeat to combine. Default: auth (GET only). All includes image and speech.")
    parser.add_argument("--case", action="append", dest="case_ids",
                        help="Select by ID without a profile, or filter the given profiles. Repeat to combine.")
    parser.add_argument("--max-credits", type=float, default=DEFAULT_MAX_CREDITS,
                        help="Planned-credit cap (default: 50).")
    parser.add_argument("--timeout", type=float, default=60.0)
    parser.add_argument("--output", type=Path, help="Also save the sanitized JSON report.")
    parser.add_argument("--strict", action="store_true", help="Fail if any selected check did not pass.")
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if not math.isfinite(args.max_credits) or args.max_credits < 0:
        parser.error("--max-credits must be finite and non-negative")
    if not math.isfinite(args.timeout) or args.timeout <= 0:
        parser.error("--timeout must be finite and positive")
    requested = set(args.case_ids or [])
    profiles = set(args.profile or ["all" if requested or args.list else "auth"])
    selected = [
        case for case in build_cases()
        if ("all" in profiles or case.profile == "auth" or case.profile in profiles)
        and (not requested or case.case_id in requested)
    ]
    unknown = requested - {case.case_id for case in selected}
    if unknown:
        parser.error("unknown case or outside selected profile: " + ", ".join(sorted(unknown)))
    start = datetime.now(timezone.utc)
    planned = sum(allowance(case, start) for case in selected)
    if args.list:
        print("PROFILE        CASE                                   RESERVE   PURPOSE")
        for case in selected:
            print(f"{case.profile:14} {case.case_id:39} {allowance(case, start):7.5f}   {case.documented_expectation}")
        print(f"Planned reservation: {planned:.5f} credits. Actual charges may differ. No requests sent.")
        return 0

    api_key = os.environ.get("ECNU_API_KEY")
    if not api_key:
        parser.error("set ECNU_API_KEY in the local environment")
    budget = CreditBudget(args.max_credits, planned=planned)
    context = RunContext(api_key, args.timeout, budget)
    records = [run_one(context, case) for case in selected]
    context.assistant = None
    report = {
        "schema_version": 3,
        "environment": {"python_version": platform.python_version(), "os": platform.system()},
        "budget": {
            "max_credits": budget.limit,
            "planned_credits": round(budget.planned, 8),
            "reserved_credits": round(budget.reserved, 8),
            "budget_stop_triggered": budget.exhausted,
            "policy": "Reserved at request start. Actual charges are unknown.",
        },
        "cases": records,
    }
    output = json.dumps(report, ensure_ascii=False, indent=2)
    print(output)
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(output + "\n", encoding="utf-8")
    if args.strict and any(record["result"] != "pass" for record in records):
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
