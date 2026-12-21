"""Deterministic prompt for the input interpreter (Core, S9 slice 1).

The prompt is built only from the last 1–2 turns of text. Host state (F,
valence, γ, active specialization, goal, memory, partner model) is **not**
part of the input (ADR-0016, SPEC §3.2).
"""

from __future__ import annotations

import json
from collections.abc import Sequence

from .schema import INTERPRETATION_JSON_SCHEMA

SYSTEM_PROMPT = (
    "Ты — интерпретатор входа (сенсор смысла). Переведи последние реплики "
    "собеседника в строгий JSON по схеме. Верни только JSON, без пояснений "
    "и без markdown-обёртки.\n"
    "act — тип речевого акта: request, statement, correction, cancel, other.\n"
    "result — семантический нужный результат из словаря: time_now или null. "
    "Это не имя инструмента и не действие; не называй инструменты и действия.\n"
    "slots — фрагменты реплик с ролями: role (строка) и span (точная подстрока "
    "входа).\n"
    "confidence — уверенность от 0.0 до 1.0.\n"
)


def build_interp_messages(
    turns: Sequence[str],
    *,
    window_turns: int = 2,
) -> list[dict[str, str]]:
    """Собрать детерминированные сообщения для интерпретатора (чистая).

    Args:
        turns: Реплики текстом (история диалога; состояние не передаётся).
        window_turns: Сколько последних реплик подать (>= 1).

    Returns:
        Список из двух сообщений: system (инструкция + схема) и user (окно
        реплик в JSON).

    Raises:
        ValueError: Если window_turns < 1.
    """
    if window_turns < 1:
        raise ValueError(f"window_turns must be >= 1, got {window_turns}")
    selected = [str(turn) for turn in list(turns)[-window_turns:]]
    schema = json.dumps(INTERPRETATION_JSON_SCHEMA, ensure_ascii=False, sort_keys=True)
    system = f"{SYSTEM_PROMPT}Схема ответа: {schema}"
    user = json.dumps({"turns": selected}, ensure_ascii=False)
    return [
        {"role": "system", "content": system},
        {"role": "user", "content": user},
    ]
