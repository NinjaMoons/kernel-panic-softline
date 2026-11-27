"""Stateless native Responses transport. The caller owns authorization, budget and tools."""

from copy import deepcopy
from dataclasses import dataclass, field
import json
import math
import re

import httpx

from backend.metrics import Usage


_URL = "https://api.openai.com/v1/responses"
_NAME = re.compile(r"[a-zA-Z0-9_-]{1,64}")


class ResponsesError(RuntimeError):
    """Safe error category. Never include provider bodies, prompts or request headers."""

    def __init__(self, kind: str, request_id: str | None = None, usage: Usage | None = None, *, phase=None):
        super().__init__(kind)
        self.kind = kind
        self.request_id = request_id
        self.usage = usage
        self.phase = phase


def transport_error(exc: httpx.RequestError) -> ResponsesError:
    """Keep network stage for diagnosis without storing error text, URLs or headers."""
    stages = ((httpx.ConnectTimeout, "connect_timeout"), (httpx.ReadTimeout, "read_timeout"),
              (httpx.WriteTimeout, "write_timeout"), (httpx.PoolTimeout, "pool_timeout"),
              (httpx.RemoteProtocolError, "remote_protocol"), (httpx.ProxyError, "proxy"),
              (httpx.ConnectError, "connect"), (httpx.ReadError, "read"), (httpx.WriteError, "write"))
    stage = next((name for cls, name in stages if isinstance(exc, cls)), "network")
    return ResponsesError("timeout" if isinstance(exc, httpx.TimeoutException) else "transport", phase=stage)


def _schema(node: dict):
    if not isinstance(node, dict):
        raise ValueError("invalid_schema")
    types = node.get("type")
    if types == "object" or (isinstance(types, list) and "object" in types) or "properties" in node:
        properties = node.get("properties")
        required = node.get("required")
        if (not isinstance(properties, dict) or node.get("additionalProperties") is not False
                or not isinstance(required, list) or not all(isinstance(key, str) for key in required)
                or sorted(required) != sorted(properties)):
            raise ValueError("object_schema_must_be_strict")
        for child in properties.values():
            _schema(child)
    for child in node.get("$defs", {}).values():
        _schema(child)
    for key in ("anyOf", "oneOf", "allOf", "prefixItems"):
        for child in node.get(key, []):
            _schema(child)
    if "items" in node:
        _schema(node["items"])


def function_tool(name: str, description: str, parameters: dict) -> dict:
    """Build a flattened native tool; reject ambiguous optional-object contracts."""
    if not _NAME.fullmatch(name) or not isinstance(description, str) or parameters.get("type") != "object":
        raise ValueError("invalid_function_tool")
    _schema(parameters)
    return {"type": "function", "name": name, "description": description,
            "parameters": parameters, "strict": True}


@dataclass(frozen=True)
class NativeCall:
    call_id: str
    name: str
    arguments: str = field(repr=False)


@dataclass(frozen=True)
class ResponseTurn:
    status: str
    reason: str | None
    text: str = field(repr=False)
    calls: tuple[NativeCall, ...]
    usage: Usage | None
    request_id: str | None
    response_id: str | None
    continuation: tuple[dict, ...] = field(repr=False)
    reasoning_tokens: int | None = None
    cached_input_tokens: int | None = None

    def next_input(self, input_items: list[dict], observations: dict) -> list[dict]:
        """Associate one already-authorized server observation with each native call."""
        if self.status != "completed" or not self.calls:
            raise ValueError("no_completed_calls")
        if set(observations) != {call.call_id for call in self.calls}:
            raise ValueError("unmatched_call_id")
        outputs = []
        for call in self.calls:
            value = observations[call.call_id]
            output = value if isinstance(value, str) else json.dumps(
                value, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
            outputs.append({"type": "function_call_output", "call_id": call.call_id, "output": output})
        return [*input_items, *deepcopy(self.continuation), *outputs]


def _identifier(value):
    return value if isinstance(value, str) and re.fullmatch(r"[A-Za-z0-9_.:-]{1,180}", value) else None


def _http_failure(response, payload):
    error = payload.get("error") if isinstance(payload, dict) else None
    code = error.get("code") if isinstance(error, dict) else None
    status = response.status_code
    if code in ("insufficient_quota", "billing_hard_limit_reached", "billing_not_active"):
        return "insufficient_credits"
    if code == "model_not_found":
        return "model_not_found"
    return {400: "schema_error", 401: "invalid_key", 403: "permission_denied", 404: "not_found",
            408: "timeout", 422: "schema_error", 429: "rate_limit"}.get(status, "provider_http_error")


def _parse_turn(payload, request_id):
    if not isinstance(payload, dict):
        raise ResponsesError("invalid_response", request_id)
    status = payload.get("status")
    raw_usage = payload.get("usage")
    usage = Usage.from_response(raw_usage)
    response_id = _identifier(payload.get("id"))

    def detail(group, field_name, ceiling):
        counts = raw_usage.get(group) if isinstance(raw_usage, dict) else None
        value = counts.get(field_name) if isinstance(counts, dict) else None
        return value if type(value) is int and 0 <= value <= ceiling else None

    def turn(status, reason, text="", calls=(), continuation=()):
        return ResponseTurn(status, reason, text, calls, usage, request_id, response_id, continuation,
                            detail("output_tokens_details", "reasoning_tokens", usage.completion_tokens) if usage else None,
                            detail("input_tokens_details", "cached_tokens", usage.prompt_tokens) if usage else None)
    if status != "completed":
        if status not in ("incomplete", "failed", "cancelled", "queued", "in_progress"):
            raise ResponsesError("invalid_response", request_id, usage)
        details = payload.get("incomplete_details")
        reason = details.get("reason") if isinstance(details, dict) else None
        if reason not in ("max_output_tokens", "content_filter"):
            reason = status
        # A truncated response can contain a plausible partial call. Never execute it.
        return turn(status, reason)

    items = payload.get("output")
    if not isinstance(items, list) or not all(isinstance(item, dict) for item in items):
        raise ResponsesError("invalid_response", request_id, usage)
    calls = []
    texts = []
    for item in items:
        if item.get("type") == "function_call":
            call_id, name, arguments = item.get("call_id"), item.get("name"), item.get("arguments")
            if (not isinstance(call_id, str) or not call_id or not isinstance(name, str)
                    or not _NAME.fullmatch(name) or not isinstance(arguments, str)
                    or item.get("status", "completed") != "completed" or calls):
                raise ResponsesError("invalid_tool_call", request_id, usage)
            calls.append(NativeCall(call_id, name, arguments))
        elif item.get("type") == "message":
            content = item.get("content")
            if not isinstance(content, list) or not all(isinstance(part, dict) for part in content):
                raise ResponsesError("invalid_response", request_id, usage)
            if any(part.get("type") == "refusal" for part in content):
                return turn("refused", "refusal")
            for part in content:
                if part.get("type") == "output_text" and isinstance(part.get("text"), str):
                    texts.append(part["text"])
    if not calls and not any(texts):
        raise ResponsesError("empty_response", request_id, usage)
    return turn(status, None, "".join(texts), tuple(calls), tuple(items))


class OpenAIResponses:
    profile = "api"

    def __init__(self, key: str, model: str, *, effort: str = "medium", max_output_tokens: int = 2048,
                 timeout: float = 45, transport: httpx.BaseTransport | None = None):
        if not key or not model or effort not in ("low", "medium", "high"):
            raise ValueError("invalid_responses_profile")
        if (type(max_output_tokens) is not int or max_output_tokens < 16
                or not math.isfinite(timeout) or timeout <= 0):
            raise ValueError("invalid_responses_limits")
        self._key = key
        self.model = model
        self.effort = effort
        self.max_output_tokens = max_output_tokens
        self.timeout = timeout
        self._transport = transport

    def build_request(self, instructions: str, input_items: list[dict], tools: list[dict], *,
                      tool_choice="auto", text_format: dict | None = None) -> dict:
        """The returned body is the exact value to cost and authorize before step()."""
        names = set()
        for tool in tools:
            if tool.get("type") != "function" or tool.get("strict") is not True or tool.get("name") in names:
                raise ValueError("invalid_function_tool")
            function_tool(tool["name"], tool.get("description", ""), tool["parameters"])
            names.add(tool["name"])
        body = {"model": self.model, "service_tier": "default", "instructions": instructions, "input": input_items, "tools": tools,
                "reasoning": {"effort": self.effort}, "max_output_tokens": self.max_output_tokens,
                "store": False, "include": ["reasoning.encrypted_content"],
                "parallel_tool_calls": False, "tool_choice": tool_choice}
        if text_format is not None:
            if text_format.get("type") != "json_schema" or text_format.get("strict") is not True:
                raise ValueError("invalid_text_format")
            _schema(text_format["schema"])
            body["text"] = {"format": text_format}
        return body

    def step(self, body: dict) -> ResponseTurn:
        """One POST with no internal retries, no redirects and platform TLS/proxy defaults."""
        try:
            with httpx.Client(transport=self._transport, timeout=self.timeout, follow_redirects=False) as client:
                response = client.post(_URL, json=body, headers={"Authorization": "Bearer " + self._key})
        except httpx.RequestError as exc:
            raise transport_error(exc) from None
        request_id = _identifier(response.headers.get("x-request-id"))
        try:
            payload = response.json()
        except ValueError:
            payload = None
        if not response.is_success:
            raise ResponsesError(_http_failure(response, payload), request_id,
                                 phase="http_5xx" if response.is_server_error else None)
        return _parse_turn(payload, request_id)
