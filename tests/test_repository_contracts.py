from __future__ import annotations

import base64
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from email import policy
from email.parser import BytesParser
from functools import partial
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import validate_skill  # noqa: E402
import smoke_test  # noqa: E402


class RepositoryValidatorHelpersTest(unittest.TestCase):
    def test_secret_regex_covers_hyphen_and_underscore(self) -> None:
        candidate = "sk-" + ("abc_DEF-123_" * 2)
        self.assertIsNotNone(validate_skill.SECRET_RE.search(candidate))

    def test_bearer_check_allows_placeholders_and_test_values(self) -> None:
        text = "\n".join(
            [
                "Authorization: Bearer <ECNU_API_KEY>",
                '"Authorization": f"Bearer {api_key}"',
                "Authorization: Bearer test-secret-value",
                "Authorization: Bearer invalid-smoke-test-token",
            ]
        )
        self.assertEqual(validate_skill.find_literal_bearers(text), [])

    def test_bearer_check_flags_literal_without_echoing_it(self) -> None:
        text = "Authorization:" + " Bearer live-value-1234567890"
        self.assertEqual(validate_skill.find_literal_bearers(text), [1])

    def test_personal_path_check_is_cross_platform(self) -> None:
        text = "\n".join(
            [
                "/" + "Users/alice/project",
                "/" + "home/alice/project",
                "C:" + "\\Users\\alice\\project",
            ]
        )
        self.assertEqual(validate_skill.find_personal_paths(text), [1, 2, 3])
        placeholders = "/Users/<username>/project\nC:\\Users\\<username>\\project"
        self.assertEqual(validate_skill.find_personal_paths(placeholders), [])

    def test_artifact_policy_uses_dedicated_ignored_directory(self) -> None:
        forbidden = [
            Path(".env"),
            Path(".env.local"),
            Path("voice.mp3"),
            Path("smoke-results.json"),
            Path("smoke-results") / "case.json",
            Path("auth.json"),
            Path("core-2026-08-23.json"),
            Path("compatibility_alias.jsonl"),
        ]
        self.assertTrue(all(validate_skill.is_forbidden_artifact(p) for p in forbidden))
        allowed = [
            Path(".env.example"),
            Path("references/example.json"),
            Path(validate_skill.LIVE_ARTIFACT_DIR) / "voice.mp3",
        ]
        self.assertTrue(all(not validate_skill.is_forbidden_artifact(p) for p in allowed))

    def test_security_scan_covers_all_nonbinary_file_types(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for name in (".env.example", "config.json", "check.sh", "pyproject.toml", "NOTICE"):
                (root / name).write_text("safe text", encoding="utf-8")
            (root / "binary.dat").write_bytes(b"text\x00binary")
            names = {path.name for path in validate_skill.iter_text_files(root)}
        self.assertTrue(
            {".env.example", "config.json", "check.sh", "pyproject.toml", "NOTICE"}
            <= names
        )
        self.assertNotIn("binary.dat", names)

    def test_git_ignore_excludes_only_untracked_secrets(self) -> None:
        # A hook can point Git at the caller's index even with cwd set to the fixture.
        # Give init, add and the validator's real ls-files the same isolated environment.
        git_env = {
            key: value for key, value in os.environ.items()
            if not key.startswith("GIT_") or key.startswith("GIT_CONFIG_")
        }
        with tempfile.TemporaryDirectory() as directory, \
                patch.object(subprocess, "run", partial(subprocess.run, env=git_env)):
            root = Path(directory)
            subprocess.run(["git", "init", "-q"], cwd=root, check=True)
            (root / ".gitignore").write_text(".env*\n", encoding="utf-8")
            for name in (".env", ".env.tracked"):
                (root / name).write_text("TEST_KEY=placeholder\n", encoding="utf-8")
            subprocess.run(["git", "add", "--force", "--", ".env.tracked"], cwd=root, check=True)
            self.assertTrue((root / ".git" / "index").is_file())
            scanned = validate_skill.iter_repository_files(root)
            self.assertNotIn(root / ".env", scanned)
            self.assertIn(root / ".env.tracked", scanned)
            self.assertTrue(validate_skill.is_forbidden_artifact(Path(".env.tracked")))

    def test_broken_links_and_anchors_are_reported(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "a.md").write_text(
                "# Real heading\n[ok](b.md#start-here) [bad](b.md#nope) "
                "[gone](c.md) [self](#real-heading) [web](https://example.test/x)\n",
                encoding="utf-8",
            )
            (root / "b.md").write_text("## Start `here`\n```\n# fenced\n```\n", encoding="utf-8")
            self.assertEqual(
                validate_skill.broken_links(root),
                ["broken anchor in a.md: b.md#nope", "broken link in a.md: c.md"],
            )


class CurrentRepositoryContractsTest(unittest.TestCase):
    @staticmethod
    def _sdk_recipe(title: str) -> str:
        examples = (ROOT / "references/examples.md").read_text(encoding="utf-8")
        section = examples.split(f"## {title}\n", 1)[1].split("\n## ", 1)[0]
        code, = re.findall(r"```python\n(.*?)\n```", section, re.S)
        return code

    def test_sdk_recipes_send_one_post_even_on_redirect_or_server_error(self) -> None:
        import anthropic
        import httpx2
        import openai

        chat = {"choices": [{"finish_reason": "stop", "message": {"role": "assistant", "content": "ok"}}]}
        message = {"type": "message", "role": "assistant", "stop_reason": "end_turn",
                   "content": [{"type": "text", "text": "ok"}], "usage": {"input_tokens": 1, "output_tokens": 1}}
        vectors = {"data": [{"index": i, "embedding": [0.1] * 1024, "object": "embedding"} for i in range(2)]}
        recipes = (
            ("OpenAI SDK", smoke_test.OPENAI_BASE + "/chat/completions", chat, openai.APIStatusError),
            ("Anthropic SDK", smoke_test.ANTHROPIC_MESSAGES_URL, message, anthropic.APIStatusError),
            ("LangChain embeddings", smoke_test.OPENAI_BASE + "/embeddings", vectors, openai.APIStatusError),
        )

        def respond(transport, request):
            seen.append(request)
            headers = {"location": "/redirected"} if status in (307, 308) else {}
            return httpx2.Response(status, json=payload if status == 200 else {}, headers=headers, request=request)

        with (
            patch.object(os, "environ", {**os.environ, "ECNU_API_KEY": "test-key"}),
            patch.object(httpx2.HTTPTransport, "handle_request", respond),
            patch("builtins.print"),
        ):
            for title, url, payload, error in recipes:
                code = self._sdk_recipe(title)
                for status in (200, 307, 308, 500):
                    with self.subTest(title=title, status=status):
                        seen = []
                        namespace = {}
                        if status == 200:
                            exec(code, namespace)
                            if title == "LangChain embeddings":
                                self.assertEqual([len(v) for v in namespace["vectors"]], [1024, 1024])
                            else:
                                self.assertEqual(namespace["text"], "ok")
                        else:
                            with self.assertRaises(error) as raised:
                                exec(code, namespace)
                            self.assertEqual(raised.exception.status_code, status)
                        self.assertEqual([(r.method, str(r.url)) for r in seen], [("POST", url)])
                        request = seen[0]
                        body = json.loads(request.content)
                        self.assertEqual(request.headers["Authorization"], "Bearer test-key")
                        self.assertNotIn("x-api-key", request.headers)
                        if title == "LangChain embeddings":
                            self.assertEqual(body["input"], namespace["texts"])
                            self.assertNotIn("dimensions", body)
                        else:
                            self.assertEqual(body["model"], "ecnu-plus")
                            self.assertNotIn("reasoning_effort", body)

    def test_sdk_recipes_reject_truncated_or_blank_replies(self) -> None:
        import httpx2

        for title, reason, text in (
            ("OpenAI SDK", "length", "partial"), ("OpenAI SDK", "stop", "  "),
            ("Anthropic SDK", "max_tokens", "partial"), ("Anthropic SDK", "end_turn", "  "),
        ):
            body = (
                {"choices": [{"finish_reason": reason, "message": {"role": "assistant", "content": text}}]}
                if title == "OpenAI SDK" else
                {"type": "message", "stop_reason": reason, "content": [{"type": "text", "text": text}]}
            )
            code = self._sdk_recipe(title)
            with (
                self.subTest(title=title, reason=reason),
                patch.object(os, "environ", {**os.environ, "ECNU_API_KEY": "test-key"}),
                patch.object(httpx2.HTTPTransport, "handle_request", return_value=httpx2.Response(200, json=body)) as send,
            ):
                with self.assertRaisesRegex(RuntimeError, "Incomplete|Empty"):
                    exec(code, {})
                self.assertEqual(send.call_count, 1)

    @staticmethod
    def _recipe_response(request, status, body):
        import requests

        response = requests.Response()
        response.request = request
        response.url = request.url
        response.status_code = status
        if status in (307, 308):
            response.headers["Location"] = "/redirected"
        response._content = json.dumps(body).encode()
        return response

    def test_image_edit_recipe_multipart_and_output_validation(self) -> None:
        import requests

        text = (ROOT / "references/examples.md").read_text(encoding="utf-8")
        section = text.split("## Image generation and editing\n", 1)[1].split("\n## ", 1)[0]
        code, = re.findall(r"```python\n(.*?)\n```", section, re.S)
        image_bytes = b"synthetic source image"
        edited_bytes = b"synthetic edited image"
        requests_seen = []
        good = {"data": [{"b64_json": base64.b64encode(edited_bytes).decode()}]}
        cases = [
            (200, good),
            (200, {"err_message": "rejected", "data": [{"revised_prompt": "****"}]}),
            (200, {"data": [{"revised_prompt": "instruction only"}]}),
            (200, {"data": [{"b64_json": "not base64!"}]}),
            (200, {"data": []}),
            (307, good),
            (308, good),
        ]

        def send(request, **kwargs):
            self.assertEqual(len(requests_seen), index, "unexpected second request")
            requests_seen.append(request)
            self.assertEqual(kwargs["timeout"], 120)
            return self._recipe_response(request, status, body)

        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "source.png"
            source.write_bytes(image_bytes)
            # Restoring the whole process environment loses empty Git settings on Windows.
            with patch.object(os, "environ", {**os.environ, "ECNU_API_KEY": "test-key"}), \
                    patch("requests.adapters.HTTPAdapter.send", side_effect=send):
                for index, (status, body) in enumerate(cases):
                    with self.subTest(case=index, status=status):
                        namespace = {"image_path": source, "prompt": "Keep the subject; change the sky"}
                        if index == 0:
                            exec(code, namespace)
                            self.assertEqual(namespace["edited_bytes"], edited_bytes)
                        elif status != 200:
                            with self.assertRaisesRegex(requests.HTTPError, f"HTTP {status}"):
                                exec(code, namespace)
                        else:
                            with self.assertRaises((RuntimeError, ValueError)):
                                exec(code, namespace)
                        self.assertEqual(source.read_bytes(), image_bytes)
                        self.assertEqual(len(requests_seen), index + 1)
                        self.assertTrue(namespace["source"].closed)

                for prompt in ("", " ", "x" * 1025, None):
                    with self.subTest(prompt_length=len(prompt) if prompt else 0):
                        with self.assertRaises(ValueError):
                            exec(code, {"image_path": source, "prompt": prompt})
                self.assertEqual(len(requests_seen), len(cases))

        request = requests_seen[0]
        self.assertEqual(request.method, "POST")
        self.assertEqual(request.url, "https://chat.ecnu.edu.cn/open/api/v1/images/edits")
        self.assertEqual(request.headers["Authorization"], "Bearer test-key")
        multipart = BytesParser(policy=policy.default).parsebytes(
            ("Content-Type: " + request.headers["Content-Type"] + "\r\n\r\n").encode()
            + request.body
        )
        fields = {part.get_param("name", header="content-disposition"): part
                  for part in multipart.iter_parts()}
        self.assertEqual(set(fields), {"model", "prompt", "response_format", "image"})
        self.assertEqual(fields["model"].get_payload(decode=True), b"ecnu-image")
        self.assertEqual(fields["prompt"].get_payload(decode=True), b"Keep the subject; change the sky")
        self.assertEqual(fields["response_format"].get_payload(decode=True), b"b64_json")
        self.assertEqual(fields["image"].get_payload(decode=True), image_bytes)

    def test_decision_recipe_posts_systemone_and_validates_answers(self) -> None:
        text = (ROOT / "references/examples.md").read_text(encoding="utf-8")
        section = text.split("## Structured decision\n", 1)[1].split("\n## ", 1)[0]
        code, = re.findall(r"```python\n(.*?)\n```", section, re.S)
        example, = re.findall(r"```json\n(.*?)\n```", section, re.S)
        questions = json.loads(example)["questions"]
        good = {
            "topic": {"type": "choice", "choice": "math", "probabilities": {"math": 0.7, "physics": 0.3}, "confidence": 0.7},
            "complete": {"type": "noul", "noul": 0.6, "probabilities": {"yes": 0.6, "no": 0.4}, "confidence": 0.6},
            "quality": {"type": "score", "score": 1.5, "probabilities": {"0": 0.1, "1": 0.3, "2": 0.6}, "confidence": 0.6},
        }
        cases = [
            (200, {"answers": good}),
            (200, {"answers": {"topic": good["topic"]}}),
            (200, {"answers": {**good, "topic": {**good["topic"], "probabilities": {"math": 0.7, "physics": 0.7}}}}),
            (200, {"answers": {**good, "complete": {**good["complete"], "type": "bool"}}}),
            (200, {"answers": {**good, "quality": "2"}}),
            (200, {"answers": {**good, "topic": {**good["topic"], "confidence": 0.3}}}),
            (200, {"answers": {**good, "topic": {**good["topic"], "probabilities": {"math": True, "physics": False}, "confidence": 1.0}}}),
            (200, {"answers": {**good, "topic": {**good["topic"], "probabilities": {"math": 1.0, "physics": 0.0}, "confidence": True}}}),
            (422, {"detail": [{"msg": "state must not be null"}]}),
            (400, {"error": {"message": "context overflow"}}),
            (307, {"answers": good}),
            (308, {"answers": good}),
        ]
        sent = []

        def send(request, **kwargs):
            self.assertEqual(len(sent), index, "unexpected second request")
            sent.append(request)
            self.assertEqual(kwargs["timeout"], 190)
            return self._recipe_response(request, status, body)

        with patch.object(os, "environ", {**os.environ, "ECNU_API_KEY": "test-key"}), \
                patch("requests.adapters.HTTPAdapter.send", side_effect=send):
            for index, (status, body) in enumerate(cases):
                with self.subTest(case=index, status=status):
                    namespace = {"state": "Submitted answer: 3", "questions": questions}
                    if index == 0:
                        exec(code, namespace)
                    elif status != 200:
                        with self.assertRaisesRegex(RuntimeError, f"HTTP {status}"):
                            exec(code, namespace)
                    else:
                        with self.assertRaises(RuntimeError):
                            exec(code, namespace)
            for state, invalid in (("x", {}), ("x", {str(i): {} for i in range(65)}), (None, questions)):
                with self.assertRaises(ValueError):
                    exec(code, {"state": state, "questions": invalid})
        self.assertEqual(len(sent), len(cases))
        request = sent[0]
        self.assertEqual(request.url, "https://chat.ecnu.edu.cn/open/api/v1/systemone")
        self.assertEqual(request.headers["Authorization"], "Bearer test-key")
        self.assertEqual(json.loads(request.body), {
            "model": "ecnu-decision", "state": "Submitted answer: 3", "questions": questions,
        })

    def test_engineering_failure_classifier_follows_side_effects(self) -> None:
        limit = 3
        classify = partial(smoke_test.classify_failure, retry_limit=limit)
        cases = [
            (("/chat/completions", None, b"", True), "stop"),
            (("/images/generations", 502, b"Bad Gateway"), "stop"),
            (("/embeddings", None, b"", True), "retry"),
            (("/systemone", 504, b'{"detail": "timeout"}'), "retry"),
            (("/chat/completions", 429, b'{"detail": "busy"}'), "retry"),
            (("/chat/completions", 401, '{"detail": "x"}'), "check-account"),
            (("/chat/completions", 404, b'{"detail":{"type":"model_not_found"}}'), "fix-request"),
            (("/chat/completions", 422, b'{"detail":{"type":"invalid_reasoning_effort"}}'), "fix-request"),
            (("/chat/completions", 422, b'{"detail": []}'), "fix-request"),
            (("/audio/speech", 400, b"bad"), "fix-request"),
        ]
        for args, expected in cases:
            with self.subTest(args=args[:2]):
                self.assertEqual(classify(*args)[0], expected)
        action, summary = classify("/chat/completions", 500, b"Internal Server Error")
        self.assertEqual(action, "stop")
        self.assertIn("plain-text", summary)
        self.assertNotIn("plain-text", classify("/rerank", 500, b'{"error": {}}')[1])
        self.assertLessEqual(len(classify("/rerank", 400, b"x" * 1000)[1]), 220)
        self.assertNotIn("private", classify("/rerank", 500, "private error")[1])
        self.assertEqual(classify("/chat/completions", 429, b"", attempt=limit - 1)[0], "retry")
        action, summary = classify("/chat/completions", 429, b"", attempt=limit)
        self.assertEqual(action, "check-account")
        self.assertIn("quota", summary)
        self.assertEqual(classify("/embeddings", 503, b"", attempt=limit)[0], "stop")

    def test_multimodal_recipe_preserves_image_objects(self) -> None:
        import requests

        text = (ROOT / "references/examples.md").read_text(encoding="utf-8")
        section = text.split("## Multimodal retrieval\n", 1)[1].split("\n## ", 1)[0]
        code, = re.findall(r"```python\n(.*?)\n```", section, re.S)
        data_url = "data:image/png;base64," + base64.b64encode(b"synthetic image").decode()
        namespace = {"image_data_url": data_url}
        exec(code, namespace)
        for name, endpoint, model in (
            ("embedding_payload", "/embeddings", "ecnu-embedding-vl"),
            ("rerank_payload", "/rerank", "ecnu-rerank-vl"),
        ):
            with self.subTest(endpoint=endpoint):
                request = requests.Request(
                    "POST", "https://example.test" + endpoint, json=namespace[name],
                ).prepare()
                body = json.loads(request.body)
                self.assertEqual(body["model"], model)
                items = body["input"] if name == "embedding_payload" else body["documents"]
                self.assertEqual(items[0], {"text": "A red flower beside a green leaf", "image": data_url})
                self.assertIsInstance(items[1], str)
                if name == "embedding_payload":
                    self.assertEqual(body["dimensions"], 1024)
                    self.assertEqual(body["encoding_format"], "float")
                else:
                    self.assertFalse(body["return_documents"])
                    self.assertEqual(body["top_n"], len(items))

    def test_documentation_can_quote_embedding_dimensions(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "ecnu-api"
            for source in validate_skill.iter_repository_files(ROOT):
                target = root / source.relative_to(ROOT)
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(source, target)
            examples = root / "references/examples.md"
            examples.write_text(
                examples.read_text(encoding="utf-8")
                + "\nThe official example uses `dimensions=1024`; acceptance is unverified.\n"
                + "Do not send `dimensions=1024` in this recipe.\n",
                encoding="utf-8",
            )
            self.assertEqual(validate_skill.collect_errors(root), [])

    def test_openai_tool_recipe_preserves_returned_fields(self) -> None:
        import httpx2
        from openai import OpenAI

        text = (ROOT / "references/examples.md").read_text(encoding="utf-8")
        section = text.split("## Thinking and tool history\n", 1)[1].split("\n## ", 1)[0]
        history_code, sdk_code = re.findall(r"```python\n(.*?)\n```", section, re.S)
        for extension in ({"reasoning_content": "synthetic"}, {"reasoning": {"value": "synthetic"}}, {}):
            with self.subTest(fields=list(extension)):
                original = {
                    "role": "assistant", "content": None,
                    "tool_calls": [{
                        "id": "call_test", "type": "function",
                        "function": {"name": "echo", "arguments": '{"text":"ping"}'},
                    }],
                    **extension,
                }
                requests = []

                def respond(request):
                    requests.append(json.loads(request.content))
                    return httpx2.Response(200, json={
                        "id": "test-completion", "object": "chat.completion", "created": 0,
                        "model": "ecnu-max", "choices": [{
                            "index": 0,
                            "finish_reason": "tool_calls" if len(requests) == 1 else "stop",
                            "message": original if len(requests) == 1 else {
                                "role": "assistant", "content": "ping",
                            },
                        }],
                    })

                with OpenAI(
                    api_key="test-key", base_url="https://example.test/v1",
                    http_client=httpx2.Client(transport=httpx2.MockTransport(respond)),
                    max_retries=0,
                ) as client:
                    messages = [{"role": "user", "content": "Echo ping"}]
                    response = client.chat.completions.create(model="ecnu-max", messages=messages)
                    namespace = {"response": response, "messages": messages,
                                 "tool_results": [("call_test", "ping")]}
                    exec(sdk_code, namespace)
                    exec(history_code, namespace)
                    response = client.chat.completions.create(model="ecnu-max", messages=messages)
                    messages.append(response.choices[0].message.model_dump(mode="json", exclude_unset=True))
                    messages.append({"role": "user", "content": "What was the tool result?"})
                    client.chat.completions.create(model="ecnu-max", messages=messages)

                self.assertEqual(namespace["assistant_message"], original)
                for request in requests[1:]:
                    self.assertEqual(request["messages"][1], original)
                    self.assertEqual(request["messages"][2], {
                        "role": "tool", "tool_call_id": "call_test", "content": "ping",
                    })

    def test_agents_repository_guide_contract(self) -> None:
        text = (ROOT / "AGENTS.md").read_text(encoding="utf-8")
        self.assertEqual(validate_skill.validate_agents_text(text), [])

    def test_observed_rows_name_existing_runner_cases(self) -> None:
        import smoke_test

        text = (ROOT / "references/troubleshooting.md").read_text(encoding="utf-8")
        text = text.split("## Start from the symptom\n", 1)[1].split("\n## ", 1)[0]
        rows =[line for line in text.splitlines() if line.startswith("| ") and "---" not in line][1:]
        known = {case.case_id for case in smoke_test.build_cases()}
        self.assertTrue(rows)
        for row in rows:
            evidence = row.rstrip(" |").rsplit("|", 1)[1]
            with self.subTest(evidence=evidence.strip()):
                self.assertRegex(evidence, r"docs|\d{4}-\d{2}-\d{2}")
                if re.search(r"\d{4}-\d{2}-\d{2}", evidence):
                    cases = re.findall(r"`([a-z0-9_]+)`", evidence)
                    self.assertTrue(cases, "an observed row must name a runner case")
                    self.assertLessEqual(set(cases), known)

    def test_live_artifact_directory_is_ignored(self) -> None:
        text = (ROOT / ".gitignore").read_text(encoding="utf-8")
        self.assertEqual(validate_skill.validate_gitignore_text(text), [])


if __name__ == "__main__":
    unittest.main()
