"""A Gemini tool-calling adapter that makes one request per model turn."""

import json
import os
import re
import sys
import unicodedata
import uuid
from dataclasses import dataclass, field
from email.utils import parsedate_to_datetime
from http.client import HTTPException
from socket import timeout as SocketTimeout
from typing import Optional, Protocol, Sequence, Tuple
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from .tools import ToolResult, ToolSpec


MAX_RESPONSE_BYTES = 1024 * 1024
DEFAULT_REQUEST_TIMEOUT = 30


class ModelError(Exception):
    """A model configuration, request, or protocol error."""


class ModelTimeoutError(ModelError):
    """The request timed out."""


class ModelRateLimitError(ModelError):
    """Gemini returned HTTP 429."""

    def __init__(self, retry_after: Optional[str]):
        self.retry_after = retry_after
        message = "Gemini rate limit reached (HTTP 429)"
        if retry_after is not None:
            message += f". Retry-After: {retry_after}"
        super().__init__(message)


@dataclass(frozen=True)
class TokenUsage:
    input_tokens: Optional[int]
    output_tokens: Optional[int]
    total_tokens: Optional[int]
    cached_input_tokens: Optional[int]
    thinking_tokens: Optional[int]


@dataclass(frozen=True)
class ToolCall:
    id: str
    name: str
    arguments: dict
    _provider_id: Optional[str] = field(default=None, repr=False)


@dataclass(frozen=True)
class ToolReply:
    call_id: str
    result: ToolResult


@dataclass(frozen=True)
class ModelTurn:
    text: str
    calls: Tuple[ToolCall, ...]
    usage: TokenUsage
    finish_reason: Optional[str]
    _history: Tuple[dict, ...] = field(repr=False)
    _declarations: Tuple[dict, ...] = field(repr=False)


class ModelAdapter(Protocol):
    def start(self, prompt: str, tool_specs: Sequence[ToolSpec]) -> ModelTurn:
        ...

    def resume(self, turn: ModelTurn, replies: Sequence[ToolReply]) -> ModelTurn:
        ...


def _retry_after(value: Optional[str]) -> Optional[str]:
    if value and re.fullmatch(r"[0-9]{1,10}", value):
        return f"{value} seconds"
    if value:
        try:
            return parsedate_to_datetime(value).isoformat()
        except (TypeError, ValueError, OverflowError):
            pass
    return None


def _usage(metadata: dict) -> TokenUsage:
    def count(key):
        value = metadata.get(key)
        return value if type(value) is int and value >= 0 else None

    return TokenUsage(
        input_tokens=count("promptTokenCount"), output_tokens=count("candidatesTokenCount"),
        total_tokens=count("totalTokenCount"), cached_input_tokens=count("cachedContentTokenCount"),
        thinking_tokens=count("thoughtsTokenCount"),
    )


class GeminiAdapter:
    def __init__(self, *, timeout: float = DEFAULT_REQUEST_TIMEOUT):
        self._api_key = os.environ.get("GEMINI_API_KEY", "")
        model = os.environ.get("GEMINI_MODEL", "").strip().removeprefix("models/")
        if not self._api_key:
            raise ModelError("Set GEMINI_API_KEY before creating the Gemini adapter")
        if any(char.isspace() or unicodedata.category(char) == "Cc" for char in self._api_key):
            raise ModelError("GEMINI_API_KEY must not contain whitespace or control characters")
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*", model):
            raise ModelError("Set GEMINI_MODEL to a Gemini model ID")
        self._url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
        self._timeout = timeout

    def start(self, prompt: str, tool_specs: Sequence[ToolSpec]) -> ModelTurn:
        """Start a new conversation and return the model's first turn."""
        declarations = []
        for spec in tool_specs:
            declaration = {"name": spec["name"], "description": spec["description"]}
            if spec["parameters"].get("properties"):
                declaration["parametersJsonSchema"] = spec["parameters"]
            declarations.append(declaration)
        return self._generate(({"role": "user", "parts": [{"text": prompt}]},), tuple(declarations))

    def resume(self, turn: ModelTurn, replies: Sequence[ToolReply]) -> ModelTurn:
        """Send one tool result per call and request the next turn."""
        results = {reply.call_id: reply.result for reply in replies}
        if not turn.calls or len(results) != len(replies) or results.keys() != {call.id for call in turn.calls}:
            raise ModelError("Provide exactly one reply for every call in this turn")
        parts = []
        for call in turn.calls:
            result = {"name": call.name, "response": results[call.id]}
            if call._provider_id is not None:
                result["id"] = call._provider_id
            parts.append({"functionResponse": result})
        return self._generate((*turn._history, {"role": "user", "parts": parts}), turn._declarations)

    def _generate(self, history: Tuple[dict, ...], declarations: Tuple[dict, ...]) -> ModelTurn:
        payload = {"contents": history}
        if declarations:
            payload["tools"] = [{"functionDeclarations": declarations}]
        request = Request(self._url, data=json.dumps(payload).encode(), headers={"Content-Type": "application/json"})
        # Send non-ASCII values as bytes so http.client does not impose Latin-1 encoding.
        key = self._api_key if self._api_key.isascii() else self._api_key.encode("utf-8", errors="surrogatepass")
        request.add_unredirected_header("x-goog-api-key", key)
        try:
            with urlopen(request, timeout=self._timeout) as response:
                body = response.read(MAX_RESPONSE_BYTES + 1)
        except HTTPError as exc:
            with exc:
                if exc.code == 429:
                    retry_after = _retry_after(exc.headers.get("Retry-After")) if exc.headers else None
                    if retry_after and self._api_key in retry_after:
                        retry_after = None
                    raise ModelRateLimitError(retry_after) from None
                raise ModelError(f"Gemini request failed (HTTP {exc.code})") from None
        except (TimeoutError, SocketTimeout, URLError) as exc:
            reason = exc.reason if isinstance(exc, URLError) else exc
            if isinstance(reason, (TimeoutError, SocketTimeout)):
                raise ModelTimeoutError(f"Gemini request timed out after {self._timeout:g} seconds") from None
            raise ModelError("Could not reach the Gemini API") from None
        except (OSError, HTTPException, ValueError):
            raise ModelError("Could not read the Gemini API response") from None

        if len(body) > MAX_RESPONSE_BYTES:
            raise ModelError("Gemini response exceeded the size limit")
        try:
            return _parse_turn(json.loads(body), history, declarations)
        except (ValueError, KeyError, TypeError, AttributeError):
            raise ModelError("Gemini returned an invalid response") from None


def _parse_turn(response, history, declarations) -> ModelTurn:
    candidates = response.get("candidates") or []
    if not candidates:
        raise ModelError("Gemini returned no candidate")
    candidate = candidates[0]
    content = candidate.get("content") or {}
    parts = content.get("parts") or []
    calls = []
    text = []
    for part in parts:
        if "functionCall" in part:
            call = part["functionCall"]
            name = call["name"]
            arguments = call.get("args", {})
            provider_id = call.get("id")
            if not isinstance(name, str) or not isinstance(arguments, dict):
                raise ModelError("Gemini returned a malformed tool call")
            if provider_id is not None and not isinstance(provider_id, str):
                raise ModelError("Gemini returned an invalid tool call ID")
            calls.append(ToolCall(provider_id or uuid.uuid4().hex, name, arguments, provider_id or None))
        elif "text" in part and not part.get("thought"):
            text.append(part["text"])

    if len({call.id for call in calls}) != len(calls):
        raise ModelError("Gemini returned duplicate tool call IDs")
    if not calls and not text:
        raise ModelError("Gemini returned no text or tool calls")
    return ModelTurn(
        "".join(text), tuple(calls), _usage(response.get("usageMetadata") or {}), candidate.get("finishReason"),
        (*history, content), declarations,
    )


def _smoke_test() -> int:
    """Check the real Gemini tool-call round trip with a synthetic tool result."""
    spec: ToolSpec = {
        "name": "read_smoke_value", "description": "Read the fixed value for the smoke test",
        "parameters": {"type": "object", "properties": {}, "additionalProperties": False},
    }
    try:
        adapter = GeminiAdapter()
        turn = adapter.start("Call read_smoke_value once, then return its value as plain text.", [spec])
        print(f"First turn usage: {turn.usage}")
        if len(turn.calls) != 1 or turn.calls[0].name != spec["name"] or turn.calls[0].arguments:
            raise ModelError("Smoke test expected one read_smoke_value call with no arguments")
        result: ToolResult = {"ok": True, "data": {"value": "opspilot-smoke"}, "error": None, "truncated": False}
        completed = adapter.resume(turn, [ToolReply(turn.calls[0].id, result)])
        print(f"Second turn usage: {completed.usage}")
        if completed.calls or "opspilot-smoke" not in completed.text:
            raise ModelError("Gemini did not return the smoke test value")
    except ModelError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    print("Gemini tool call and reply passed")
    return 0


if __name__ == "__main__":
    raise SystemExit(_smoke_test())
