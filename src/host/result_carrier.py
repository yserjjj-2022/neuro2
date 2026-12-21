"""ResultCarrier — переносчик текста результата инструмента (S9, Shell).

Граница (SPEC §7): в шину идёт только **вектор** результата; текст результата
не является сигналом шины. Он передаётся отдельным переносчиком из эффектора
актуации во вторую LLM (озвучивание) и в метрику.

Контейнер хранит **последний успешный** результат инструмента: какой
аффорданс его дал, текст и тик получения. ``RequestEnvironment`` очищает его
при открытии нового запроса и при сбросе хода (старый результат не
озвучивается в новом ходе).
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class CarriedResult:
    """Последний результат инструмента.

    Attributes:
        affordance: Имя аффорданса (инструмента), давшего результат.
        text: Текст результата (то, что увидит вторая LLM).
        tick: Тик хоста, на котором результат получен.
    """

    affordance: str
    text: str
    tick: int


class ResultCarrier:
    """Shell: переносит текст результата от эффектора к озвучиванию.

    Attributes:
        _result: Последний положенный результат (None — результата нет).
    """

    def __init__(self) -> None:
        self._result: CarriedResult | None = None

    @property
    def result(self) -> CarriedResult | None:
        """Последний результат или None."""
        return self._result

    @property
    def text(self) -> str:
        """Текст последнего результата ("" — результата нет)."""
        return self._result.text if self._result is not None else ""

    def put(self, affordance: str, text: str, tick: int) -> None:
        """Сохранить успешный результат инструмента.

        Args:
            affordance: Имя аффорданса (инструмента).
            text: Текст результата.
            tick: Тик хоста, на котором результат получен.
        """
        self._result = CarriedResult(affordance=affordance, text=text, tick=tick)

    def clear(self) -> None:
        """Сбросить результат (новый запрос/новый ход)."""
        self._result = None


__all__ = ["CarriedResult", "ResultCarrier"]
