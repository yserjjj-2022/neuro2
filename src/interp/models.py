"""Input interpretation models — closed vocabulary (Core, S9 slice 1).

Functional Core (ADR-0004): no I/O, no LLM, no host state. The interpreter
translates the last 1–2 turns of text into a closed-schema interpretation
(ADR-0016): a sensor of meaning, not a planner. It never names tools or
actions; the host decides.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum


class ActKind(str, Enum):
    """Тип речевого акта (закрытый словарь)."""

    REQUEST = "request"
    STATEMENT = "statement"
    CORRECTION = "correction"
    CANCEL = "cancel"
    OTHER = "other"


class ResultKind(str, Enum):
    """Семантический нужный результат (не имя инструмента, срез 1)."""

    TIME_NOW = "time_now"


class SlotRole(str, Enum):
    """Роль фрагмента входа (закрытый словарь, срез 1)."""

    TIME_PHRASE = "time_phrase"


@dataclass(frozen=True)
class Slot:
    """Фрагмент входа с ролью.

    Attributes:
        role: Роль фрагмента из закрытого словаря ``SlotRole``.
        span: Подстрока входа (непустая).
    """

    role: SlotRole
    span: str

    def __post_init__(self) -> None:
        """Валидация: роль из словаря, непустой span."""
        if not isinstance(self.role, SlotRole):
            raise TypeError(f"slot role must be SlotRole, got {self.role!r}")
        if not self.span:
            raise ValueError("slot span must not be empty")


@dataclass(frozen=True)
class InputInterpretation:
    """Результат интерпретатора входа (закрытая схема).

    Attributes:
        act: Тип речевого акта.
        result: Семантический нужный результат или None.
        slots: Фрагменты входа с ролями.
        confidence: Уверенность в [0, 1].
        degraded: Признак деградации (сбой LLM/валидации → ``SAFE_DEFAULT``).
    """

    act: ActKind
    result: ResultKind | None
    slots: tuple[Slot, ...]
    confidence: float
    degraded: bool = False

    def __post_init__(self) -> None:
        """Валидация типов и диапазона уверенности."""
        if not isinstance(self.act, ActKind):
            raise TypeError(f"act must be ActKind, got {self.act!r}")
        if self.result is not None and not isinstance(self.result, ResultKind):
            raise TypeError(f"result must be ResultKind or None, got {self.result!r}")
        if not isinstance(self.slots, tuple) or any(
            not isinstance(slot, Slot) for slot in self.slots
        ):
            raise TypeError("slots must be a tuple of Slot")
        if isinstance(self.confidence, bool) or not isinstance(
            self.confidence, (int, float)
        ):
            raise TypeError(f"confidence must be a number, got {self.confidence!r}")
        if not 0.0 <= float(self.confidence) <= 1.0:
            raise ValueError(f"confidence must be in [0, 1], got {self.confidence}")
        if not isinstance(self.degraded, bool):
            raise TypeError(f"degraded must be bool, got {self.degraded!r}")


#: Безопасный дефолт: сбой LLM/валидации не роняет ход и не действует.
SAFE_DEFAULT = InputInterpretation(
    act=ActKind.OTHER,
    result=None,
    slots=(),
    confidence=0.0,
    degraded=True,
)

#: Пустое окно реплик — не сбой: действовать не из чего, деградации нет.
EMPTY_INTERPRETATION = InputInterpretation(
    act=ActKind.OTHER,
    result=None,
    slots=(),
    confidence=0.0,
    degraded=False,
)
