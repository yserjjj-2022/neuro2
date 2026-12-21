"""RequestEnvironment — боевая среда запроса S9 (Shell).

Единственный источник фактов целевого контура в runtime (SPEC §5–§6):
``request_open``, ``time_result``, ``result_in_bus``, ``reply_spoken``,
``request_closed``. Одновременно является провайдером сегмента
``tool_result`` шины: результат инструмента попадает в ``u(t)`` только
**вектором**; текст результата живёт в ``ResultCarrier`` (не сигнал шины).

Семантика ``time_result`` (исправление G0, SPEC §5.1):

- **нет открытого запроса** → ``time_result=1.0`` (цель простаивает,
  ``select_goal`` → ``None``, попытки не тратятся);
- ``open_request()`` → ``request_open=1``, ``time_result=0``;
- ``submit_result(...)`` (успех инструмента) → ``time_result=1``;
- ``reset()`` / ``close_request(...)`` → запрос закрыт, ``time_result=1``.

TTL и жизненный цикл отложенного запроса — срез 3 (здесь только открытие,
результат, отметка ответа и сброс хода).
"""

from __future__ import annotations

from collections.abc import Mapping

import numpy as np

from src.host.probe import ProbeFn
from src.host.result_carrier import ResultCarrier
from src.host.sources import SignalProvider  # noqa: F401 — контракт (mypy)
from src.mcp import SignalCategory, SignalSource
from src.mcp.probe import (
    Affordance,
    ProbeReturn,
    as_observation,
)


class RequestEnvironment:
    """Снимок фактов запроса + провайдер сегмента ``tool_result`` (Shell).

    Attributes:
        tag: Тег провайдера шины.
        category: Категория сигнала сегмента.
        period: Сегмент читается каждый тик.
        result_dim: Размерность вектора результата (> 0).
        result_hold_ticks: Сколько тиков вектор держится в шине (>= 0).
        request_ttl_ticks: Срок жизни открытого запроса в тиках (>= 1).
        carrier: Переносчик текста результата.
    """

    tag: str = "tool_result"
    category: SignalCategory = SignalCategory.EXTEROCEPTIVE
    period: int = 1

    def __init__(
        self,
        *,
        result_dim: int = 4,
        result_hold_ticks: int = 1,
        request_ttl_ticks: int = 20,
    ) -> None:
        """Создать среду запроса.

        Args:
            result_dim: Размерность вектора результата (> 0).
            result_hold_ticks: Сколько тиков вектор результата держится в
                шине начиная со следующего после ``submit_result`` (>= 0).
            request_ttl_ticks: Срок жизни открытого запроса в тиках (>= 1);
                считается от ``open_request`` (SPEC §8.1; под throttle с
                ``dt_scale=2`` растягивается по реальному времени вдвое).

        Raises:
            ValueError: Если ``result_dim < 1``, ``result_hold_ticks < 0``
                или ``request_ttl_ticks < 1``.
        """
        if result_dim < 1:
            raise ValueError(f"result_dim must be >= 1, got {result_dim}")
        if result_hold_ticks < 0:
            raise ValueError(f"result_hold_ticks must be >= 0, got {result_hold_ticks}")
        if request_ttl_ticks < 1:
            raise ValueError(f"request_ttl_ticks must be >= 1, got {request_ttl_ticks}")
        self.result_dim = result_dim
        self.result_hold_ticks = result_hold_ticks
        self.request_ttl_ticks = request_ttl_ticks
        self.carrier = ResultCarrier()
        self._request_open = False
        self._time_result = True
        self._result_in_bus = False
        self._reply_spoken = False
        self._vector: tuple[float, ...] = ()
        self._submitted_tick: int | None = None
        self._hold_left = 0
        self._opened_tick: int | None = None
        self._current_tick = 0
        self._last_close_reason = ""
        self._last_expired = False
        self._deferred_seen = False
        self._deferred_notice = False
        self._deferred_recovered = False
        self._request_dropped = False
        self._interp_act = ""
        self._interp_result = ""
        self._interp_confidence = 0.0

    @property
    def dim(self) -> int:
        """Размерность вектора сегмента ``tool_result``."""
        return self.result_dim

    @property
    def current_tick(self) -> int:
        """Последний тик, который видела среда (из ``read``)."""
        return self._current_tick

    @property
    def request_open(self) -> bool:
        """Открыт ли запрос."""
        return self._request_open

    @property
    def time_result(self) -> bool:
        """Удовлетворена ли цель ``time_result``."""
        return (not self._request_open) or self._time_result

    @property
    def result_in_bus(self) -> bool:
        """Попал ли вектор результата в ``u(t)``."""
        return self._result_in_bus

    @property
    def reply_spoken(self) -> bool:
        """Произнесён ли ответ по результату."""
        return self._reply_spoken

    @property
    def request_closed(self) -> bool:
        """Закрыт ли запрос (результат в шине **и** ответ произнесён)."""
        return self._request_open and self._result_in_bus and self._reply_spoken

    @property
    def last_close_reason(self) -> str:
        """Причина последнего закрытия запроса ("ttl"|"reset"|"new"|"")."""
        return self._last_close_reason

    @property
    def opened_tick(self) -> int | None:
        """Тик открытия текущего/последнего запроса (None — не открывался)."""
        return self._opened_tick

    @property
    def last_expired(self) -> bool:
        """Истёк ли TTL в последний раз (сбрасывается при ``open_request``)."""
        return self._last_expired

    @property
    def deferred_notice(self) -> bool:
        """Выдан ли оператору шаблон «перегружен, отложу» (SPEC §8.1)."""
        return self._deferred_notice

    @property
    def deferred_recovered(self) -> bool:
        """Дошёл ли отложенный запрос до успеха (SPEC §8.1)."""
        return self._deferred_recovered

    @property
    def request_dropped(self) -> bool:
        """Был ли открытый запрос закрыт новым ходом (``reset``)."""
        return self._request_dropped

    def mark_deferred(self, *, notice: bool = False) -> None:
        """Отметить отложенный запрос (отказ gate по ``ThrottlePlan``).

        Args:
            notice: Выдан ли оператору детерминированный шаблон.
        """
        self._deferred_seen = True
        if notice:
            self._deferred_notice = True

    def note_interp(
        self, *, act: str, result: str = "", confidence: float = 0.0
    ) -> None:
        """Запомнить выход интерпретатора для телеметрии (SPEC §10).

        Args:
            act: Тип речевого акта (значение ``ActKind``).
            result: Нужный результат из закрытого словаря ("" если None).
            confidence: Уверенность интерпретатора [0, 1].
        """
        self._interp_act = act
        self._interp_result = result
        self._interp_confidence = float(confidence)

    def telemetry_fields(self) -> dict[str, object]:
        """Снимок S9-фактов для телеметрии тика (SPEC §10).

        Читается ``HostLoop`` duck-typing'ом (``telemetry_fields``), чтобы ядро
        не импортировало S9-специфику.
        """
        return {
            "interp_act": self._interp_act,
            "interp_result": self._interp_result,
            "interp_confidence": self._interp_confidence,
            "request_open": self._request_open,
            "time_result": self.time_result,
            "result_in_bus": self._result_in_bus,
            "reply_spoken": self._reply_spoken,
            "request_closed": self.request_closed,
            "deferred_notice": self._deferred_notice,
            "deferred_recovered": self._deferred_recovered,
            "request_expired": self._last_expired,
            "request_dropped": self._request_dropped,
            "tool_result_len": len(self.carrier.text),
        }

    def _check_ttl(self) -> None:
        """Закрыть запрос по TTL, если срок жизни истёк (SPEC §8.1).

        TTL считается в тиках от ``open_request``; под throttle с
        ``dt_scale=2`` по реальному времени растягивается вдвое.
        """
        if (
            self._request_open
            and not self._reply_spoken
            and self._opened_tick is not None
            and self._current_tick - self._opened_tick >= self.request_ttl_ticks
        ):
            self.close_request(reason="ttl")
            self._last_expired = True

    def observe(self) -> Mapping[str, float]:
        """Снимок фактов для целевого контура (Environment)."""
        self._check_ttl()
        return {
            "request_open": 1.0 if self._request_open else 0.0,
            "time_result": 1.0 if self.time_result else 0.0,
            "result_in_bus": 1.0 if self._result_in_bus else 0.0,
            "reply_spoken": 1.0 if self._reply_spoken else 0.0,
            "request_closed": 1.0 if self.request_closed else 0.0,
        }

    def open_request(self, *, tick: int | None = None) -> None:
        """Открыть запрос: ``request_open=1``, ``time_result=0``, сброс прошлого.

        Args:
            tick: Тик открытия (None → последний виденный средой).
        """
        self._request_open = True
        self._time_result = False
        self._result_in_bus = False
        self._reply_spoken = False
        self._vector = ()
        self._submitted_tick = None
        self._hold_left = 0
        self._opened_tick = self._current_tick if tick is None else tick
        self._last_expired = False
        self._deferred_seen = False
        self._deferred_notice = False
        self._deferred_recovered = False
        self._request_dropped = False
        self.carrier.clear()

    def submit_result(
        self,
        text: str,
        data: tuple[float, ...],
        tick: int,
        *,
        affordance: str = "",
    ) -> None:
        """Принять успешный результат инструмента.

        Текст кладётся в ``ResultCarrier``, вектор — в буфер сегмента
        ``tool_result`` (попадёт в ``u(t)`` начиная со следующего тика);
        ``time_result := 1``.

        Args:
            text: Текст результата (для второй LLM).
            data: Вектор результата (для шины).
            tick: Тик, на котором результат получен.
            affordance: Имя аффорданса (инструмента), давшего результат.
        """
        self._vector = tuple(float(v) for v in data)
        self._submitted_tick = tick
        self._hold_left = self.result_hold_ticks
        self._result_in_bus = False
        self._time_result = True
        if self._deferred_seen:
            self._deferred_recovered = True
        self.carrier.put(affordance, text, tick)

    def mark_reply_spoken(self) -> None:
        """Отметить, что ответ по результату произнесён."""
        self._reply_spoken = True

    def close_request(self, *, reason: str) -> None:
        """Закрыть запрос без результата (TTL/новый ход/сброс).

        Args:
            reason: Причина закрытия ("ttl"|"reset"|"new").
        """
        self._last_close_reason = reason
        self._request_open = False
        self._time_result = True
        self._result_in_bus = False
        self._reply_spoken = False
        self._vector = ()
        self._submitted_tick = None
        self._hold_left = 0
        self.carrier.clear()

    def reset(self) -> None:
        """Новый ход: закрыть открытый запрос и очистить прошлый результат."""
        if self._request_open:
            self.close_request(reason="reset")
            self._request_dropped = True
        else:
            self._vector = ()
            self._submitted_tick = None
            self._hold_left = 0
            self._result_in_bus = False
            self._reply_spoken = False
            self.carrier.clear()

    def read(self, tick: int, now: float) -> SignalSource:
        """Прочитать сегмент ``tool_result`` шины на данном тике.

        Вектор результата возвращается в течение ``result_hold_ticks`` тиков
        начиная со следующего после ``submit_result``; в тике включения в
        ``u(t)`` выставляется ``result_in_bus := 1``. В остальное время — нули.

        Args:
            tick: Номер тика хоста.
            now: Wall-clock время (не используется).

        Returns:
            SignalSource с вектором сегмента ``tool_result``.
        """
        del now
        self._current_tick = tick
        self._check_ttl()
        data = np.zeros(self.result_dim, dtype=np.float64)
        if (
            self._request_open
            and self._hold_left > 0
            and self._submitted_tick is not None
            and tick > self._submitted_tick
        ):
            vector = self._vector[: self.result_dim]
            data[: len(vector)] = vector
            self._hold_left -= 1
            self._result_in_bus = True
        return SignalSource(category=self.category, data=data, tag=self.tag)

    def probe_fn(self, base_probe_fn: ProbeFn) -> ProbeFn:
        """Обернуть транспорт зондирования: успех → ``submit_result``.

        Граница: обёртка — Shell (вызов транспорта + запись результата в
        среду); сам транспорт остаётся инъекцией (fake или MCP).

        Args:
            base_probe_fn: Транспорт ``ProbeFn`` (Affordance → ProbeReturn).

        Returns:
            Обёртка с той же сигнатурой: вызывает транспорт и при непустом
            наблюдении фиксирует результат в среде (текст + вектор).
        """
        probe = base_probe_fn

        def _probe(affordance: Affordance) -> ProbeReturn:
            observation = as_observation(probe(affordance))
            if observation.text or observation.data:
                self.submit_result(
                    observation.text,
                    observation.data,
                    self._current_tick,
                    affordance=affordance.name,
                )
            return observation

        return _probe


__all__ = ["RequestEnvironment"]
