"""Input interpreter — Shell over an injected LLM client (S9 slice 1).

The interpreter is a sensor of meaning (ADR-0016): it calls the LLM through
an injected ``InterpLlmClient`` Protocol, parses the closed-schema answer and
degrades to ``SAFE_DEFAULT`` on any LLM/validation failure — it never raises
into the host turn. It does not depend on ``src.speech``.
"""

from __future__ import annotations

import logging
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any, Protocol, runtime_checkable

from .models import EMPTY_INTERPRETATION, SAFE_DEFAULT, InputInterpretation
from .prompt import build_interp_messages
from .schema import parse_interpretation

logger = logging.getLogger(__name__)


@runtime_checkable
class InterpLlmClient(Protocol):
    """Контракт LLM-клиента для интерпретатора: messages → текст ответа."""

    def reply(self, messages: list[dict[str, Any]], max_tokens: int = 256) -> str:
        """Сгенерировать ответ по сообщениям.

        Args:
            messages: Chat messages [{role, content}, ...].
            max_tokens: Лимит токенов ответа.

        Returns:
            Текст ответа (ожидается JSON по закрытой схеме).

        Raises:
            Exception: При сбое LLM (перехватывается интерпретатором).
        """
        ...


@dataclass(frozen=True)
class FakeInterpLlmClient:
    """Детерминированный LLM-клиент для тестов и CI (возвращает payload).

    Attributes:
        payload: Заранее заданный JSON-ответ интерпретатора.
    """

    payload: str = '{"act": "other", "result": null, "slots": [], "confidence": 0.0}'

    def reply(self, messages: list[dict[str, Any]], max_tokens: int = 256) -> str:
        """Вернуть заданный payload (детерминированно)."""
        return self.payload


class InputInterpreter:
    """Интерпретатор входа (Shell): вызов LLM и безопасный разбор.

    Attributes:
        window_turns: Сколько последних реплик подаётся интерпретатору.
        min_confidence: Порог уверенности для решения хоста (срез 2).
    """

    def __init__(
        self,
        llm: InterpLlmClient,
        *,
        window_turns: int = 2,
        min_confidence: float = 0.5,
        max_tokens: int = 128,
    ) -> None:
        """Создать интерпретатор.

        Args:
            llm: LLM-клиент (Protocol ``InterpLlmClient``).
            window_turns: Сколько последних реплик подавать (>= 1).
            min_confidence: Порог уверенности в [0, 1].
            max_tokens: Лимит токенов ответа (>= 1).

        Raises:
            ValueError: При недопустимых параметрах.
        """
        if window_turns < 1:
            raise ValueError(f"window_turns must be >= 1, got {window_turns}")
        if not 0.0 <= min_confidence <= 1.0:
            raise ValueError(f"min_confidence must be in [0, 1], got {min_confidence}")
        if max_tokens < 1:
            raise ValueError(f"max_tokens must be >= 1, got {max_tokens}")
        self._llm = llm
        self._window_turns = window_turns
        self._min_confidence = float(min_confidence)
        self._max_tokens = max_tokens

    @property
    def window_turns(self) -> int:
        """Размер окна реплик."""
        return self._window_turns

    @property
    def min_confidence(self) -> float:
        """Порог уверенности для решения хоста."""
        return self._min_confidence

    def interpret(self, turns: Sequence[str]) -> InputInterpretation:
        """Разобрать последние реплики в закрытую схему (Shell).

        Пустое окно → ``EMPTY_INTERPRETATION`` (не сбой, LLM не вызывается);
        любая ошибка LLM или валидации → ``SAFE_DEFAULT`` (ход не роняется).

        Args:
            turns: Реплики текстом (история диалога; состояние не передаётся).

        Returns:
            InputInterpretation (валидная или ``SAFE_DEFAULT``).
        """
        window = [str(turn) for turn in list(turns)[-self._window_turns :]]
        if not window:
            return EMPTY_INTERPRETATION
        try:
            messages = build_interp_messages(window, window_turns=self._window_turns)
            raw = self._llm.reply(messages, max_tokens=self._max_tokens)
            return parse_interpretation(raw, input_text="\n".join(window))
        except Exception as exc:  # noqa: BLE001 — любая ошибка LLM/валидации → дефолт
            logger.warning("interpreter degraded to safe default: %s", exc)
            return SAFE_DEFAULT
