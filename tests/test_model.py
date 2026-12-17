import io
import json
from email.message import Message
from socket import timeout as SocketTimeout
from types import SimpleNamespace
from unittest.mock import patch
from urllib.error import HTTPError, URLError

from agent.model import GeminiAdapter, ModelError, ModelRateLimitError, ModelTimeoutError, ToolReply
from agent.tools import TOOL_SPECS
from tests import OfflineTestCase


ENV = {"GEMINI_API_KEY": "unit-test-placeholder", "GEMINI_MODEL": "gemini-test"}


def response(*parts, usage=None):
    return {
        "candidates": [{"content": {"role": "model", "parts": parts}, "finishReason": "STOP"}],
        "usageMetadata": usage or {},
    }


def stream(payload):
    return io.BytesIO(json.dumps(payload).encode())


class GeminiAdapterTests(OfflineTestCase):
    def setUp(self):
        super().setUp()
        self.settings = ENV.copy()
        environment = patch("agent.model.os", SimpleNamespace(environ=self.settings))
        environment.start()
        self.addCleanup(environment.stop)

    def test_round_trip_preserves_calls_replies_and_tokens(self):
        proposed = response(
            {"thought": True, "text": "thinking summary"},
            {"functionCall": {"id": "provider-id", "name": "get_logs", "args": {"service": "proxy"}},
             "thoughtSignature": "opaque-signature"},
            {"functionCall": {"name": "get_logs", "args": {"service": "api"}}},
            usage={"promptTokenCount": 10, "candidatesTokenCount": 4, "totalTokenCount": 19, "thoughtsTokenCount": 5},
        )
        completed = response({"text": "Evidence reviewed"}, usage={"totalTokenCount": 41})
        observations = [
            {"ok": True, "data": {"logs": "proxy observation"}, "error": None, "truncated": False},
            {"ok": False, "data": {}, "error": "logs unavailable", "truncated": False},
        ]
        with patch("agent.model.urlopen", side_effect=(stream(proposed), stream(completed))) as http:
            adapter = GeminiAdapter(timeout=7)
            first = adapter.start("Inspect the demo", TOOL_SPECS)
            same_name_replies = [ToolReply(call.id, result) for call, result in zip(first.calls, observations)]
            second = adapter.resume(first, list(reversed(same_name_replies)))

        self.assertEqual(first.text, "")
        self.assertEqual(first.usage.input_tokens, 10)
        self.assertEqual(first.usage.output_tokens, 4)
        self.assertEqual(first.usage.total_tokens, 19)
        self.assertEqual(first.usage.thinking_tokens, 5)
        self.assertEqual(second.text, "Evidence reviewed")
        self.assertEqual(second.usage.total_tokens, 41)
        self.assertEqual(second.calls, ())
        first_http, second_http = http.call_args_list
        initial_request = first_http.args[0]
        self.assertEqual(first_http.kwargs, {"timeout": 7})
        self.assertEqual(initial_request.get_header("X-goog-api-key"), ENV["GEMINI_API_KEY"])
        self.assertTrue(initial_request.full_url.endswith("/gemini-test:generateContent"))
        self.assertNotIn(ENV["GEMINI_API_KEY"], initial_request.full_url)
        self.assertNotIn(ENV["GEMINI_API_KEY"].encode(), initial_request.data)
        self.assertNotIn(ENV["GEMINI_API_KEY"], repr(first))
        next_payload = json.loads(second_http.args[0].data)
        self.assertEqual(next_payload["contents"][1], json.loads(json.dumps(proposed["candidates"][0]["content"])))
        parts = next_payload["contents"][-1]["parts"]
        self.assertEqual(parts, [
            {"functionResponse": {"name": "get_logs", "response": observations[0], "id": "provider-id"}},
            {"functionResponse": {"name": "get_logs", "response": observations[1]}},
        ])
        declarations = next_payload["tools"][0]["functionDeclarations"]
        self.assertEqual({item["name"] for item in declarations}, {item["name"] for item in TOOL_SPECS})

    def test_bad_reply_is_rejected_before_http(self):
        proposed = response({"functionCall": {"name": "get_metrics", "args": {}}})
        with patch("agent.model.urlopen", return_value=stream(proposed)) as http:
            adapter = GeminiAdapter()
            first = adapter.start("Inspect the demo", TOOL_SPECS)
            with self.assertRaisesRegex(ModelError, "exactly one reply"):
                adapter.resume(first, [])
            self.assertEqual(http.call_count, 1)

    def test_rate_limit_reports_retry_after_without_the_response_body(self):
        headers = Message()
        headers["Retry-After"] = "17"
        denied = HTTPError("https://example.invalid", 429, "Too Many Requests", headers,
                           io.BytesIO(ENV["GEMINI_API_KEY"].encode()))
        with patch("agent.model.urlopen", side_effect=denied):
            with self.assertRaisesRegex(ModelRateLimitError, "HTTP 429.*17 seconds") as caught:
                GeminiAdapter().start("Inspect the demo", TOOL_SPECS)
        self.assertNotIn(ENV["GEMINI_API_KEY"], str(caught.exception))

    def test_timeout_is_reported(self):
        for error in (SocketTimeout(), URLError(SocketTimeout())):
            with self.subTest(error=error), patch("agent.model.urlopen", side_effect=error):
                with self.assertRaisesRegex(ModelTimeoutError, "timed out after 2 seconds"):
                    GeminiAdapter(timeout=2).start("Inspect the demo", TOOL_SPECS)

    def test_environment_settings_are_required(self):
        self.settings.clear()
        with self.assertRaisesRegex(ModelError, "GEMINI_API_KEY"):
            GeminiAdapter()
        self.settings["GEMINI_API_KEY"] = ENV["GEMINI_API_KEY"]
        with self.assertRaisesRegex(ModelError, "GEMINI_MODEL"):
            GeminiAdapter()

    def test_opaque_fake_keys_are_sent_only_in_the_header(self):
        for fake_key in ("AQ." + "sample" * 8 + "xx", "+/=", "fake-\N{SNOWMAN}"):
            self.settings["GEMINI_API_KEY"] = fake_key
            with self.subTest(fake_key=fake_key), patch("agent.model.urlopen", return_value=stream(
                response({"text": "Mock reply"})
            )) as http:
                GeminiAdapter().start("Inspect the demo", TOOL_SPECS)
            request = http.call_args.args[0]
            header = request.get_header("X-goog-api-key")
            if isinstance(header, bytes):
                header = header.decode("utf-8")
            self.assertEqual(header, fake_key)
            self.assertNotIn(fake_key, request.full_url)
            self.assertNotIn(fake_key.encode("utf-8"), request.data)

    def test_empty_keys_and_keys_with_whitespace_or_controls_are_rejected(self):
        for fake_key in ("", " fake", "fake ", "fake key", "fake\tkey", "fake\r\nkey",
                         "fake\x00key", "fake\x7fkey", "fake\x90key", "fake\u00a0key"):
            self.settings["GEMINI_API_KEY"] = fake_key
            with self.subTest(fake_key=fake_key), patch("agent.model.urlopen") as http:
                with self.assertRaisesRegex(ModelError, "GEMINI_API_KEY") as caught:
                    GeminiAdapter().start("Inspect the demo", TOOL_SPECS)
                http.assert_not_called()
                if fake_key:
                    self.assertNotIn(fake_key, str(caught.exception))

    def test_request_errors_do_not_echo_the_fake_key(self):
        fake_key = "AQ.fake-key-sentinel"
        self.settings["GEMINI_API_KEY"] = fake_key
        errors = (
            HTTPError("https://example.invalid", 401, fake_key, Message(), io.BytesIO(fake_key.encode())),
            URLError(fake_key),
            ValueError(fake_key),
        )
        for error in errors:
            with self.subTest(error_type=type(error).__name__), patch("agent.model.urlopen", side_effect=error):
                with self.assertRaises(ModelError) as caught:
                    GeminiAdapter().start("Inspect the demo", TOOL_SPECS)
                self.assertNotIn(fake_key, str(caught.exception))
                self.assertTrue(caught.exception.__suppress_context__)

    def test_rate_limit_does_not_echo_a_key_in_retry_after(self):
        fake_key = "1234567"
        self.settings["GEMINI_API_KEY"] = fake_key
        headers = Message()
        headers["Retry-After"] = fake_key
        denied = HTTPError("https://example.invalid", 429, "Too Many Requests", headers, io.BytesIO())
        with patch("agent.model.urlopen", side_effect=denied):
            with self.assertRaises(ModelRateLimitError) as caught:
                GeminiAdapter().start("Inspect the demo", TOOL_SPECS)
        self.assertNotIn(fake_key, str(caught.exception))
        self.assertIsNone(caught.exception.retry_after)
