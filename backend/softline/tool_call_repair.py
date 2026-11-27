"""Строгая проверка аргументов native tool call перед передачей исполнителю.

Схемы аргументов передаёт интегратор. Используйте декларативные модели
Pydantic со строгими типами и закрытыми вложенными объектами. Возвращаются
только исходные поля. Идентификатор вызова и подпись остаются у провайдера.
"""

import json
import re
from collections.abc import Mapping
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

from pydantic import BaseModel, ValidationError


MAX_BYTES = 16_384
MAX_DEPTH = 24
MAX_ERRORS = 4
READ_ONLY = frozenset({"search", "read", "check", "support_help"})
WRITE = frozenset({"draft", "handoff"})
_WHITESPACE = " \t\r\n"
_FENCE = re.compile(r"\A\x60{3}(?:json)?[ \t]*\r?\n(.*?)\r?\n\x60{3}\Z", re.DOTALL)


@dataclass(frozen=True)
class RepairError:
    path: str
    code: str


@dataclass(frozen=True)
class RepairResult:
    ok: bool
    name: str
    arguments: dict[str, Any] | None
    repair_kinds: list[str]
    errors: list[RepairError]


class _Rejected(ValueError):
    """Содержит только статический код ошибки."""


def _reject(code: str, field: str = "arguments") -> RepairResult:
    return RepairResult(False, "", None, [], [RepairError(field, code)])


def _unique_object(pairs: list) -> dict:
    result = {}
    for key, value in pairs:
        if key in result:
            raise _Rejected("duplicate_key")
        result[key] = value
    return result


def _number(token: str) -> float:
    value = float(token)
    if Decimal(token) != Decimal(str(value)):
        raise _Rejected("unrepresentable_number")
    return value


def _invalid_constant(_: str) -> None:
    raise _Rejected("invalid_number")


def _parse(source: str) -> Any:
    return json.loads(source, object_pairs_hook=_unique_object,
                      parse_float=_number, parse_constant=_invalid_constant)


def _scan(source: str) -> str:
    """Ограничивает вложенность и удаляет запятую только после значения."""
    pieces = []
    start = depth = 0
    quoted = escaped = False
    previous = ""
    for index, char in enumerate(source):
        if quoted:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == '"':
                quoted = False
                previous = char
            continue
        if char == '"':
            quoted = True
        elif char in "[{":
            depth += 1
            if depth > MAX_DEPTH:
                raise _Rejected("too_deep")
        elif char in "]}":
            depth -= 1
            if depth < 0:
                raise _Rejected("invalid_json")
        elif char == "," and previous and previous not in "{[,:":
            end = index + 1
            while end < len(source) and source[end] in _WHITESPACE:
                end += 1
            if end < len(source) and source[end] in "]}":
                pieces.append(source[start:index])
                start = index + 1
        if char not in _WHITESPACE:
            previous = char
    pieces.append(source[start:])
    return "".join(pieces)


def normalize_tool_call(
    name: str, raw_arguments: str, *, schemas: Mapping[str, type[BaseModel]]
) -> RepairResult:
    """Проверяет один вызов. Права, версии, бюджет и исполнение ведёт сервер."""
    if not isinstance(name, str):
        return _reject("unknown_command", "name")
    canonical = "search" if name == "serach" else name
    if canonical not in READ_ONLY | WRITE or canonical not in schemas:
        return _reject("unknown_command", "name")
    if not isinstance(raw_arguments, str):
        return _reject("expected_json_text")
    try:
        if len(raw_arguments) > MAX_BYTES or len(raw_arguments.encode("utf-8")) > MAX_BYTES:
            return _reject("too_large")
    except UnicodeEncodeError:
        return _reject("invalid_unicode")

    repairs = []
    if canonical != name:
        repairs.append("name_alias")
    source = raw_arguments.strip(_WHITESPACE)
    fence = _FENCE.fullmatch(source)
    if fence:
        if canonical in WRITE:
            return _reject("write_repair_forbidden")
        source = fence.group(1)
        repairs.append("fence")
    try:
        cleaned = _scan(source)
        try:
            payload = _parse(source)
        except json.JSONDecodeError:
            if cleaned == source:
                return _reject("invalid_json")
            if canonical in WRITE:
                return _reject("write_repair_forbidden")
            payload = _parse(cleaned)
            repairs.append("trailing_comma")
    except _Rejected as error:
        return _reject(str(error))
    except (ValueError, ArithmeticError, RecursionError):
        return _reject("invalid_json")
    if not isinstance(payload, dict):
        return _reject("expected_object")
    # JSON-декодер принимает одиночные суррогаты в escape-последовательностях.
    # SQLite и транспорт UTF-8 не смогут передать такую строку дальше.
    try:
        json.dumps(payload, ensure_ascii=False).encode("utf-8")
    except UnicodeEncodeError:
        return _reject("invalid_unicode")
    if canonical == "search" and "qurey" in payload:
        if "query" in payload:
            return _reject("alias_collision", "query")
        payload["query"] = payload.pop("qurey")
        repairs.append("field_alias")

    schema = schemas[canonical]
    try:
        schema.model_validate(payload, strict=True, extra="forbid", by_alias=False, by_name=True)
    except ValidationError as error:
        issues = []
        for item in error.errors(include_input=False, include_context=False, include_url=False)[:MAX_ERRORS]:
            path = item["loc"]
            field = path[0] if path and path[0] in schema.model_fields else "arguments"
            code = {"extra_forbidden": "unknown_field", "missing": "missing_field"}.get(
                item["type"], "invalid_value"
            )
            issues.append(RepairError(field, code))
        return RepairResult(False, "", None, [], issues)
    return RepairResult(True, canonical, payload, repairs, [])
