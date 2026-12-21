"""Фабрика JSON-payload'ов интерпретатора для тестов (S9)."""

from __future__ import annotations

import json
from typing import Any

from src.interp import SlotRole

_DEFAULT_SLOT: dict[str, str] = {
    "role": SlotRole.TIME_PHRASE.value,
    "span": "который час",
}


def interp_payload_dict(
    *,
    act: Any = "request",
    result: Any = "time_now",
    slots: Any = None,
    confidence: Any = 0.9,
    **extra: Any,
) -> dict[str, Any]:
    """Собрать payload интерпретатора как dict (для тестов схемы).

    Args:
        act: Тип речевого акта (строка JSON).
        result: Нужный результат или None.
        slots: Слоты; None → один слот ``time_phrase``/«который час».
        confidence: Уверенность.
        **extra: Дополнительные/переопределяющие ключи (для проверки схемы).

    Returns:
        Словарь payload'а.
    """
    payload: dict[str, Any] = {
        "act": act,
        "result": result,
        "slots": [dict(_DEFAULT_SLOT)] if slots is None else slots,
        "confidence": confidence,
    }
    payload.update(extra)
    return payload


def interp_payload(**kwargs: Any) -> str:
    """Собрать JSON-ответ интерпретатора (для тестов Shell).

    Args:
        **kwargs: Аргументы :func:`interp_payload_dict`.

    Returns:
        JSON-строка без экранирования кириллицы.
    """
    return json.dumps(interp_payload_dict(**kwargs), ensure_ascii=False)
