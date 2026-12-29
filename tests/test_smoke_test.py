from __future__ import annotations

import base64
import io
import json
import sys
import unittest
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch
from urllib.error import URLError

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import smoke_test  # noqa: E402


class FakeResponse:
    def __init__(self, body: bytes = b"", lines: list[bytes] | None = None, headers=None):
        self.status = 200
        self.headers = headers or {"content-type": "application/json"}
        self._body = io.BytesIO(body)
        self._lines = list(lines or [])
        self.readline_calls = 0

    def read(self, size: int = -1) -> bytes:
        return self._body.read(size)

    def readline(self, size: int = -1) -> bytes:
        self.readline_calls += 1
        return self._lines.pop(0) if self._lines else b""

    def __enter__(self):  # type: ignore[no-untyped-def]
        return self

    def __exit__(self, *args):  # type: ignore[no-untyped-def]
        return None


class RedactionTest(unittest.TestCase):
    def test_redacts_exact_key_shaped_bearer_base64_and_url(self) -> None:
        secret = "test-secret-value"
        key_shaped = "sk-" + ("a" * 32)
        encoded = "A" * 200
        text = (
            "Authori" + "zation: " + "Bear" + f"er {secret}; key={key_shaped}; "
            f"data:image/png;base64,{encoded}; "
            "url=https://download.example.test/once?ticket=secret"
        )
        redacted = smoke_test.redact_text(text, (secret,))
        for forbidden in (secret, key_shaped, encoded, "ticket=secret"):
            self.assertNotIn(forbidden, redacted)
        self.assertIn("[REDACTED_API_KEY]", redacted)
        self.assertIn("[REDACTED_BASE64_DATA]", redacted)
        self.assertIn("[REDACTED_URL]", redacted)

    def test_reasoning_is_presence_and_length_only(self) -> None:
        reasoning = "private hidden reasoning"
        for field in ("reasoning_content", "reasoning"):
            with self.subTest(field=field):
                sanitized = smoke_test.sanitize_value(
                    {field: reasoning, "content": "bounded error"}
                )
                self.assertNotIn(field, sanitized)
                self.assertTrue(sanitized[field + "_present"])
                self.assertEqual(sanitized[field + "_length"], len(reasoning))
                self.assertNotIn(reasoning, json.dumps(sanitized))

    def test_allowlisted_headers_exclude_auth_and_cookies(self) -> None:
        headers = smoke_test.extract_important_headers(
            {
                "Content-Type": "application/json",
                "X-Request-ID": "request-1",
                "Content-Disposition": 'attachment; filename="private prompt.mp3"',
                "Authorization": "Bearer " + "test-secret",
                "Set-Cookie": "session=secret",
                "Server": "private-proxy",
            }
        )
        self.assertEqual(
            headers,
            {"content-type": "application/json", "x-request-id": "request-1"},
        )

    def test_error_echoes_are_reduced_to_presence_and_length(self) -> None:
        private = "private prompt text"
        body = json.dumps(
            {
                "detail": {
                    "messages": [{"content": private}],
                    "input": private,
                    "query": private,
                    "documents": [private],
                    "image_url": "data:image/png;base64," + "A" * 200,
                    "data": private,
                    "body": private,
                    "payload": private,
                    "arguments": private,
                }
            }
        ).encode()
        sample = smoke_test.bounded_error_sample(body)
        self.assertNotIn(private, sample)
        for field in (
            "messages",
            "input",
            "query",
            "documents",
            "image_url",
            "data",
            "body",
            "payload",
            "arguments",
        ):
            self.assertIn(field + "_length", sample)
    def test_error_sample_is_bounded_and_redacted_for_text_and_json(self) -> None:
        secret = "test-secret-value"
        text_sample = smoke_test.bounded_error_sample(
            (secret + " " + "x" * 5000).encode(), (secret,)
        )
        self.assertNotIn(secret, text_sample)
        self.assertLessEqual(len(text_sample), smoke_test.MAX_ERROR_TEXT)

        reasoning = "do not persist this reasoning"
        json_sample = smoke_test.bounded_error_sample(
            json.dumps(
                {
                    "detail": {
                        "reasoning_content": reasoning,
                        "Authorization": "Bearer " + "test-hidden",
                    }
                }
            ).encode()
        )
        self.assertNotIn(reasoning, json_sample)
        self.assertNotIn("Bearer " + "test-hidden", json_sample)
        self.assertIn("reasoning_content_length", json_sample)

    def test_success_chat_summary_omits_content_and_reasoning_text(self) -> None:
        content = "ECNU_OK secret output"
        reasoning = "hidden chain"
        response = smoke_test.HttpResult(
            200,
            {"content-type": "application/json"},
            json.dumps(
                {
                    "choices": [
                        {
                            "message": {
                                "content": content,
                                "reasoning_content": reasoning,
                            }
                        }
                    ],
                    "usage": {"prompt_tokens": 1},
                }
            ).encode(),
        )
        summary = smoke_test.summarize_response("chat", response)
        rendered = json.dumps(summary)
        self.assertNotIn(content, rendered)
        self.assertNotIn(reasoning, rendered)
        self.assertEqual(summary["content_length"], len(content))
        self.assertEqual(summary["reasoning_content_length"], len(reasoning))

    def test_backend_model_path_is_not_retained(self) -> None:
        summary = smoke_test._summarize_embedding(
            {
                "model": "/" + "root/cache/backend-model",
                "data": [{"index": 0, "embedding": [0.0] * 1024}],
            }
        )
        self.assertEqual(summary["model"], "[REDACTED_BACKEND_PATH]")


class TransportAndBudgetTest(unittest.TestCase):
    def test_sdk_transport_bounds_response_before_client_parse(self) -> None:
        import httpx2

        inner = httpx2.MockTransport(
            lambda request: httpx2.Response(200, stream=httpx2.ByteStream(b"x" * 11))
        )
        transport = smoke_test.RecordingHttpxTransport(inner)
        client = httpx2.Client(transport=transport)
        try:
            with patch.object(smoke_test, "MAX_RESPONSE_BYTES", 10):
                response = client.get("https://example.test/test")
        finally:
            client.close()
        self.assertEqual(response.content, b"x" * 10)
        self.assertTrue(transport.response_limit_exceeded)

    def test_post_transport_failure_is_not_retried(self) -> None:
        with patch.object(
            smoke_test, "_open_api_request", side_effect=URLError("offline")
        ) as mocked:
            result = smoke_test.request(
                "POST",
                smoke_test.OPENAI_BASE + "/chat/completions",
                payload={"model": "ecnu-plus"},
            )
        self.assertEqual(mocked.call_count, 1)
        self.assertIsNone(result.status)
        self.assertIn("URLError", result.transport_error or "")

    def test_stream_stops_at_done_without_reading_to_eof(self) -> None:
        response = FakeResponse(
            lines=[
                b'data: {"choices":[{"delta":{"content":"ok"}}]}\n',
                b"data: [DONE]\n",
                b"data: must-not-be-read\n",
            ],
            headers={"content-type": "text/event-stream"},
        )
        with patch.object(smoke_test, "_open_api_request", return_value=response):
            result = smoke_test.stream_request(
                smoke_test.OPENAI_BASE + "/chat/completions",
                headers={},
                payload={"stream": True},
                timeout=1.0,
            )
        self.assertEqual(response.readline_calls, 2)
        self.assertTrue(result.body.endswith(b"[DONE]\n"))
        self.assertNotIn(b"must-not-be-read", result.body)

    def test_stream_event_and_wall_caps_are_inconclusive(self) -> None:
        response = FakeResponse(
            lines=[b"data: {}\n", b"data: {}\n"],
            headers={"content-type": "text/event-stream"},
        )
        with patch.object(smoke_test, "MAX_STREAM_EVENTS", 1), patch.object(
            smoke_test, "_open_api_request", return_value=response
        ):
            result = smoke_test.stream_request(
                smoke_test.OPENAI_BASE + "/chat/completions",
                headers={},
                payload={"stream": True},
                timeout=1.0,
            )
        self.assertIn("event limit", result.transport_error or "")

        wall_response = FakeResponse(lines=[b"data: {}\n"])
        with patch.object(smoke_test.time, "monotonic", side_effect=[0.0, 2.0]), patch.object(
            smoke_test, "_open_api_request", return_value=wall_response
        ):
            result = smoke_test.stream_request(
                smoke_test.OPENAI_BASE + "/chat/completions",
                headers={},
                payload={"stream": True},
                timeout=1.0,
            )
        self.assertIn("wall-time", result.transport_error or "")

    def test_non_finite_credit_limits_are_rejected(self) -> None:
        for value in (float("nan"), float("inf"), float("-inf")):
            with self.assertRaises(ValueError):
                smoke_test.CreditBudget(value)
        for value in ("nan", "inf", "-inf"):
            with patch.object(sys, "stderr", new=io.StringIO()), self.assertRaises(SystemExit):
                smoke_test.main(["--max-credits=" + value])
            with patch.object(sys, "stderr", new=io.StringIO()), self.assertRaises(SystemExit):
                smoke_test.main(["--timeout=" + value])

    def test_api_redirect_handler_never_forwards_request(self) -> None:
        handler = smoke_test._NoRedirect()
        self.assertIsNone(
            handler.redirect_request(None, None, 307, "redirect", {}, "https://other.test")
        )

    def test_budget_reserves_before_calls_and_stops_at_limit(self) -> None:
        budget = smoke_test.CreditBudget(limit=5.0, planned=10.0)
        self.assertTrue(budget.reserve(3.0))
        self.assertFalse(budget.reserve(3.0))
        self.assertEqual(budget.reserved, 3.0)
        self.assertTrue(budget.exhausted)
        self.assertTrue(budget.reserve(0.0))

        exact = smoke_test.CreditBudget(limit=5.0)
        self.assertTrue(exact.reserve(5.0))
        self.assertFalse(exact.exhausted)
        self.assertFalse(exact.reserve(0.1))
        self.assertTrue(exact.exhausted)


class PreflightMatcherTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.cases = {case.case_id: case for case in smoke_test.build_cases()}

    def case(self, name):
        return self.cases[name]

    def context(self, limit=50):
        return smoke_test.RunContext("test-key", 1.0, smoke_test.CreditBudget(limit))

    def run_response(self, case_id, response):
        context = self.context()
        spec = replace(self.case(case_id), executor=lambda *_: smoke_test.Execution(response, "synthetic"))
        return smoke_test.run_one(context, spec), context.stop_reason

    def test_plain_replies_require_complete_nonblank_text(self) -> None:
        for case_id, complete, truncated in (
            ("chat_basic_ecnu_plus", "stop", "length"),
            ("anthropic_sdk_plus", "end_turn", "max_tokens"),
            ("responses_plus_effort_medium", "completed", "incomplete"),
        ):
            for reason, text, expected in (
                (complete, "ok", "pass"), (truncated, "partial", "mismatch"),
                (complete, "   ", "mismatch"), (None, "partial", "mismatch"),
            ):
                with self.subTest(case=case_id, reason=reason, text=text):
                    if case_id.startswith("chat"):
                        body = {"choices": [{"finish_reason": reason, "message": {"content": text}}]}
                    elif case_id.startswith("anthropic"):
                        body = {"stop_reason": reason, "content": [{"type": "text", "text": text}]}
                    else:
                        part = {"type": "output_text", "text": text}
                        body = {"status": reason, "output": [{"type": "message", "content": [part]}]}
                    body["usage"] = {"output_tokens": 1}
                    record, _ = self.run_response(case_id, smoke_test.HttpResult(200, {}, json.dumps(body).encode()))
                    self.assertEqual(record["result"], expected)

    def test_vision_does_not_infer_understanding_from_keywords(self) -> None:
        for text, reason, expected in (
            ("RED SQUARE", "stop", "pass"),
            ("There is no red square.", "stop", "inconclusive"),
            ("BLUE CIRCLE", "stop", "inconclusive"),
            ("RED SQUARE", "length", "mismatch"),
            ("   ", "stop", "mismatch"),
        ):
            with self.subTest(text=text, reason=reason):
                body = {"choices": [{"finish_reason": reason, "message": {"content": text}}]}
                record, _ = self.run_response("vision_direct_ecnu_plus", smoke_test.HttpResult(200, {}, json.dumps(body).encode()))
                self.assertEqual(record["result"], expected)
                self.assertNotIn(text, json.dumps(record["actual_response_shape"]))


    def test_incomplete_response_message_cannot_pass_with_completed_envelope(self):
        body = {
            "status": "completed", "usage": {"output_tokens": 1},
            "output": [{"type": "message", "status": "incomplete",
                        "content": [{"type": "output_text", "text": "partial"}]}],
        }
        record, _ = self.run_response("responses_plus_effort_medium", smoke_test.HttpResult(200, {}, json.dumps(body).encode()))
        self.assertEqual(record["result"], "mismatch")

    def test_auth_errors_and_rate_limits_stop_later_requests(self):
        for status in (401, 403, 429):
            with self.subTest(status=status):
                context = self.context()
                response = smoke_test.HttpResult(status, {}, b"{}")
                with patch.object(smoke_test, "request", return_value=response) as send:
                    first = smoke_test.run_one(context, self.case("chat_basic_ecnu_plus"))
                    second = smoke_test.run_one(context, self.case("chat_basic_ecnu_max"))
                self.assertEqual(first["result"], "mismatch")
                self.assertEqual(second["result"], "skipped")
                self.assertIn(str(status), second["notes"][0])
                send.assert_called_once()

    def test_budget_only_releases_proven_unsent_requests(self):
        spec = self.case("chat_basic_ecnu_plus")
        now = datetime(2026, 12, 28, 13, tzinfo=timezone.utc)
        cost = smoke_test.allowance(spec, now)
        error = smoke_test.HttpResult(None, {}, b"", "connection lost")
        for execution, result, reserved, stops in (
            (smoke_test.SkipExecution("missing SDK"), "skipped", 0, False),
            (smoke_test.Execution(error, "sdk", 0), "inconclusive", 0, False),
            (smoke_test.Execution(error, "sdk", 1), "inconclusive", cost, True),
            (smoke_test.Execution(error, "sdk", 2), "mismatch", 2 * cost, True),
        ):
            with self.subTest(execution=execution):
                context = self.context(cost)
                record = smoke_test.run_one(context, replace(spec, executor=lambda *_, run=execution: run), at=now)
                self.assertEqual(record["result"], result)
                self.assertAlmostEqual(context.budget.reserved, reserved)
                self.assertEqual(bool(context.stop_reason), stops)
                with patch.object(smoke_test, "request", return_value=error) as send:
                    later = smoke_test.run_one(context, spec, at=now)
                    self.assertEqual(later["result"] == "skipped", stops)
                    self.assertEqual(send.call_count, int(not stops))

    def test_peak_budget_is_checked_before_sending(self):
        plus = self.case("chat_basic_ecnu_plus")
        off_peak = datetime(2026, 12, 28, 14, tzinfo=timezone.utc)
        base = smoke_test.allowance(plus, off_peak)
        self.assertGreater(base, 0)
        for day, hour, minute, factor in (
            (27, 5, 0, 1), (27, 23, 59, 1), (28, 0, 0, 2), (28, 13, 59, 2),
            (28, 14, 0, 1), (26, 6, 0, 1),
        ):
            now = datetime(2026, 12, day, hour, minute, tzinfo=timezone.utc)
            for spec in self.cases.values():
                with self.subTest(case=spec.case_id, instant=now):
                    expected = factor if spec.model in {"ecnu-plus", "ecnu-max"} else 1
                    amount = smoke_test.allowance(spec, off_peak)
                    self.assertAlmostEqual(smoke_test.allowance(spec, now), expected * amount)
                    if spec.method == "POST":
                        self.assertGreater(amount, 0)
        with patch.object(smoke_test, "request") as send:
            peak = datetime(2026, 12, 28, 9, tzinfo=timezone.utc)
            self.assertEqual(smoke_test.run_one(self.context(base), plus, at=peak)["result"], "skipped")
            send.assert_not_called()

    def test_budget_covers_output_and_fixed_calls(self):
        now = datetime(2026, 12, 28, 14, tzinfo=timezone.utc)
        for spec in self.cases.values():
            cost = smoke_test.allowance(spec, now)
            if spec.model in ("ecnu-plus", "ecnu-max"):
                output = spec.payload.get("max_tokens") or spec.payload["max_output_tokens"]
                self.assertGreater(cost, output * (320 if spec.model == "ecnu-plus" else 1200) / 1_000_000)
            elif spec.model:
                fixed = {"ecnu-embedding-small": 0.05, "ecnu-rerank": 0.05, "ecnu-image": 30, "ecnu-tts": 5}
                if spec.model in fixed:
                    self.assertEqual(cost, fixed[spec.model])
            else:
                self.assertEqual(cost, 0)

    def test_stream_requires_text_clean_finish_and_done(self) -> None:
        delta = b'data: {"choices":[{"delta":{"content":"private text"}}]}\n\n'
        finish = b'data: {"choices":[{"delta":{},"finish_reason":"stop"}]}\n\n'
        done = b'data: [DONE]\n\n'
        for body, expected in (
            (delta + finish + done, "pass"),
            (finish + done, "mismatch"),
            (delta.replace(b"private text", b" ") + finish + done, "mismatch"),
            (delta + finish.replace(b"stop", b"length") + done, "mismatch"),
            (delta + b'data: {"error":{"message":"private error"}}\n\n' + finish + done, "mismatch"),
            (delta + b'event: error\ndata: {}\n\n' + done, "mismatch"),
            (delta + b'data: {"type":"error"}\n\n' + done, "mismatch"),
            (delta + b'data: broken\n\n' + finish + done, "inconclusive"),
            (delta + done, "inconclusive"),
            (delta + finish, "inconclusive"),
            (delta, "inconclusive"),
        ):
            with self.subTest(body=body):
                response = smoke_test.HttpResult(200, {"content-type": "text/event-stream"}, body)
                record, stop = self.run_response("chat_stream_ecnu_plus", response)
                self.assertEqual(record["result"], expected)
                self.assertEqual(bool(stop), expected == "inconclusive")
                self.assertNotIn("private", json.dumps(record))
                self.assertEqual(smoke_test.response_matches("stream", 200, record["actual_response_shape"]),
                                 expected == "pass")

    def test_models_valid_rejects_empty_ids(self) -> None:
        spec = self.case("models_valid")
        self.assertFalse(
            smoke_test.case_response_matches(
                spec, 200, {"valid_json": True, "model_ids": []}
            )
        )

    def test_tts_requires_audio_disposition_and_pcm_headers(self) -> None:
        pcm = self.case("tts_xiayu_pcm")
        missing = smoke_test.summarize_response(
            "tts",
            smoke_test.HttpResult(200, {"content-type": "audio/pcm"}, b"pcm"),
        )
        complete = smoke_test.summarize_response(
            "tts",
            smoke_test.HttpResult(
                200,
                {
                    "content-type": "audio/pcm",
                    "content-disposition": "attachment",
                    "content-rate": "24000",
                    "content-channels": "1",
                    "content-bits": "16",
                },
                b"pcm",
            ),
        )
        self.assertFalse(smoke_test.case_response_matches(pcm, 200, missing))
        self.assertTrue(smoke_test.case_response_matches(pcm, 200, complete))

    def test_image_checks_inline_bytes_only(self):
        spec = self.case("image_generation_documented")
        self.assertEqual(spec.payload["response_format"], "b64_json")
        encoded = base64.b64encode(smoke_test.make_test_png()).decode()
        for item, expected in (
            ({"b64_json": encoded}, "pass"), ({"b64_json": "broken!"}, "mismatch"),
            ({"b64_json": "YWJj"}, "mismatch"), ({"url": "https://example.test/private"}, "mismatch"),
        ):
            with self.subTest(expected=expected):
                body = json.dumps({"data": [item]}).encode()
                response = smoke_test.HttpResult(200, {}, body)
                with patch.object(smoke_test, "_open_api_request") as send:
                    record, _ = self.run_response(spec.case_id, response)
                    send.assert_not_called()
                self.assertEqual(record["result"], expected)
                self.assertNotIn("private", json.dumps(record))
                self.assertNotIn(encoded, json.dumps(record))

    def test_expected_rejection_must_be_json(self):
        record, _ = self.run_response("error_unsupported_parameter_value", smoke_test.HttpResult(400, {}, b"oops"))
        self.assertEqual(record["result"], "mismatch")

    def test_expected_rejection_needs_evidence_for_the_target_field(self):
        for case, error, expected in (
            ("error_unsupported_parameter_value", {"error": {"param": "model"}}, "inconclusive"),
            ("effort_invalid_ecnu_plus", {}, "inconclusive"),
            ("effort_invalid_ecnu_plus", {"detail": {"native_allowed": ["low", "high", "xhigh"]}}, "inconclusive"),
            ("effort_invalid_ecnu_plus", {"detail": {"param": "reasoning_effort"}}, "pass"),
            ("embedding_token_ids", {"error": {"param": "body.input.constrained-str, body.input.list[int]"}}, "pass"),
            ("embedding_8193_chars", [], "inconclusive"),
            ("embedding_8193_chars", {"error": {"param": "input_size"}}, "inconclusive"),
            ("rerank_document_8193", {"detail": "invalid documents"}, "inconclusive"),
            ("rerank_document_8193", {"detail": [{"loc": ["body", "documents", 0]}]}, "pass"),
        ):
            with self.subTest(case=case, error=error):
                response = smoke_test.HttpResult(422, {}, json.dumps(error).encode())
                record, _ = self.run_response(case, response)
                self.assertEqual(record["result"], expected)
                if expected == "inconclusive":
                    self.assertIn(self.case(case).reject_param, record["notes"][0])

    def test_embedding_checks_both_vectors_and_indexes(self):
        encoded = base64.b64encode(bytes(4096)).decode()
        for vector, index, expected in (
            (encoded, 1, "pass"), ([0.5] * 1024, 1, "pass"), (encoded, 0, "mismatch"),
            ("not base64!", 1, "mismatch"), (base64.b64encode(bytes(4097)).decode(), 1, "mismatch"),
        ):
            with self.subTest(index=index, expected=expected):
                body = {"data": [{"index": 0, "embedding": encoded}, {"index": index, "embedding": vector}]}
                record, _ = self.run_response("embedding_array", smoke_test.HttpResult(200, {}, json.dumps(body).encode()))
                self.assertEqual(record["result"], expected)

    def test_rerank_returns_two_distinct_indexes_scores_and_no_documents(self):
        first = {"index": 0, "relevance_score": 0.55}
        second = {"index": 2, "relevance_score": 0.01}
        for item, expected in (
            (second, "pass"), (first, "mismatch"), ({**second, "index": 3}, "mismatch"),
            ({**second, "document": "private"}, "mismatch"), ({"index": 1}, "mismatch"),
        ):
            data = json.dumps({"results": [first, item]}).encode()
            record, _ = self.run_response("rerank_top_two", smoke_test.HttpResult(200, {}, data))
            self.assertEqual(record["result"], expected)
            self.assertNotIn("private", json.dumps(record))

    def test_decision_requires_typed_answers_and_valid_probabilities(self) -> None:
        spec = self.case("decision_three_types")
        answers = {
            "topic": {"type": "choice", "choice": "math", "probabilities": {"math": 0.9, "physics": 0.1}, "confidence": 0.9},
            "complete": {"type": "noul", "noul": 0.8, "probabilities": {"yes": 0.8, "no": 0.2}, "confidence": 0.8},
            "quality": {"type": "score", "score": 1.7, "probabilities": {"0": 0.1, "1": 0.1, "2": 0.8}, "confidence": 0.8},
        }

        def shape(payload):  # type: ignore[no-untyped-def]
            response = smoke_test.HttpResult(200, {"content-type": "application/json"}, json.dumps(payload).encode())
            return smoke_test.summarize_response("decision", response)

        valid = {"answers": answers, "gateway": {"requested_model": "ecnu-decision"}, "usage": {"input_tokens": 9, "output_tokens": 0}}
        self.assertTrue(smoke_test.case_response_matches(spec, 200, shape(valid)))
        swapped = {**valid, "answers": {**answers, "complete": {**answers["complete"], "type": "choice"}}}
        unnormalized = {**valid, "answers": {**answers, "topic": {**answers["topic"], "probabilities": {"math": 0.9, "physics": 0.9}}}}
        wrong_confidence = {**valid, "answers": {**answers, "topic": {**answers["topic"], "confidence": 0.5}}}
        missing_gateway = {"answers": answers}
        bool_probabilities = {**valid, "answers": {**answers, "topic": {**answers["topic"], "probabilities": {"math": True, "physics": False}, "confidence": 1.0}}}
        bool_confidence = {**valid, "answers": {**answers, "topic": {**answers["topic"], "probabilities": {"math": 1.0, "physics": 0.0}, "confidence": True}}}
        for payload in (swapped, unnormalized, wrong_confidence, missing_gateway, {"answers": {}}, bool_probabilities, bool_confidence):
            with self.subTest(payload=payload):
                self.assertFalse(smoke_test.case_response_matches(spec, 200, shape(payload)))

        for key, wrong in (("topic", "physics"), ("complete", 0.2), ("quality", 0.8)):
            field = answers[key]["type"]
            missing = {k: v for k, v in answers[key].items() if k != field}
            for answer in (missing, {**missing, field: wrong}, {**missing, field: True}):
                with self.subTest(answer=answer):
                    result = shape({**valid, "answers": {**answers, key: answer}})
                    self.assertFalse(smoke_test.case_response_matches(spec, 200, result))

        # A tied winner and a confident "no" are valid. Score keys can arrive out of order.
        answers["topic"].update(probabilities={"math": 0.5, "physics": 0.5}, confidence=0.5, choice="physics")
        answers["complete"].update(probabilities={"yes": 0.2, "no": 0.8}, noul=0.2)
        answers["quality"]["probabilities"] = {"2": 0.8, "0": 0.1, "1": 0.1}
        self.assertTrue(smoke_test.case_response_matches(spec, 200, shape(valid)))
        for key, data in (
            ("topic", {"probabilities": {"math": 0.5, "biology": 0.5}, "choice": "biology"}),
            ("complete", {"probabilities": {"yes": 0, "no": 1}, "confidence": 1, "noul": -0.0001}),
            ("quality", {"probabilities": {"0": 0, "1": 0, "2": 1}, "confidence": 1, "score": 2.0001}),
        ):
            with self.subTest(key=key, data=data):
                result = shape({**valid, "answers": {**answers, key: {**answers[key], **data}}})
                self.assertFalse(smoke_test.case_response_matches(spec, 200, result))

    def test_effort_controls_distinguish_chat_and_compatibility_inputs(self) -> None:
        for tier in ("low", "high", "xhigh"):
            spec = self.case("effort_" + tier + "_ecnu_plus")
            payload = spec.payload
            self.assertEqual(payload["thinking"], {"type": "enabled"})
            self.assertEqual(payload["reasoning_effort"], tier)
            self.assertEqual(spec.expected_statuses, (200,))
            shape = {"finish_reason": "stop", "choice_count": 1, "content_present": True, "usage_keys": ["completion_tokens"]}
            self.assertIsNone(smoke_test.case_response_matches(spec, 200, shape))
            self.assertFalse(smoke_test.case_response_matches(spec, 200, {
                **shape, "usage_counters": {"reasoning_tokens": 0},
            }))
            self.assertTrue(smoke_test.case_response_matches(spec, 200, {
                **shape, "usage_counters": {"reasoning_tokens": 3},
            }))
        for tier in ("medium", "max"):
            spec = self.case("effort_" + tier + "_ecnu_plus")
            self.assertEqual(spec.payload["reasoning_effort"], tier)
            self.assertNotIn(200, spec.expected_statuses)
        for protocol, field in (("responses", "reasoning"), ("anthropic", "output_config")):
            spec = self.case(protocol + "_plus_effort_medium")
            self.assertEqual(spec.payload[field]["effort"], "medium")
            self.assertEqual(spec.expected_statuses, (200,))
        for model in ("ecnu_max", "ecnu_plus"):
            only = self.case("effort_only_" + model).payload
            disabled = self.case("effort_disabled_" + model).payload
            self.assertNotIn("thinking", only)
            self.assertEqual(disabled, {**only, "thinking": {"type": "disabled"}})

    def test_invalid_effort_checks_native_tiers_when_reported(self) -> None:
        allowed = ["low", "medium", "high", "xhigh", "max"]
        for middle, expected in (("medium", False), ("high", True)):
            native = ["low", middle, "xhigh"]
            payload = {"detail": {"param": "reasoning_effort", "allowed": allowed, "native_allowed": native}}
            response = smoke_test.HttpResult(422, {}, json.dumps(payload).encode())
            for tier in ("invalid", "medium", "max"):
                spec = self.case(f"effort_{tier}_ecnu_plus")
                shape = smoke_test.summarize_response(spec.response_kind, response)
                self.assertEqual(shape["allowed"], allowed)
                self.assertEqual(shape["native_allowed"], native)
                self.assertEqual(smoke_test.case_response_matches(spec, 422, shape), expected)

    def test_effort_lists_are_optional_and_redacted_independently(self) -> None:
        for field, other in (("allowed", "native_allowed"), ("native_allowed", "allowed")):
            payload = {"detail": {field: ["low", "test-key"], other: "invalid"}}
            response = smoke_test.HttpResult(422, {}, json.dumps(payload).encode())
            shape = smoke_test.summarize_response("chat", response, secrets=("test-key",))
            self.assertEqual(shape[field], ["low", "[REDACTED_API_KEY]"])
            self.assertNotIn(other, shape)
            self.assertNotIn("test-key", json.dumps(shape))

    def test_temperature_probe_flags_unexpected_acceptance_with_thinking_off(self) -> None:
        case_id = "error_unsupported_parameter_value"
        payload = self.case(case_id).payload
        self.assertEqual(payload["temperature"], 2)
        self.assertEqual(payload["thinking"], {"type": "disabled"})
        for status, expected in ((400, "pass"), (422, "pass"), (200, "mismatch")):
            body = b'{"error":{"param":"temperature"}}' if status != 200 else b"{}"
            record, _ = self.run_response(case_id, smoke_test.HttpResult(status, {}, body))
            self.assertEqual(record["result"], expected)
        for body in (b"{}", b'{"error":{"param":null,"message":"invalid temperature"}}'):
            record, _ = self.run_response(case_id, smoke_test.HttpResult(400, {}, body))
            self.assertEqual(record["result"], "inconclusive")

    def test_effort_only_cases_treat_reasoning_tokens_as_thinking(self) -> None:
        def shape(usage):  # type: ignore[no-untyped-def]
            body = {"choices": [{"message": {"content": "ok"}, "finish_reason": "stop"}], "usage": usage}
            response = smoke_test.HttpResult(200, {"content-type": "application/json"}, json.dumps(body).encode())
            return smoke_test.summarize_response("chat", response)

        for case_id, usage in (
            ("effort_only_ecnu_plus", {"completion_tokens": 9, "reasoning_tokens": 7}),
            ("effort_only_ecnu_max", {"completion_tokens": 9, "completion_tokens_details": {"reasoning_tokens": 7}}),
            ("effort_disabled_ecnu_plus", {"reasoning_tokens": 7}),
            ("effort_disabled_ecnu_max", {"completion_tokens_details": {"reasoning_tokens": 7}}),
        ):
            with self.subTest(case_id=case_id):
                spec = self.case(case_id)
                self.assertFalse(smoke_test.case_response_matches(spec, 200, shape(usage)))
                self.assertIsNone(smoke_test.case_response_matches(spec, 200, shape({"completion_tokens": 2})))
                self.assertTrue(smoke_test.case_response_matches(spec, 200, shape({"reasoning_tokens": 0})))

    def test_effort_report_separates_missing_evidence_and_explicit_zero(self) -> None:
        for tokens, result in ((None, "inconclusive"), (0, "pass"), (3, "mismatch")):
            usage = {"completion_tokens": 6, "prompt_tokens": 2}
            if tokens is not None:
                usage["reasoning_tokens"] = tokens
            body = {"choices": [{"message": {"content": "ok"}, "finish_reason": "stop"}], "usage": usage}
            response = smoke_test.HttpResult(200, {"content-type": "application/json"}, json.dumps(body).encode())
            record, stop = self.run_response("effort_only_ecnu_plus", response)
            self.assertEqual(record["result"], result)
            self.assertIsNone(stop)
            self.assertIs(record["actual_response_shape"]["thinking_observed"], None if tokens is None else tokens > 0)

    def test_tool_followup_uses_real_message_in_memory_only(self):
        call = {"id": "call_test", "type": "function",
                "function": {"name": "echo", "arguments": json.dumps({"value": "ping"})}}
        message = {"role": "assistant", "tool_calls": [call], "reasoning_content": "private reasoning"}
        first, followup = self.case("chat_thinking_tool_first"), self.case("chat_thinking_tool_continue")
        for variant, valid in (
            (message, True), ({**message, "reasoning_content": None}, False),
            ({**message, "tool_calls": [{**call, "id": None}]}, False),
            ({**message, "tool_calls": [{**call, "function": {"name": "echo", "arguments": "{}"}}]}, False),
        ):
            with self.subTest(valid=valid):
                body = {"choices": [{"message": variant, "finish_reason": "tool_calls"}]}
                context = self.context()
                with patch.object(smoke_test, "request", return_value=smoke_test.HttpResult(200, {}, json.dumps(body).encode())) as send:
                    one = smoke_test.run_one(context, first)
                    two = smoke_test.run_one(context, followup)
                self.assertEqual(one["result"] == "pass", valid)
                self.assertEqual(send.call_count, 2 if valid else 1)
                self.assertNotIn("private reasoning", json.dumps([one, two]))
                if valid:
                    history = send.call_args.kwargs["payload"]["messages"]
                    self.assertEqual(history[1], message)
                    self.assertEqual(history[2]["tool_call_id"], call["id"])
                else:
                    self.assertEqual(two["result"], "skipped")

    def test_messages_reasoning_counter_without_thinking_block(self):
        for usage, expected in (({}, "inconclusive"), ({"reasoning_tokens": 0}, "pass"),
                                ({"output_tokens_details": {"reasoning_tokens": 5}}, "mismatch")):
            body = {"content": [{"type": "text", "text": "ok"}], "stop_reason": "end_turn", "usage": usage}
            record, _ = self.run_response("anthropic_effort_none", smoke_test.HttpResult(200, {}, json.dumps(body).encode()))
            self.assertEqual(record["result"], expected)

    def test_langchain_sends_strings_without_dimensions(self):
        import httpx2

        for length, expected in ((1024, "pass"), (100, "mismatch")):
            seen = []

            def respond(request, seen=seen, length=length):
                seen.append(json.loads(request.content))
                return httpx2.Response(200, json={"object": "list", "model": "ecnu-embedding-small",
                    "data": [{"object": "embedding", "index": 0, "embedding": [0.5] * length}],
                    "usage": {"prompt_tokens": 1, "total_tokens": 1}})

            with patch.object(httpx2, "HTTPTransport", return_value=httpx2.MockTransport(respond)):
                record = smoke_test.run_one(self.context(), self.case("langchain_embedding_live"))
            self.assertEqual(record["result"], expected)
            self.assertEqual(len(seen), 1)
            self.assertEqual(seen[0]["input"], ["smoke test"])
            self.assertNotIn("dimensions", seen[0])

    def test_anthropic_sdk_posts_once_to_messages_endpoint(self) -> None:
        import httpx2

        spec = self.case("anthropic_sdk_plus")
        requests = []

        def respond(request: httpx2.Request) -> httpx2.Response:
            requests.append((request.method, str(request.url), json.loads(request.content)))
            return httpx2.Response(200, json={
                "model": "ecnu-plus", "stop_reason": "end_turn",
                "content": [{"type": "text", "text": "ok"}],
            })

        context = self.context()
        with patch.object(httpx2, "HTTPTransport", return_value=httpx2.MockTransport(respond)):
            record = smoke_test.run_one(context, spec)

        self.assertEqual(record["result"], "pass", record["actual_response_shape"])
        self.assertEqual(requests, [("POST", spec.endpoint, spec.payload)])
        self.assertEqual(record["actual_response_shape"]["request_attempt_count"], 1)

    def test_anthropic_sdk_skips_legacy_version_before_creating_transport(self) -> None:
        spec = self.case("anthropic_sdk_plus")
        context = self.context()
        with (
            patch("httpx2.HTTPTransport") as transport,
            patch("importlib.metadata.version", return_value="0.125.0") as version,
        ):
            record = smoke_test.run_one(context, spec)

        version.assert_called_once_with("anthropic")
        transport.assert_not_called()
        self.assertEqual(record["result"], "skipped")
        self.assertIn("anthropic>=1.0.0", record["notes"][0])
        self.assertIn("httpx2", record["notes"][0])
        self.assertIn("0.125.0", record["notes"][0])
        self.assertEqual(context.budget.reserved, 0.0)

class StructuredOutputTest(unittest.TestCase):
    @staticmethod
    def shape(kind: str, content: str, finish_reason: str | None = "stop"):
        response = smoke_test.HttpResult(
            200,
            {"content-type": "application/json"},
            json.dumps(
                {
                    "choices": [{"message": {"content": content}, "finish_reason": finish_reason}],
                    "usage": {"prompt_tokens": 1, "completion_tokens": 1},
                }
            ).encode(),
        )
        return smoke_test.summarize_response(kind, response)

    def test_schema_checks_fields_but_not_semantic_correctness(self) -> None:
        content = '{"name":"wrong name","department":"wrong department"}'
        shape = self.shape("structured", content)
        self.assertTrue(smoke_test.response_matches("structured", 200, shape))
        self.assertFalse(shape["semantic_match"])
        self.assertNotIn("wrong name", json.dumps(shape))
        for content in ('{}', '{"name":"n"}', '{"name":1,"department":"d"}', '{"name":"n","department":"d","extra":true}'):
            with self.subTest(content=content):
                shape = self.shape("structured", content)
                self.assertFalse(smoke_test.response_matches("structured", 200, shape))

    def test_json_object_does_not_require_schema_fields(self) -> None:
        for content in ('{}', '{"arbitrary":[1,true,null]}'):
            with self.subTest(content=content):
                shape = self.shape("structured_object", content)
                self.assertTrue(smoke_test.response_matches("structured_object", 200, shape))
                for field in ("schema_valid", "required_fields_valid", "additional_property_count", "semantic_match"):
                    self.assertNotIn(field, shape)

    def test_both_formats_reject_fences_non_objects_and_invalid_json(self) -> None:
        invalid_contents = (
            '```json\n{"name":"n","department":"d"}\n```',
            '{"name":"n","department":',
            '[]',
            'null',
            '{"name":"n","department":"d","invalid":NaN}',
            '{"invalid":Infinity}',
        )
        for kind in ("structured", "structured_object"):
            for content in invalid_contents:
                with self.subTest(kind=kind, content=content):
                    shape = self.shape(kind, content)
                    self.assertFalse(shape["structured_json_valid"])
                    self.assertFalse(smoke_test.response_matches(kind, 200, shape))

    def test_valid_json_still_requires_normal_completion(self) -> None:
        content = '{"name":"n","department":"d"}'
        for kind in ("structured", "structured_object"):
            for finish_reason in ("length", "content_filter", None):
                with self.subTest(kind=kind, finish_reason=finish_reason):
                    shape = self.shape(kind, content, finish_reason)
                    self.assertTrue(shape["structured_json_valid"])
                    self.assertFalse(smoke_test.response_matches(kind, 200, shape))


class EvidenceAndProfileTest(unittest.TestCase):
    def test_openai_sdk_chat_report(self) -> None:
        import httpx2

        requests = []

        def respond(request: httpx2.Request) -> httpx2.Response:
            requests.append((request.method, str(request.url)))
            return httpx2.Response(200, json={
                "choices": [{"message": {"role": "assistant", "content": "ok"}, "finish_reason": "stop"}],
                "usage": {"prompt_tokens": 1, "completion_tokens": 1},
            })

        with (
            patch.object(smoke_test.os, "environ", {**smoke_test.os.environ, "ECNU_API_KEY": "test-key"}),
            patch.object(httpx2, "HTTPTransport", return_value=httpx2.MockTransport(respond)),
            patch("sys.stdout", new_callable=io.StringIO) as output,
        ):
            code = smoke_test.main(["--case", "openai_sdk_chat", "--strict"])

        report = json.loads(output.getvalue())
        self.assertEqual(code, 0, report["cases"][0]["notes"])
        self.assertEqual(requests, [("POST", smoke_test.OPENAI_BASE + "/chat/completions")])
        self.assertEqual(report["cases"][0]["actual_response_shape"]["request_attempt_count"], 1)
        self.assertNotIn("test-key", json.dumps(report))

    def test_case_discovery_needs_no_key_and_sends_no_requests(self):
        with (
            patch.object(smoke_test.os, "environ", {}),
            patch.object(smoke_test, "request", side_effect=AssertionError("network")),
            patch("sys.stdout", new_callable=io.StringIO) as output,
        ):
            self.assertEqual(smoke_test.main(["--list"]), 0)
        listing = output.getvalue()
        cases = smoke_test.build_cases()
        self.assertEqual(len({case.case_id for case in cases}), len(cases))
        for spec in cases:
            self.assertIn(spec.case_id, listing)
            self.assertIn(spec.documented_expectation, listing)
            self.assertTrue(spec.endpoint.startswith("https://chat.ecnu.edu.cn/"))
        self.assertIn("credits", listing)
        self.assertIn("reservation", listing.lower())
        self.assertIn("temporarily free", listing.lower())
        for mode in ("omitted", "disabled"):
            self.assertIn(f"reasoning_effort=low and thinking {mode}", listing)
        self.assertNotIn("data:image", listing)

    def test_default_get_only_and_explicit_filter(self):
        response = smoke_test.HttpResult(200, {}, b'{"data": [{"id":"ecnu-plus"}]}')
        with (
            patch.object(smoke_test.os, "environ", {"ECNU_API_KEY": "test-key", "ECNU_MAX_CREDITS": "200"}),
            patch.object(smoke_test, "request", return_value=response) as send,
            patch("sys.stdout", new_callable=io.StringIO) as output,
        ):
            self.assertEqual(smoke_test.main([]), 0)
            send.assert_called_once()
            self.assertEqual(send.call_args.args, ("GET", smoke_test.OPENAI_BASE + "/models"))
            self.assertEqual(json.loads(output.getvalue())["budget"]["max_credits"], 50)
            with patch("sys.stderr", new_callable=io.StringIO), self.assertRaises(SystemExit):
                smoke_test.main(["--profile", "core", "--case", "tts_xiayu_pcm"])
            send.assert_called_once()

    def test_strict_distinguishes_missing_evidence_and_skips(self):
        for case, result in (
            ("tts_xiayu_pcm", "skipped"), ("chat_thinking_tool_continue", "skipped"),
            ("chat_basic_ecnu_plus", "mismatch"), ("effort_only_ecnu_plus", "inconclusive"),
        ):
            body = {"choices": [{"finish_reason": "stop", "message": {"content": "ok"}}],
                    "usage": {"prompt_tokens": 1}}
            data = b"{}" if result == "mismatch" else json.dumps(body).encode()
            with (
                self.subTest(case=case),
                patch.object(smoke_test.os, "environ", {"ECNU_API_KEY": "test-key"}),
                patch.object(smoke_test, "request", return_value=smoke_test.HttpResult(200, {}, data)) as send,
                patch("sys.stdout", new_callable=io.StringIO) as output,
            ):
                self.assertEqual(smoke_test.main(["--case", case, "--max-credits", "1", "--strict"]), 1)
                self.assertEqual(json.loads(output.getvalue())["cases"][0]["result"], result)
                self.assertEqual(send.call_count, 0 if result == "skipped" else 1)


if __name__ == "__main__":
    unittest.main()
