"""Цель, факты и декларация опции для среза S9 «запрос → time → ответ».

Чистые константы и конструкторы (Core, SPEC §5.2): это **конфиг S9-сборки**
(цели и семантика опции), а не код логики. ``GoalDirector`` и ``HostLoop``
S9-специфики не знают: они получают ``PreferredOutcome`` и
``OptionDeclaration`` как обычные параметры.

- ``TIME_RESULT`` — цель-исход «запрос закрыт результатом или запроса нет»;
  ``RequestEnvironment.observe`` отдаёт ``time_result=1.0`` в простое и после
  успешного ``submit_result``; ``open_request()`` сбрасывает его в ``0.0``.
- ``REQUEST_OPEN`` — guard опции: инструмент доступен, только пока запрос
  открыт (``backward_chain`` даёт ``Sequence(Condition(request_open), Action)``).
- Опция ``tool:get_current_time`` объявляет эффект ``time_result := 1.0``.
"""

from __future__ import annotations

from src.config import OptionDeclaration
from src.core.actuation import (
    Effect,
    Fact,
    Guard,
    PreferredOutcome,
)

TIME_RESULT = Fact("time_result", description="Цель time_result удовлетворена.")
REQUEST_OPEN = Fact("request_open", description="Запрос на time открыт.")

# Устойчивый ID опции и имя MCP-тула (SPEC §5.2).
TIME_OPTION_ID = "tool:get_current_time"
TIME_TOOL_NAME = "get_current_time"


def time_outcomes() -> tuple[PreferredOutcome, ...]:
    """Предпочтительные исходы S9: ``time_result = 1``."""
    return (PreferredOutcome(TIME_RESULT, target=1.0),)


def time_declarations() -> tuple[OptionDeclaration, ...]:
    """Декларация опции ``tool:get_current_time`` (эффект + guard)."""
    return (
        OptionDeclaration(
            option_id=TIME_OPTION_ID,
            effect=Effect(TIME_RESULT, value=1.0),
            guard=Guard(REQUEST_OPEN, threshold=1.0),
        ),
    )


__all__ = [
    "REQUEST_OPEN",
    "TIME_OPTION_ID",
    "TIME_RESULT",
    "TIME_TOOL_NAME",
    "time_declarations",
    "time_outcomes",
]
