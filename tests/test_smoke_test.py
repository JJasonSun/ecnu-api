from __future__ import annotations

import importlib.util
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


class DefaultsTest(unittest.TestCase):
    def test_environment_does_not_override_credit_cap(self) -> None:
        with patch.object(smoke_test.os, "environ", {**smoke_test.os.environ, "MAX_TEST_CREDITS": "999"}):
            self.assertEqual(smoke_test._default_max_credits(), smoke_test.DEFAULT_MAX_CREDITS)


class EmbeddingContractTest(unittest.TestCase):
    def test_embedding_payload_has_only_model_and_string_input(self) -> None:
        for input_value in ("one", ["one", "two"]):
            payload = smoke_test.build_embedding_payload(input_value)
            self.assertEqual(set(payload), {"model", "input"})
            self.assertNotIn("dimensions", payload)
            if isinstance(payload["input"], list):
                self.assertTrue(all(isinstance(item, str) for item in payload["input"]))
            else:
                self.assertIsInstance(payload["input"], str)

    def test_embedding_payload_rejects_empty_and_token_ids(self) -> None:
        with self.assertRaises(ValueError):
            smoke_test.build_embedding_payload("")
        with self.assertRaises(TypeError):
            smoke_test.build_embedding_payload([])
        with self.assertRaises(TypeError):
            smoke_test.build_embedding_payload([1, 2])  # type: ignore[arg-type]

    @unittest.skipUnless(
        importlib.util.find_spec("httpx2")
        and importlib.util.find_spec("langchain_openai"),
        "optional LangChain dependencies are not installed",
    )
    def test_langchain_mock_transport_sends_strings_without_dimensions(self) -> None:
        shape, attempts = smoke_test.run_langchain_mock_capture()
        self.assertEqual(attempts, 1)
        self.assertTrue(shape["input_is_string_array"])
        self.assertFalse(shape["dimensions_present"])
        self.assertEqual(shape["vector_lengths"], [1024, 1024])


class TransportBudgetAndCleanupTest(unittest.TestCase):
    @unittest.skipUnless(importlib.util.find_spec("httpx2"), "httpx2 is not installed")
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

    def test_authenticated_429_stops_later_cases(self) -> None:
        first = smoke_test._case(
            "first",
            ("core",),
            "test",
            smoke_test.OPENAI_BASE + "/test",
            "ecnu-plus",
            {},
            "test",
            "generic",
            (200,),
            custom_executor=lambda context, spec: smoke_test.Execution(
                smoke_test.HttpResult(429, {"content-type": "application/json"}, b"{}"),
                "mock",
            ),
        )
        second_called = False

        def second_executor(context, spec):  # type: ignore[no-untyped-def]
            nonlocal second_called
            second_called = True
            return smoke_test.Execution(smoke_test.HttpResult(200, {}, b"{}"), "mock")

        second = smoke_test._case(
            "second",
            ("core",),
            "test",
            smoke_test.OPENAI_BASE + "/test",
            "ecnu-plus",
            {},
            "test",
            "generic",
            (200,),
            custom_executor=second_executor,
        )
        with smoke_test.temporary_artifacts() as directory:
            context = smoke_test.RunContext(
                "test-key", 1.0, directory, smoke_test.CreditBudget(10.0)
            )
            smoke_test.run_one(context, first)
            record = smoke_test.run_one(context, second)
        self.assertFalse(second_called)
        self.assertEqual(record["result"], "skipped")
        self.assertIn("HTTP 429", record["notes"][0])

    def test_429_from_invalid_probe_stops_every_later_case(self) -> None:
        invalid = next(
            case for case in smoke_test.build_cases() if case.case_id == "models_invalid_token"
        )
        invalid = replace(
            invalid,
            custom_executor=lambda context, spec: smoke_test.Execution(
                smoke_test.HttpResult(429, {"content-type": "application/json"}, b"{}"),
                "mock",
            ),
        )
        later = next(
            case for case in smoke_test.build_cases() if case.case_id == "models_missing_auth"
        )
        called = False

        def execute_later(context, spec):  # type: ignore[no-untyped-def]
            nonlocal called
            called = True
            return smoke_test.Execution(smoke_test.HttpResult(200, {}, b"{}"), "mock")

        later = replace(later, custom_executor=execute_later)
        with smoke_test.temporary_artifacts() as directory:
            context = smoke_test.RunContext(
                "test-key", 1.0, directory, smoke_test.CreditBudget(10.0)
            )
            smoke_test.run_one(context, invalid)
            record = smoke_test.run_one(context, later)
        self.assertFalse(called)
        self.assertEqual(record["result"], "skipped")
        self.assertIn("global stop", record["notes"][0])

    def test_case_specific_401_requires_prior_valid_auth(self) -> None:
        spec = next(
            case
            for case in smoke_test.build_cases()
            if case.case_id == "error_unsupported_model"
        )
        response = smoke_test.Execution(
            smoke_test.HttpResult(
                401,
                {"content-type": "application/json"},
                b'{"detail":"metadata failure"}',
            ),
            "mock",
        )
        with smoke_test.temporary_artifacts() as directory:
            context = smoke_test.RunContext(
                "test-key", 1.0, directory, smoke_test.CreditBudget(10.0)
            )
            with patch.object(smoke_test, "raw_executor", return_value=response):
                record = smoke_test.run_one(context, spec)
        self.assertEqual(record["result"], "mismatch")
        self.assertIn("HTTP 401", context.stop_reason or "")

        with smoke_test.temporary_artifacts() as directory:
            context = smoke_test.RunContext(
                "test-key", 1.0, directory, smoke_test.CreditBudget(10.0)
            )
            context.state["valid_auth_observed"] = True
            with patch.object(smoke_test, "raw_executor", return_value=response):
                smoke_test.run_one(context, spec)
        self.assertIsNone(context.stop_reason)

    def test_unexpected_transport_attempt_stops_and_counts_allowance(self) -> None:
        first = smoke_test._case(
            "retrying",
            ("core",),
            "test",
            smoke_test.OPENAI_BASE + "/test",
            "ecnu-plus",
            {},
            "one attempt",
            "generic",
            (200,),
            cost=0.25,
            custom_executor=lambda context, spec: smoke_test.Execution(
                smoke_test.HttpResult(200, {"content-type": "application/json"}, b"{}"),
                "mock",
                attempts=2,
            ),
        )
        second = replace(first, case_id="later")
        with smoke_test.temporary_artifacts() as directory:
            context = smoke_test.RunContext(
                "test-key", 1.0, directory, smoke_test.CreditBudget(10.0)
            )
            first_record = smoke_test.run_one(context, first)
            second_record = smoke_test.run_one(context, second)
        self.assertEqual(first_record["result"], "mismatch")
        self.assertEqual(
            first_record["actual_response_shape"]["estimated_consumed_credits"],
            0.5,
        )
        self.assertEqual(second_record["result"], "skipped")
        self.assertIn("more than once", second_record["notes"][0])

    def test_local_client_error_without_request_does_not_stop_later_cases(self) -> None:
        def executor(attempts):  # type: ignore[no-untyped-def]
            return lambda context, spec: smoke_test.Execution(
                smoke_test.HttpResult(None, {}, b"", "TypeError"), "mock", attempts=attempts
            )

        local = smoke_test._case(
            "local", ("core",), "test", smoke_test.OPENAI_BASE + "/test", "ecnu-plus",
            {}, "sdk setup", "generic", (200,), cost=0.1, custom_executor=executor(0),
        )
        later = replace(local, case_id="later", custom_executor=executor(1))
        last = replace(local, case_id="last")
        with smoke_test.temporary_artifacts() as directory:
            context = smoke_test.RunContext("test-key", 1.0, directory, smoke_test.CreditBudget(10.0))
            first = smoke_test.run_one(context, local)
            self.assertEqual(context.budget.reserved, 0.0)
            self.assertEqual(context.estimated_consumed_credits, 0.0)
            records = [first] + [smoke_test.run_one(context, spec) for spec in (later, last)]
        self.assertEqual(records[0]["actual_response_shape"]["estimated_consumed_credits"], 0.0)
        self.assertEqual(records[0]["result"], "inconclusive")
        self.assertIn("before any request", records[0]["notes"][0])
        self.assertEqual(records[1]["result"], "inconclusive")
        self.assertIn("ambiguous", records[1]["notes"][0])
        self.assertEqual(records[2]["result"], "skipped")

    def test_unattempted_preflight_skip_releases_reservation(self) -> None:
        skipped = smoke_test._case(
            "unavailable",
            ("core",),
            "test",
            smoke_test.OPENAI_BASE + "/test",
            "ecnu-plus",
            {},
            "optional dependency",
            "generic",
            (200,),
            cost=1.0,
            custom_executor=lambda context, spec: smoke_test.SkipExecution(
                "dependency missing"
            ),
        )
        executed = replace(
            skipped,
            case_id="available",
            custom_executor=lambda context, spec: smoke_test.Execution(
                smoke_test.HttpResult(200, {"content-type": "application/json"}, b"{}"),
                "mock",
            ),
        )
        with smoke_test.temporary_artifacts() as directory:
            context = smoke_test.RunContext(
                "test-key", 1.0, directory, smoke_test.CreditBudget(1.0)
            )
            skipped_record = smoke_test.run_one(context, skipped)
            executed_record = smoke_test.run_one(context, executed)
        self.assertEqual(skipped_record["result"], "skipped")
        self.assertEqual(executed_record["result"], "pass")
        self.assertEqual(context.budget.reserved, 1.0)

    def test_temporary_artifacts_are_removed_on_exception(self) -> None:
        directory = None
        with self.assertRaises(RuntimeError):
            with smoke_test.temporary_artifacts() as temporary:
                directory = temporary
                (temporary / "media.bin").write_bytes(b"media")
                raise RuntimeError("stop")
        self.assertIsNotNone(directory)
        self.assertFalse(directory.exists())  # type: ignore[union-attr]


class PreflightMatcherTest(unittest.TestCase):
    @staticmethod
    def case(case_id: str):  # type: ignore[no-untyped-def]
        return next(case for case in smoke_test.build_cases() if case.case_id == case_id)

    def run_response(self, case_id, response):
        spec = replace(self.case(case_id), custom_executor=lambda *_: smoke_test.Execution(response, "synthetic"))
        with smoke_test.temporary_artifacts() as directory:
            context = smoke_test.RunContext("test-key", 1.0, directory, smoke_test.CreditBudget(10.0))
            return smoke_test.run_one(context, spec), context.stop_reason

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

    def test_incomplete_usage_reserves_at_least_known_cost(self) -> None:
        spec = self.case("chat_basic_ecnu_plus")
        for usage in ({"reasoning_tokens": 3}, {"prompt_tokens": 1}, {"output_tokens": 1},
                      {"prompt_tokens": 1, "completion_tokens": 0, "reasoning_tokens": 3}):
            credits, basis = smoke_test.estimate_consumed_credits(spec, 200, {"usage_counters": usage}, multiplier=2)
            self.assertEqual(credits, spec.estimated_credits * 2)
            self.assertGreater(credits, 0)
            self.assertIn("incomplete", basis)
        repeated = {"reasoning_tokens": 1000, "completion_tokens_details": {"reasoning_tokens": 1000}}
        credits, _ = smoke_test.estimate_consumed_credits(spec, 200, {"usage_counters": repeated})
        self.assertAlmostEqual(credits, 0.32)
        zero = {"prompt_tokens": 0, "completion_tokens": 0}
        credits, basis = smoke_test.estimate_consumed_credits(spec, 200, {"usage_counters": zero})
        self.assertEqual(credits, 0)
        self.assertNotIn("incomplete", basis)

    def test_models_valid_rejects_empty_ids(self) -> None:
        spec = self.case("models_valid")
        self.assertFalse(
            smoke_test.case_response_matches(
                spec, 200, {"valid_json": True, "model_ids": []}
            )
        )

    def test_multimodal_models_are_documented(self) -> None:
        models = ["ecnu-embedding-vl", "ecnu-rerank-vl"]
        classification = smoke_test.classify_models(models)
        self.assertEqual(classification["documented-and-visible"], models)
        self.assertEqual(classification["visible-but-undocumented"], [])
        self.assertTrue(
            set(models) <= set(smoke_test.classify_models([])["documented-but-not-visible"])
        )

    def test_authentication_requires_a_successful_protected_request(self) -> None:
        discovery = {"object": "list", "data": [{"id": "ecnu-plus"}]}
        chat = {
            "choices": [{"message": {"role": "assistant", "content": "ok"}}],
            "usage": {"prompt_tokens": 1, "completion_tokens": 1},
        }
        for case_id, body, external, verified in (
            ("models_valid", discovery, False, False),
            ("chat_basic_ecnu_plus", chat, False, True),
            ("chat_basic_ecnu_plus", {}, False, False),
            ("chat_basic_ecnu_plus", chat, True, False),
        ):
            with self.subTest(case=case_id, body=body, external=external):
                control = self.case(case_id)
                if external:
                    control = replace(control, endpoint="https://example.test/v1/chat/completions")
                success = smoke_test.Execution(smoke_test.HttpResult(
                    200, {"content-type": "application/json"}, json.dumps(body).encode()
                ), "mock")
                denied = smoke_test.Execution(smoke_test.HttpResult(
                    401, {"content-type": "application/json"}, b'{"detail":"metadata failure"}'
                ), "mock")
                with smoke_test.temporary_artifacts() as directory:
                    context = smoke_test.RunContext(
                        "test-key", 1.0, directory, smoke_test.CreditBudget(10.0)
                    )
                    with patch.object(smoke_test, "raw_executor", return_value=success):
                        smoke_test.run_one(context, control)
                    self.assertEqual(bool(context.state.get("valid_auth_observed")), verified)
                    self.assertEqual(bool(context.state.get("successful_models")), verified)
                    with patch.object(smoke_test, "raw_executor", return_value=denied):
                        record = smoke_test.run_one(context, self.case("error_unsupported_model"))
                    self.assertEqual(context.stop_reason is None, verified)
                    self.assertEqual(
                        any("already verified bearer" in note for note in record["notes"]),
                        verified,
                    )

    def test_expected_errors_require_json_and_tts_error_structure(self) -> None:
        generic = self.case("error_missing_model")
        text_shape = smoke_test.summarize_response(
            "generic",
            smoke_test.HttpResult(422, {"content-type": "text/plain"}, b"invalid"),
        )
        self.assertFalse(smoke_test.case_response_matches(generic, 422, text_shape))

        tts = self.case("tts_invalid_voice")
        empty_json = smoke_test.summarize_response(
            "generic",
            smoke_test.HttpResult(400, {"content-type": "application/json"}, b"{}"),
        )
        detail_json = smoke_test.summarize_response(
            "generic",
            smoke_test.HttpResult(
                400,
                {"content-type": "application/json"},
                b'{"detail":"invalid voice"}',
            ),
        )
        documented_json = smoke_test.summarize_response(
            "generic",
            smoke_test.HttpResult(
                400,
                {"content-type": "application/json"},
                b'{"error":"invalid voice","request_id":"test","details":{}}',
            ),
        )
        self.assertFalse(smoke_test.case_response_matches(tts, 400, empty_json))
        self.assertFalse(smoke_test.case_response_matches(tts, 400, detail_json))
        self.assertTrue(smoke_test.case_response_matches(tts, 400, documented_json))

    def test_max_1m_401_is_local_and_plain_max_fallback_runs(self) -> None:
        suffix = replace(
            self.case("anthropic_max_1m"),
            custom_executor=lambda context, spec: smoke_test.Execution(
                smoke_test.HttpResult(
                    401, {"content-type": "application/json"}, b'{"detail":"suffix"}'
                ),
                "mock",
            ),
        )
        fallback_body = json.dumps(
            {
                "model": "ecnu-max",
                "content": [{"type": "text", "text": "ok"}],
                "usage": {"input_tokens": 1, "output_tokens": 1},
            }
        ).encode()
        fallback = replace(
            self.case("anthropic_max_1m_fallback_plain_max"),
            custom_executor=lambda context, spec: smoke_test.Execution(
                smoke_test.HttpResult(
                    200, {"content-type": "application/json"}, fallback_body
                ),
                "mock",
            ),
        )
        with smoke_test.temporary_artifacts() as directory:
            context = smoke_test.RunContext(
                "test-key", 1.0, directory, smoke_test.CreditBudget(10.0)
            )
            fallback_record = smoke_test.run_one(context, fallback)
            suffix_record = smoke_test.run_one(context, suffix)
        self.assertEqual(fallback_record["result"], "pass")
        self.assertEqual(suffix_record["result"], "mismatch")
        self.assertIsNone(context.stop_reason)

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

    def test_image_requires_verified_mime_dimensions_and_hash(self) -> None:
        spec = self.case("image_generation_documented")
        good = {
            "data_count": 1,
            "media_verified": True,
            "media_content_type": "image/png",
            "pixel_dimensions": [512, 512],
            "sha256": "a" * 64,
        }
        self.assertTrue(smoke_test.case_response_matches(spec, 200, good))
        for key in ("media_verified", "media_content_type", "pixel_dimensions", "sha256"):
            broken = dict(good)
            broken.pop(key)
            self.assertFalse(smoke_test.case_response_matches(spec, 200, broken))

    def test_private_dns_and_redirect_targets_are_rejected(self) -> None:
        private_info = [(2, 1, 6, "", ("127.0.0.1", 443))]
        with patch.object(smoke_test.socket, "getaddrinfo", return_value=private_info):
            self.assertIsNone(
                smoke_test._resolve_public_https("https://private.test/image.png")
            )
        self.assertFalse(smoke_test._public_ip("224.0.0.1"))
        self.assertFalse(smoke_test._public_ip("64:ff9b::7f00:1"))

        public = "https://public.test/image.png"
        redirect = smoke_test.HttpResult(
            302, {"location": "https://private.test/image.png"}, b""
        )
        with patch.object(
            smoke_test,
            "_resolve_public_https",
            side_effect=[(smoke_test.urlsplit(public), "93.184.216.34"), None],
        ), patch.object(smoke_test, "_pinned_https_get", return_value=redirect) as get:
            result = smoke_test.fetch_public_image(
                public, 1.0
            )
        self.assertEqual(get.call_count, 1)
        self.assertIn("public HTTPS", result.transport_error or "")

    def test_image_download_bytes_are_bounded(self) -> None:
        body, exceeded = smoke_test._read_bounded(io.BytesIO(b"x" * 11), 10)
        self.assertEqual(len(body), 10)
        self.assertTrue(exceeded)

    def test_image_integrity_requires_complete_valid_png(self) -> None:
        valid = smoke_test.make_test_png()
        self.assertEqual(smoke_test._image_dimensions(valid), [16, 16])
        self.assertEqual(smoke_test._image_mime(valid), "image/png")
        self.assertIsNone(smoke_test._image_dimensions(valid[:24]))
        corrupted = bytearray(valid)
        corrupted[-5] ^= 1
        self.assertIsNone(smoke_test._image_mime(bytes(corrupted)))
        header = smoke_test.struct.pack(
            ">IIBBBBB", 512, 512, 8, 6, 0, 0, 0
        )
        forged = (
            b"\x89PNG\r\n\x1a\n"
            + smoke_test._png_chunk(b"IHDR", header)
            + smoke_test._png_chunk(b"IDAT", smoke_test.zlib.compress(b"x"))
            + smoke_test._png_chunk(b"IEND", b"")
        )
        self.assertIsNone(smoke_test._image_dimensions(forged))

    def test_usage_counters_and_base_credit_estimate_are_retained(self) -> None:
        spec = self.case("chat_basic_ecnu_max")
        shape = {
            "usage_counters": {
                "prompt_tokens": 100,
                "completion_tokens": 10,
                "prompt_tokens_details": {"cached_tokens": 20},
            }
        }
        credits, basis = smoke_test.estimate_consumed_credits(spec, 200, shape)
        self.assertAlmostEqual(credits, 0.0366)
        self.assertIn("ecnu-max", basis)
        self.assertIn("base/off-peak", basis)
        self.assertIn("peak multiplier not applied", basis)

        sdk_embedding = self.case("openai_sdk_embedding")
        fixed, fixed_basis = smoke_test.estimate_consumed_credits(
            sdk_embedding, 200, {"usage_counters": {"prompt_tokens": 5}}
        )
        self.assertEqual(fixed, 0.05)
        self.assertIn("embedding", fixed_basis)

        response = smoke_test.HttpResult(
            200,
            {"content-type": "application/json"},
            json.dumps(
                {
                    "choices": [{"message": {"content": "ok"}}],
                    "usage": shape["usage_counters"],
                }
            ).encode(),
        )
        summary = smoke_test.summarize_response("chat", response)
        self.assertEqual(summary["usage_counters"], shape["usage_counters"])

    def test_plus_pricing_and_beijing_peak_boundaries(self) -> None:
        plus = self.case("chat_basic_ecnu_plus")
        usage = {"usage_counters": {
            "prompt_tokens": 100_000, "prompt_tokens_details": {"cached_tokens": 90_000},
            "completion_tokens": 1000, "reasoning_tokens": 400,
            "completion_tokens_details": {"reasoning_tokens": 400},
        }}
        self.assertAlmostEqual(smoke_test._dialog_allowance("ecnu-plus", {"max_tokens": 1000}), 0.32)
        for day, hour, minute, factor in (
            (27, 23, 59, 1), (28, 0, 0, 2), (28, 13, 59, 2), (28, 14, 0, 1),
            (26, 6, 0, 1), (27, 6, 0, 1),
        ):
            instant = datetime(2026, 12, day, hour, minute, tzinfo=timezone.utc)
            with self.subTest(instant=instant):
                self.assertEqual(smoke_test.price_multiplier(plus, instant), factor)
                credits, _ = smoke_test.estimate_consumed_credits(plus, 200, usage, multiplier=factor)
                self.assertAlmostEqual(credits, 1.84 * factor)
        peak = datetime(2026, 12, 28, 12, tzinfo=timezone.utc)
        for case_id in ("anthropic_opus_mapping", "responses_plus_basic", "openai_sdk_chat"):
            self.assertEqual(smoke_test.price_multiplier(self.case(case_id), peak), 2)
        for case_id in ("openai_sdk_embedding", "rerank_default", "decision_three_types",
                        "tts_xiayu_pcm", "image_generation_documented"):
            self.assertEqual(smoke_test.price_multiplier(self.case(case_id), peak), 1)

    def test_peak_reservation_stops_before_sending(self) -> None:
        spec = replace(self.case("chat_basic_ecnu_plus"), custom_executor=lambda *_: self.fail("sent"))
        peak = datetime(2026, 12, 28, 12, tzinfo=timezone.utc)
        with smoke_test.temporary_artifacts() as directory:
            context = smoke_test.RunContext("test-key", 1.0, directory, smoke_test.CreditBudget(spec.estimated_credits))
            record = smoke_test.run_one(context, spec, at=peak)
        self.assertEqual(record["result"], "skipped")
        self.assertTrue(context.budget.exhausted)

    def test_embedding_and_rerank_prices_distinguish_multimodal_models(self) -> None:
        for case_id, model, expected in (
            ("embedding_scalar", "ecnu-embedding-small", 0.05),
            ("embedding_scalar", "ecnu-embedding-vl", 0.2),
            ("rerank_default", "ecnu-rerank", 0.05),
            ("rerank_default", "ecnu-rerank-vl", 0.2),
        ):
            spec = replace(self.case(case_id), model=model)
            for status in (200, None):
                with self.subTest(model=model, status=status):
                    credits, _ = smoke_test.estimate_consumed_credits(spec, status, {})
                    self.assertEqual(credits, expected)
        for spec in smoke_test.build_cases():
            if spec.model == "ecnu-rerank":
                self.assertEqual(spec.estimated_credits, 0.05)

    def test_base64_embedding_vectors_are_counted_as_float32(self) -> None:
        import base64
        import struct

        encoded = base64.b64encode(struct.pack("<1024f", *([0.5] * 1024))).decode()
        partial = base64.b64encode(struct.pack("<1024f", *([0.5] * 1024)) + b"x").decode()
        for embedding, expected in ((encoded, [1024]), ([0.5] * 1024, [1024]), ("not base64!", [0]), (partial, [0])):
            body = {"data": [{"index": 0, "embedding": embedding}], "usage": {"prompt_tokens": 1}}
            response = smoke_test.HttpResult(200, {"content-type": "application/json"}, json.dumps(body).encode())
            with self.subTest(kind=type(embedding).__name__, expected=expected):
                shape = smoke_test.summarize_response("embedding", response)
                self.assertEqual(shape["vector_lengths"], expected)
                self.assertEqual(smoke_test.case_response_matches(self.case("openai_sdk_embedding"), 200, shape), expected == [1024])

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
        for status in (200, None, 400):
            credits, basis = smoke_test.estimate_consumed_credits(spec, status, shape(valid))
            self.assertEqual(credits, spec.estimated_credits)
            self.assertGreater(credits, 0.0)
            self.assertIn("free", basis)
        self.assertIn("ecnu-decision", smoke_test.DOCUMENTED_MODELS)

    def test_effort_controls_distinguish_chat_and_compatibility_inputs(self) -> None:
        for tier in ("low", "high", "xhigh"):
            spec = self.case("effort_" + tier + "_ecnu_plus")
            payload = spec.payload_factory(None)
            self.assertEqual(payload["thinking"], {"type": "enabled"})
            self.assertEqual(payload["reasoning_effort"], tier)
            self.assertEqual(spec.expected_statuses, (200,))
            self.assertIn(", ".join(smoke_test.PLUS_CHAT_TIERS), spec.documented_expectation)
            shape = {"choice_count": 1, "content_present": True, "usage_keys": ["completion_tokens"]}
            self.assertIsNone(smoke_test.case_response_matches(spec, 200, shape))
            self.assertFalse(smoke_test.case_response_matches(spec, 200, {
                **shape, "usage_counters": {"reasoning_tokens": 0},
            }))
            self.assertTrue(smoke_test.case_response_matches(spec, 200, {
                **shape, "usage_counters": {"reasoning_tokens": 3},
            }))
        for tier in ("medium", "max"):
            spec = self.case("effort_" + tier + "_ecnu_plus")
            self.assertEqual(spec.payload_factory(None)["reasoning_effort"], tier)
            self.assertNotIn(200, spec.expected_statuses)
        for protocol, field in (("responses", "reasoning"), ("anthropic", "output_config")):
            spec = self.case(protocol + "_plus_effort_medium")
            self.assertEqual(spec.payload_factory(None)[field]["effort"], "medium")
            self.assertEqual(spec.expected_statuses, (200,))
        for model in ("ecnu_max", "ecnu_plus"):
            only = self.case("effort_only_" + model).payload_factory(None)
            disabled = self.case("effort_disabled_" + model).payload_factory(None)
            self.assertNotIn("thinking", only)
            self.assertEqual(disabled, {**only, "thinking": {"type": "disabled"}})

    def test_invalid_effort_checks_native_tiers_when_reported(self) -> None:
        allowed = ["low", "medium", "high", "xhigh", "max"]
        for middle, expected in (("medium", False), ("high", True)):
            native = ["low", middle, "xhigh"]
            payload = {"detail": {"allowed": allowed, "native_allowed": native}}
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
        payload = self.case(case_id).payload_factory(None)
        self.assertEqual(payload["temperature"], 2)
        self.assertEqual(payload["thinking"], {"type": "disabled"})
        for status, expected in ((400, "pass"), (422, "pass"), (200, "mismatch")):
            record, _ = self.run_response(case_id, smoke_test.HttpResult(status, {}, b"{}"))
            self.assertEqual(record["result"], expected)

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

    def test_image_edit_and_generation_charge_only_success_or_ambiguous_attempt(self) -> None:
        for endpoint in ("/images/generations", "/images/edits"):
            spec = replace(
                self.case("image_generation_documented"),
                endpoint=smoke_test.OPENAI_BASE + endpoint,
            )
            for status, expected in ((200, 30.0), (None, 30.0), (400, 0.0), (500, 0.0)):
                with self.subTest(endpoint=endpoint, status=status):
                    credits, _ = smoke_test.estimate_consumed_credits(spec, status, {})
                    self.assertEqual(credits, expected)

    def test_compatibility_vision_is_unverified_and_behavior_checked(self) -> None:
        for case_id in (
            "responses_max_vision_compatibility",
            "anthropic_max_vision_compatibility",
        ):
            spec = self.case(case_id)
            self.assertTrue(spec.documented_expectation.startswith("Not documented"))
            base = {
                "output_count": 1,
                "output_text_present": True,
                "usage_keys": ["input_tokens"],
            } if case_id.startswith("responses") else {
                "content_count": 1,
                "text_present": True,
            }
            self.assertFalse(smoke_test.case_response_matches(spec, 200, base))
            self.assertTrue(
                smoke_test.case_response_matches(
                    spec, 200, {**base, "vision_behavior": "strip-image"}
                )
            )

    def test_thinking_tool_invariants(self) -> None:
        tool = self.case("chat_thinking_tool_first")
        shape = {
            "tool_call_count": 1,
            "tool_names": ["echo"],
            "tool_arguments_json_valid": [True],
            "tool_ping_argument": [True],
        }
        self.assertFalse(smoke_test.case_response_matches(tool, 200, shape))
        self.assertTrue(
            smoke_test.case_response_matches(
                tool, 200, {**shape, "reasoning_content_present": True}
            )
        )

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

        with smoke_test.temporary_artifacts() as directory:
            context = smoke_test.RunContext("test-key", 1.0, directory, smoke_test.CreditBudget(1.0))
            with patch.object(httpx2, "HTTPTransport", return_value=httpx2.MockTransport(respond)):
                record = smoke_test.run_one(context, spec)

        self.assertEqual(record["result"], "pass", record["actual_response_shape"])
        self.assertEqual(requests, [("POST", spec.endpoint, spec.payload_factory(context))])
        self.assertEqual(record["actual_response_shape"]["request_attempt_count"], 1)

    def test_anthropic_sdk_skips_legacy_version_before_creating_transport(self) -> None:
        spec = self.case("anthropic_sdk_plus")
        with smoke_test.temporary_artifacts() as directory:
            context = smoke_test.RunContext("test-key", 1.0, directory, smoke_test.CreditBudget(1.0))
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

    def test_anthropic_model_labels_are_diagnostic(self) -> None:
        for case_id in (
            "anthropic_plus", "anthropic_max", "anthropic_max_1m",
            "anthropic_max_1m_fallback_plain_max",
            "anthropic_sonnet_mapping", "anthropic_opus_mapping",
        ):
            with self.subTest(case=case_id):
                spec = self.case(case_id)
                body = {"model": "backend-model-label", "stop_reason": "end_turn",
                        "content": [{"type": "text", "text": "ok"}]}
                response = smoke_test.Execution(smoke_test.HttpResult(
                    200, {"content-type": "application/json"}, json.dumps(body).encode()
                ), "mock")
                with smoke_test.temporary_artifacts() as directory:
                    context = smoke_test.RunContext(
                        "test-key", 1.0, directory, smoke_test.CreditBudget(10.0)
                    )
                    with patch.object(smoke_test, "raw_executor", return_value=response):
                        record = smoke_test.run_one(context, spec)
                self.assertEqual(record["result"], "pass")
                shape = record["actual_response_shape"]
                self.assertEqual(shape["model"], "backend-model-label")
                self.assertFalse(shape["response_model_matches_request"])
                self.assertFalse(smoke_test.case_response_matches(
                    spec, 200, {**shape, "text_present": False}
                ))

    def test_effort_invariants_and_anthropic_bearer_only(self) -> None:
        none = self.case("responses_max_effort_none")
        low = self.case("responses_max_effort_low")
        base = {
            "output_count": 1,
            "output_text_present": True,
            "usage_keys": ["input_tokens"],
        }
        self.assertIsNone(smoke_test.case_response_matches(none, 200, base))
        self.assertTrue(smoke_test.case_response_matches(none, 200, {**base, "usage_counters": {"reasoning_tokens": 0}}))
        counters = {"output_tokens_details": {"reasoning_tokens": 3}}
        self.assertFalse(smoke_test.case_response_matches(none, 200, {**base, "usage_counters": counters}))
        self.assertTrue(smoke_test.case_response_matches(low, 200, {**base, "usage_counters": counters}))
        self.assertTrue(smoke_test.case_response_matches(low, 200, base))
        self.assertIsNone(smoke_test.thinking_observed(base))
        self.assertTrue(smoke_test.thinking_observed({**base, "usage_counters": counters}))
        self.assertTrue(
            smoke_test.case_response_matches(
                low, 200, {**base, "reasoning_content_present": True}
            )
        )
        headers = smoke_test._headers("anthropic", "test-key") or {}
        self.assertIn("Authorization", headers)
        self.assertNotIn("x-api-key", headers)

    def test_anthropic_effort_accepts_counters_without_thinking_blocks(self) -> None:
        none = self.case("anthropic_effort_none")
        low = self.case("anthropic_effort_low")
        for tokens in (0, 3):
            body = {"content": [{"type": "text", "text": "ok"}], "usage": {"reasoning_tokens": tokens}}
            shape = smoke_test.summarize_response("anthropic", smoke_test.HttpResult(200, {}, json.dumps(body).encode()))
            self.assertEqual(smoke_test.case_response_matches(none, 200, shape), tokens == 0)
            self.assertTrue(smoke_test.case_response_matches(low, 200, shape))
            self.assertIs(smoke_test.thinking_observed(shape), tokens > 0)
            record, _ = self.run_response(low.case_id, smoke_test.HttpResult(200, {}, json.dumps(body).encode()))
            self.assertEqual(record["result"], "pass")
            self.assertIs(record["actual_response_shape"]["thinking_observed"], tokens > 0)

    def test_effort_allowances_include_input_even_at_full_output(self) -> None:
        for name in ("anthropic_plus_effort_medium", "anthropic_effort_low",
                     "effort_only_ecnu_plus", "effort_only_ecnu_max"):
            spec = self.case(name)
            usage = {"input_tokens": 64, "output_tokens": spec.payload_factory(None)["max_tokens"]}
            for multiplier in (1, 2):
                with self.subTest(name=name, multiplier=multiplier):
                    estimate, _ = smoke_test.estimate_consumed_credits(
                        spec, 200, {"usage_counters": usage}, multiplier=multiplier
                    )
                    self.assertGreaterEqual(spec.estimated_credits * multiplier, estimate)

    def test_selected_sdk_cases_are_strict_required(self) -> None:
        selected = [
            case
            for case in smoke_test.build_cases()
            if "SDK" in case.protocol or "LangChain" in case.protocol
        ]
        self.assertTrue(selected)
        self.assertTrue(all(case.required for case in selected))

    def test_langchain_cases_require_exact_wire_and_vector_shapes(self) -> None:
        wire = self.case("langchain_embedding_wire_capture")
        valid_wire = {
            "input_is_string_array": True,
            "dimensions_present": False,
            "vector_count": 2,
            "vector_lengths": [1024, 1024],
        }
        self.assertTrue(smoke_test.case_response_matches(wire, 200, valid_wire))
        self.assertFalse(
            smoke_test.case_response_matches(
                wire, 200, {**valid_wire, "dimensions_present": True}
            )
        )
        live = self.case("langchain_embedding_live")
        valid_live = {
            "count": 1,
            "dimensions_present": False,
            "vector_lengths": [1024],
        }
        self.assertTrue(smoke_test.case_response_matches(live, 200, valid_live))
        self.assertFalse(
            smoke_test.case_response_matches(
                live, 200, {**valid_live, "vector_lengths": []}
            )
        )

    def test_rerank_requires_nonempty_indexed_numeric_results(self) -> None:
        spec = self.case("rerank_default")
        valid = {
            "result_count": 3,
            "indexes": [0, 1, 2],
            "score_types": ["float", "float", "float"],
        }
        self.assertTrue(smoke_test.case_response_matches(spec, 200, valid))
        for invalid in (
            {"result_count": 0, "indexes": [], "score_types": []},
            {**valid, "indexes": []},
            {**valid, "score_types": ["str", "str", "str"]},
        ):
            self.assertFalse(smoke_test.case_response_matches(spec, 200, invalid))

    def test_direct_vision_requires_image_understanding(self) -> None:
        spec = self.case("vision_direct_ecnu_plus")
        for status, content, finish_reason, expected in (
            (200, "A red square.", "stop", "pass"),
            (200, "A red square.", "length", "mismatch"),
            (200, "A red square.", "content_filter", "mismatch"),
            (200, "A red square.", None, "mismatch"),
            (200, "A red square.", ["stop"], "mismatch"),
            (200, "A red square.", {"reason": "stop"}, "mismatch"),
            (200, "I cannot inspect images.", "stop", "mismatch"),
            (200, "", "stop", "mismatch"),
            (422, "Images are unsupported.", None, "mismatch"),
        ):
            with self.subTest(status=status, content=content):
                payload = (
                    {"choices": [{"message": {"content": content}, "finish_reason": finish_reason}]}
                    if status == 200 else {"detail": content}
                )
                response = smoke_test.HttpResult(
                    status,
                    {"content-type": "application/json"},
                    json.dumps(payload).encode(),
                )
                with smoke_test.temporary_artifacts() as directory:
                    context = smoke_test.RunContext(
                        "test-key", 1.0, directory, smoke_test.CreditBudget(1.0)
                    )
                    with patch.object(
                        smoke_test, "raw_executor",
                        return_value=smoke_test.Execution(response, "mock"),
                    ):
                        record = smoke_test.run_one(context, spec)
                self.assertEqual(record["result"], expected)
                if finish_reason == "length":
                    self.assertEqual(record["actual_response_shape"]["vision_behavior"], "truncated")

    def test_core_vision_uses_plus_and_max_vision_stays_compatibility(self) -> None:
        core_vision = [
            case.model for case in smoke_test.build_cases()
            if "core" in case.profiles and "vision" in case.response_kind
        ]
        self.assertEqual(core_vision, ["ecnu-plus"])
        for case in smoke_test.build_cases():
            if "core" in case.profiles and case.model == "ecnu-max":
                self.assertNotIn("image_url", json.dumps(case.request_shape), case.case_id)
                self.assertNotIn("media_type", json.dumps(case.request_shape), case.case_id)
        for case_id in ("responses_max_vision_compatibility", "anthropic_max_vision_compatibility"):
            self.assertEqual(self.case(case_id).profiles, {"compatibility"})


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

    def test_matrix_covers_both_models_and_formats(self) -> None:
        cases = [case for case in smoke_test.build_cases() if case.case_id.startswith("structured_output_")]
        matrix = set()
        for case in cases:
            payload = case.payload_factory(None)
            response_format = payload["response_format"]
            matrix.add((payload["model"], response_format["type"]))
            self.assertEqual(case.profiles, frozenset({"core"}))
            self.assertEqual(payload["max_tokens"], 128)
            self.assertIn("Markdown", payload["messages"][0]["content"])
            if response_format["type"] == "json_schema":
                self.assertEqual(response_format["json_schema"]["schema"], smoke_test.STRUCTURED_SCHEMA)
                self.assertEqual(case.response_kind, "structured")
            else:
                self.assertEqual(response_format, {"type": "json_object"})
                self.assertEqual(case.response_kind, "structured_object")
        self.assertEqual(len(cases), 4)
        self.assertEqual(
            matrix,
            {(model, kind) for model in ("ecnu-plus", "ecnu-max") for kind in ("json_schema", "json_object")},
        )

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
                "choices": [{"message": {"role": "assistant", "content": "ok"}}],
                "usage": {"prompt_tokens": 1, "completion_tokens": 1},
            })

        with (
            patch.object(smoke_test.os, "environ", {**smoke_test.os.environ, "ECNU_API_KEY": "test-key"}),
            patch.object(httpx2, "HTTPTransport", return_value=httpx2.MockTransport(respond)),
            patch("sys.stdout", new_callable=io.StringIO) as output,
        ):
            code = smoke_test.main(["--profile", "core", "--case", "openai_sdk_chat", "--strict"])

        report = json.loads(output.getvalue())
        self.assertEqual(code, 0, report["cases"][0]["notes"])
        self.assertEqual(requests, [("POST", smoke_test.OPENAI_BASE + "/chat/completions")])
        self.assertEqual(report["schema_version"], 2)
        self.assertEqual(report["environment"]["httpx2_version"], httpx2.__version__)
        self.assertNotIn("httpx_version", report["environment"])

    def test_case_record_has_exact_required_schema(self) -> None:
        spec = smoke_test.build_cases()[0]
        record = smoke_test.skipped_record(spec, "offline")
        self.assertEqual(tuple(record), smoke_test.CASE_FIELDS)
        self.assertEqual(record["result"], "skipped")
        self.assertEqual(record["classification"], "application-policy")

    def test_explicit_optional_skip_fails_strict_mode(self) -> None:
        spec = replace(smoke_test.build_cases()[-1], required=False)
        record = smoke_test.skipped_record(spec, "budget")
        specs = {spec.case_id: spec}
        self.assertEqual(smoke_test.strict_failure_ids([record], specs, set()), [])
        self.assertEqual(
            smoke_test.strict_failure_ids([record], specs, {spec.case_id}),
            [spec.case_id],
        )

    def test_backend_model_label_is_recorded_without_failing_chat(self) -> None:
        spec = next(
            case
            for case in smoke_test.build_cases()
            if case.case_id == "chat_basic_ecnu_plus"
        )
        shape = {
            "choice_count": 1,
            "content_present": True,
            "usage_keys": ["prompt_tokens"],
            "model": "backend-model-label",
        }
        self.assertTrue(smoke_test.case_response_matches(spec, 200, shape))

    def test_negative_embedding_and_rerank_keep_success_shapes(self) -> None:
        cases = {case.case_id: case for case in smoke_test.build_cases()}
        self.assertEqual(cases["embedding_8193_chars"].response_kind, "embedding")
        self.assertEqual(cases["rerank_document_8193"].response_kind, "rerank")
        self.assertEqual(
            cases["langchain_embedding_wire_capture"].evidence_classification,
            "application-policy",
        )

    def test_anthropic_alias_budget_uses_effective_model(self) -> None:
        cases = {case.case_id: case for case in smoke_test.build_cases()}
        self.assertEqual(cases["anthropic_sonnet_mapping"].estimated_credits, 0.04)
        self.assertEqual(cases["anthropic_opus_mapping"].estimated_credits, 0.08)
        self.assertEqual(smoke_test._effective_dialog_model("ecnu-reasoner"), "ecnu-max")
        self.assertEqual(
            smoke_test._effective_dialog_model("ecnu-reasoner-lite"), "ecnu-plus"
        )
        for case in cases.values():
            payload = None
            if case.payload_factory and case.case_id not in {
                "chat_thinking_tool_continue",
                "chat_thinking_tool_omit_reasoning",
            }:
                try:
                    payload = case.payload_factory(None)  # type: ignore[arg-type]
                except (AttributeError, smoke_test.CaseUnavailable):
                    payload = None
            self.assertGreaterEqual(
                case.estimated_credits + 1e-9,
                smoke_test._dialog_allowance(case.model, payload),
                case.case_id,
            )

    def test_thinking_tool_cases_have_room_for_reasoning_and_tool_output(self) -> None:
        cases = {case.case_id: case for case in smoke_test.build_cases()}
        first = cases["chat_thinking_tool_first"].payload_factory(None)
        self.assertEqual(first["max_tokens"], 256)

    def test_matrix_contains_high_value_cases(self) -> None:
        cases = smoke_test.build_cases()
        ids = {case.case_id for case in cases}
        expected = {
            "models_valid",
            "models_invalid_token",
            "chat_stream_ecnu_plus",
            "chat_thinking_tool_continue",
            "responses_max_effort_low",
            "embedding_token_ids",
            "embedding_8193_chars",
            "rerank_top_n_over_count",
            "vision_direct_ecnu_plus",
            "structured_output_ecnu_plus",
            "structured_output_ecnu_max",
            "structured_output_json_object_ecnu_plus",
            "structured_output_json_object_ecnu_max",
            "anthropic_max_1m",
            "anthropic_invalid_effort",
            "tts_xiayu_pcm",
            "tts_invalid_voice",
            "image_generation_documented",
        }
        self.assertTrue(expected <= ids, expected - ids)
        self.assertEqual(len(ids), len(cases), "case IDs must be unique")
        for case in cases:
            self.assertTrue(case.endpoint.startswith("https://chat.ecnu.edu.cn/"))

    def test_default_auth_profile_has_no_image_or_tts(self) -> None:
        parser = smoke_test.build_parser()
        args = parser.parse_args([])
        profiles = smoke_test.selected_profiles(args, parser)
        selected = [case.case_id for case in smoke_test.build_cases() if case.profiles & profiles]
        self.assertEqual(profiles, {"auth"})
        self.assertNotIn("image_generation_documented", selected)
        self.assertFalse(any(case_id.startswith("tts_") for case_id in selected))

    def test_billable_plan_prioritizes_pcm_invalid_and_one_image(self) -> None:
        selected = [
            case
            for case in smoke_test.build_cases()
            if "billable" in case.profiles and case.estimated_credits
        ]
        self.assertEqual(sum(case.estimated_credits for case in selected), 55.0)
        self.assertEqual(
            [case.case_id for case in selected[:3]],
            ["tts_xiayu_pcm", "tts_invalid_voice", "image_generation_documented"],
        )
        self.assertTrue(all(case.required for case in selected[:3]))
        self.assertTrue(all(not case.required for case in selected[3:]))
        self.assertEqual(selected[-1].case_id, "tts_extended_voice_sample")

    def test_all_profile_default_budget_at_peak_and_off_peak(self) -> None:
        cases = smoke_test.build_cases()
        for hour, peak in ((1, True), (15, False)):  # Monday 09:00 and 23:00 Beijing
            at = datetime(2026, 12, 28, hour, tzinfo=timezone.utc)
            with self.subTest(peak=peak):
                budget = smoke_test.CreditBudget(limit=smoke_test.DEFAULT_MAX_CREDITS)
                self.assertEqual(budget.limit, 50.0)
                skipped = set()
                for case in cases:
                    allowance = case.estimated_credits * smoke_test.price_multiplier(case, at)
                    if not budget.reserve(allowance):
                        skipped.add(case.case_id)
                self.assertNotIn("tts_xiayu_pcm", skipped)
                self.assertNotIn("tts_invalid_voice", skipped)
                self.assertIn("tts_liwa_mp3", skipped)
                self.assertIn("tts_extended_voice_sample", skipped)
                required = {case.case_id for case in cases if case.required}
                self.assertEqual(skipped & required, {"image_generation_documented"} if peak else set())
                self.assertLessEqual(budget.reserved, budget.limit)

    def test_legacy_flags_map_without_enabling_billable_profile(self) -> None:
        parser = smoke_test.build_parser()
        args = parser.parse_args(["--low-cost", "--anthropic"])
        self.assertEqual(
            smoke_test.selected_profiles(args, parser),
            {"core", "compatibility"},
        )


if __name__ == "__main__":
    unittest.main()
