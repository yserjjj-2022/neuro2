"""Closed schema and validation of the interpreter output (Core, S9 slice 1).

The output is a strict JSON object: ``act``, ``result``, ``slots``,
``confidence``. Extra keys are forbidden at every level; there are no
``tool``/``action``/``function``/``name`` fields — the interpreter does not
name tools or actions (ADR-0016).
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from typing import Any

from .errors import InterpError
from .models import ActKind, InputInterpretation, ResultKind, Slot, SlotRole

#: Ключи, которых не должно быть в выходе интерпретатора (инвариант 3).
FORBIDDEN_KEYS: frozenset[str] = frozenset(
    {"tool", "action", "function", "name", "tool_name", "action_name"}
)

_TOP_KEYS: frozenset[str] = frozenset({"act", "result", "slots", "confidence"})
_SLOT_KEYS: frozenset[str] = frozenset({"role", "span"})

#: Закрытая JSON-схема выхода (для промпта и проверки).
INTERPRETATION_JSON_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "act": {
            "type": "string",
            "enum": [kind.value for kind in ActKind],
        },
        "result": {
            "type": ["string", "null"],
            "enum": [kind.value for kind in ResultKind] + [None],
        },
        "slots": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "role": {
                        "type": "string",
                        "enum": [role.value for role in SlotRole],
                    },
                    "span": {"type": "string", "minLength": 1},
                },
                "required": ["role", "span"],
                "additionalProperties": False,
            },
        },
        "confidence": {"type": "number", "minimum": 0.0, "maximum": 1.0},
    },
    "required": ["act", "result", "slots", "confidence"],
    "additionalProperties": False,
}


def _check_keys(data: Mapping[str, Any], allowed: frozenset[str], where: str) -> None:
    """Проверить, что ключи объекта — ровно разрешённый набор."""
    keys = set(data)
    extra = keys - allowed
    if extra:
        raise InterpError(f"{where}: unexpected keys {sorted(extra)}")
    missing = allowed - keys
    if missing:
        raise InterpError(f"{where}: missing keys {sorted(missing)}")


def _parse_act(value: Any) -> ActKind:
    """Разобрать act по закрытому словарю."""
    if not isinstance(value, str):
        raise InterpError(f"act must be a string, got {type(value).__name__}")
    try:
        return ActKind(value)
    except ValueError as exc:
        raise InterpError(f"unknown act {value!r}") from exc


def _parse_result(value: Any) -> ResultKind | None:
    """Разобрать result (None или значение закрытого словаря)."""
    if value is None:
        return None
    if not isinstance(value, str):
        raise InterpError(
            f"result must be a string or null, got {type(value).__name__}"
        )
    try:
        return ResultKind(value)
    except ValueError as exc:
        raise InterpError(f"unknown result {value!r}") from exc


def _parse_slots(value: Any, *, input_text: str) -> tuple[Slot, ...]:
    """Разобрать slots: список объектов {role, span} с подстрокой входа."""
    if not isinstance(value, (list, tuple)):
        raise InterpError(f"slots must be a list, got {type(value).__name__}")
    slots: list[Slot] = []
    haystack = input_text.casefold()
    for index, item in enumerate(value):
        if not isinstance(item, Mapping):
            raise InterpError(f"slots[{index}] must be an object")
        _check_keys(item, _SLOT_KEYS, f"slots[{index}]")
        role_raw = item["role"]
        span = item["span"]
        if not isinstance(role_raw, str):
            raise InterpError(f"slots[{index}].role must be a string")
        try:
            role = SlotRole(role_raw)
        except ValueError as exc:
            raise InterpError(f"unknown slot role {role_raw!r}") from exc
        if not isinstance(span, str) or not span:
            raise InterpError(f"slots[{index}].span must be a non-empty string")
        if input_text and span.casefold() not in haystack:
            raise InterpError(f"slots[{index}].span is not a substring of input")
        slots.append(Slot(role=role, span=span))
    return tuple(slots)


def _parse_confidence(value: Any) -> float:
    """Разобрать confidence: число (не bool) в [0, 1]."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise InterpError(f"confidence must be a number, got {type(value).__name__}")
    confidence = float(value)
    if not 0.0 <= confidence <= 1.0:
        raise InterpError(f"confidence must be in [0, 1], got {value}")
    return confidence


def parse_interpretation(
    raw: str | Mapping[str, Any],
    *,
    input_text: str = "",
) -> InputInterpretation:
    """Разобрать и провалидировать выход интерпретатора (чистая).

    Args:
        raw: JSON-строка или уже разобранный объект.
        input_text: Текст окна реплик (для проверки, что span — подстрока).

    Returns:
        InputInterpretation.

    Raises:
        InterpError: При невалидном JSON, схеме, словаре или подстроке.
    """
    if isinstance(raw, str):
        try:
            data = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise InterpError(f"invalid JSON: {exc.msg}") from exc
    elif isinstance(raw, Mapping):
        data = raw
    else:
        raise InterpError(f"raw must be str or mapping, got {type(raw).__name__}")

    if not isinstance(data, Mapping):
        raise InterpError("interpretation must be a JSON object")
    _check_keys(data, _TOP_KEYS, "interpretation")
    forbidden = set(data) & FORBIDDEN_KEYS
    if forbidden:
        raise InterpError(f"forbidden keys: {sorted(forbidden)}")

    act = _parse_act(data["act"])
    result = _parse_result(data["result"])
    slots = _parse_slots(data["slots"], input_text=input_text)
    confidence = _parse_confidence(data["confidence"])
    return InputInterpretation(
        act=act,
        result=result,
        slots=slots,
        confidence=confidence,
    )


def to_json_dict(interpretation: InputInterpretation) -> dict[str, Any]:
    """Сериализовать разбор в закрытый JSON-объект (для тестов/телеметрии)."""
    return {
        "act": interpretation.act.value,
        "result": (
            interpretation.result.value if interpretation.result is not None else None
        ),
        "slots": [
            {"role": slot.role, "span": slot.span} for slot in interpretation.slots
        ],
        "confidence": interpretation.confidence,
    }
