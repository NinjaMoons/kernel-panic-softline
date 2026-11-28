"""Native Gemini generateContent adapter. The caller authorizes data, tools and spend."""
from copy import deepcopy
from dataclasses import dataclass
from decimal import Decimal
import json
import math
import re

import httpx

from backend.metrics import Rates, Usage
from backend.softline.responses_runtime import NativeCall, ResponseTurn, ResponsesError, function_tool, transport_error
from backend.softline.run_budget import BudgetStop



# Standard, text only, no explicit cache, grounding, hosted tools or media.
# 2026-11-27 https://ai.google.dev/gemini-api/docs/pricing ; use the higher
# nonpromotional Flash 3.8 ceiling, including after the introductory period.
GEMINI_RATES = {"gemini-3.5-flash-lite": Rates(Decimal("0.30"), Decimal("2.50")),
          "gemini-3.8-flash": Rates(Decimal("1.50"), Decimal("7.50"))}


def _usage(metadata):
    # https://ai.google.dev/api/generate-content#UsageMetadata
    # The total includes prompt + tool-use prompt + thoughts + candidate.
    if not isinstance(metadata, dict):
        return None
    values = [metadata.get("promptTokenCount"), metadata.get("toolUsePromptTokenCount", 0),
              metadata.get("candidatesTokenCount", 0), metadata.get("thoughtsTokenCount", 0),
              metadata.get("totalTokenCount")]
    if not all(type(v) is int and 0 <= v < 2**63 for v in values):
        return None
    prompt, tool, candidate, thoughts, total = values
    if sum(values[:4]) != total:
        return None
    return Usage(prompt + tool, candidate + thoughts)


def _id(value):
    return value if isinstance(value, str) and re.fullmatch(r"[A-Za-z0-9_:.+=/-]{1,180}", value) else None


MAX_PARALLEL_READS = 3


@dataclass(frozen=True)
class _GeminiTurn(ResponseTurn):
    def next_input(self, input_items, observations):
        if self.status != "completed" or not self.calls:
            raise ValueError("no_completed_call")
        if set(observations) != {call.call_id for call in self.calls}:
            raise ValueError("unmatched_call")
        content = self.continuation[0]
        originals = (part["functionCall"] for part in content["parts"] if "functionCall" in part)
        replies = []
        for call, original in zip(self.calls, originals, strict=True):
            value = observations[call.call_id]
            reply = {"name": original["name"], "response": value if isinstance(value, dict) else {"result": value}}
            if "id" in original:
                reply["id"] = original["id"]
            replies.append({"functionResponse": reply})
        # Native content contains opaque thoughtSignatures, possibly on non-call parts.
        return [*input_items, deepcopy(content), {"role": "user", "parts": replies}]


class GeminiTools:
    profile = "gemini"
    provider = "gemini"

    def __init__(self, key, model="gemini-3.5-flash-lite", effort="medium", *, max_output_tokens=1536,
                 timeout=45, transport=None):
        if model not in GEMINI_RATES:
            raise BudgetStop("unknown_model_pricing")
        if not key or effort not in ("low", "medium", "high"):
            raise ValueError("invalid_gemini_profile")
        if (type(max_output_tokens) is not int or not 16 <= max_output_tokens <= 4096
                or not math.isfinite(timeout) or not 0 < timeout <= 180):
            raise ValueError("invalid_gemini_limits")
        self._key = key
        self.model = model
        self.effort = effort
        self.rates = GEMINI_RATES[model]
        self.max_output_tokens = max_output_tokens
        self.timeout = timeout
        self._transport = transport

    def build_request(self, instructions, input_items, tools, *, tool_choice="auto", text_format=None):
        names = set()
        for tool in tools:
            if tool.get("type") != "function" or tool.get("strict") is not True or tool.get("name") in names:
                raise ValueError("invalid_function_tool")
            function_tool(tool["name"], tool.get("description", ""), tool["parameters"])
            names.add(tool["name"])
        if isinstance(tool_choice, dict):
            if tool_choice.get("type") != "function" or tool_choice.get("name") not in names:
                raise ValueError("invalid_tool_choice")
            choice = {"mode": "ANY", "allowedFunctionNames": [tool_choice["name"]]}
        elif tool_choice in ("auto", "none"):
            choice = {"mode": tool_choice.upper()}
        else:
            raise ValueError("invalid_tool_choice")
        contents = [item if "parts" in item else {"role": item["role"], "parts": [{"text": item["content"]}]}
                    for item in input_items]
        config = {"maxOutputTokens": self.max_output_tokens, "thinkingConfig": {"thinkingLevel": self.effort.upper()}}
        body = {"contents": contents, "systemInstruction": {"parts": [{"text": instructions}]},
                "generationConfig": config}
        if tools:
            body["tools"] = [{"functionDeclarations": [
                {"name": tool["name"], "description": tool["description"], "parametersJsonSchema": tool["parameters"]}
                for tool in tools]}]
            body["toolConfig"] = {"functionCallingConfig": choice}
        if text_format is not None:
            if text_format.get("type") != "json_schema" or text_format.get("strict") is not True:
                raise ValueError("invalid_text_format")
            function_tool("final_answer", "", text_format["schema"])
            # Gemini 3 supports a native structured final alongside function declarations:
            # https://ai.google.dev/gemini-api/docs/generate-content/structured-output#structured-outputs-with-tools
            config.update(responseMimeType="application/json", responseJsonSchema=text_format["schema"])
        return body

    def step(self, body):
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{self.model}:generateContent"
        try:
            timeout = httpx.Timeout(read=self.timeout, connect=min(10, self.timeout),
                                    write=min(15, self.timeout), pool=min(5, self.timeout))
            with httpx.Client(timeout=timeout, follow_redirects=False, transport=self._transport) as client:
                response = client.post(url, json=body, headers={"x-goog-api-key": self._key})
        except httpx.RequestError as exc:
            raise transport_error(exc) from None
        request_id = _id(response.headers.get("x-goog-request-id") or response.headers.get("x-request-id"))
        try:
            payload = response.json()
        except ValueError:
            payload = None
        if not response.is_success:
            status = {400: "invalid_request", 401: "invalid_key", 403: "permission_denied", 404: "model_not_found",
                      408: "timeout", 429: "quota_or_rate_limit"}.get(response.status_code, "provider_http_error")
            raise ResponsesError(status, request_id, phase="http_5xx" if response.is_server_error else None)
        if not isinstance(payload, dict):
            raise ResponsesError("invalid_response", request_id)
        metadata = payload.get("usageMetadata")
        usage = _usage(metadata)
        response_id = _id(payload.get("responseId"))

        def turn(status, reason, text="", calls=(), continuation=()):
            cached = metadata.get("cachedContentTokenCount", 0) if usage else None
            return _GeminiTurn(status, reason, text, calls, usage, request_id, response_id, continuation,
                               metadata.get("thoughtsTokenCount", 0) if usage else None,
                               cached if usage and type(cached) is int and 0 <= cached <= usage.prompt_tokens else None)

        candidates = payload.get("candidates")
        if not isinstance(candidates, list) or len(candidates) != 1 or not isinstance(candidates[0], dict):
            raise ResponsesError("no_single_candidate", request_id, usage)
        candidate = candidates[0]
        finish = candidate.get("finishReason")
        if finish != "STOP":
            reason = {"MAX_TOKENS": "max_output_tokens", "SAFETY": "safety", "MALFORMED_FUNCTION_CALL": "invalid_tool_call"
                      }.get(finish, "not_completed")
            return turn("incomplete", reason)
        content = candidate.get("content")
        parts = content.get("parts") if isinstance(content, dict) else None
        if not isinstance(parts, list) or content.get("role") != "model":
            raise ResponsesError("invalid_response", request_id, usage)
        calls, text = [], []
        provider_ids = set()
        for part in parts:
            if not isinstance(part, dict):
                raise ResponsesError("invalid_response", request_id, usage)
            if "functionCall" in part:
                raw = part["functionCall"]
                if (not isinstance(raw, dict) or not isinstance(raw.get("name"), str)
                        or not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", raw["name"])):
                    raise ResponsesError("invalid_tool_call", request_id, usage)
                if calls and (len(calls) >= MAX_PARALLEL_READS or raw["name"] != "read" or calls[0].name != "read"):
                    raise ResponsesError("invalid_tool_call", request_id, usage, phase="unsupported_batch")
                ref = raw.get("id", raw["name"])
                args = raw.get("args", {})
                if not isinstance(ref, str) or not ref or not isinstance(args, dict):
                    raise ResponsesError("invalid_tool_call", request_id, usage)
                if "id" in raw:
                    if ref in provider_ids:
                        raise ResponsesError("invalid_tool_call", request_id, usage, phase="duplicate_call_id")
                    provider_ids.add(ref)
                calls.append(NativeCall(ref, raw["name"], json.dumps(args)))
            if isinstance(part.get("text"), str) and not part.get("thought"):
                text.append(part["text"])
        if not calls and not any(text):
            raise ResponsesError("empty_response", request_id, usage)
        if len(calls) > 1:
            # Positional IDs stay local; Gemini receives original IDs, or replies in request order.
            calls = [NativeCall(f"part:{i}", call.name, call.arguments) for i, call in enumerate(calls)]
        return turn("completed", None, "".join(text), tuple(calls), (content,))
