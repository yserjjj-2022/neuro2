"""Host loop — the beating heart of the host.

Each tick (S2, memory wired in):
    dt, now = time source (synthetic: tick·tick_dt; wall: measured)
    u_base  = SignalBus.step(tick, now)
    text    = message_provider.text_at(tick)     (S2)
    query   = memory.context_embedding(text)      (S2, cached)
    prior   = memory.recall_prior(query)          (S2)
    u       = concat(u_base, prior)               (S2)
    γ       = PrecisionEstimator.update(u)  (or ones baseline)
    outcome = pipeline.tick(u, γ, dt, segments, reflex_tags)
    guard   = check_finite(outcome.result)
    drift   = DriftDetector.update(outcome.result)
    stored  = memory.maybe_store(...)             (S2)
    telemetry.log(...)  (loop owns the writer — it has the full context)

The loop owns the clock and telemetry. ``clock_mode="synthetic"`` (default)
gives deterministic, replay-friendly runs; ``"wall"`` measures real time.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol, runtime_checkable

import numpy as np

from src.config import (
    ActuationConfig,
    AutonomyConfig,
    HostConfig,
    PolicyConfig,
)
from src.core.actuation import Actuation, ActuationKind, Node
from src.core.cmc import apply_attention, attention_gate
from src.core.energy import DriftDetector, PrecisionEstimator, check_finite
from src.core.homeostasis import HomeostasisState, Homeostat
from src.core.policy import MacroContext, PartnerView, PolicyContext, PolicyTrace
from src.core.selfcontrol import SelfMonitor
from src.host.effectors import Effector, SpeechEffector, ToolEffector
from src.host.executor import ActuatorExecutor, ExecutorOutcome
from src.host.gate import (
    Capability,
    CapabilityGate,
    CapabilityTier,
    GateDenialReason,
)
from src.host.goal_director import Environment, GoalDirector
from src.host.probe import ProbeEffector, ProbeFn
from src.host.resources import ResourceMeter, ResourceProvider
from src.host.sources import (
    BusSegment,
    SignalBus,
    SignalProvider,
    channel_importance,
)
from src.host.text_source import TextMessageProvider
from src.host.throttle import ThrottlePlan, plan_throttle
from src.host.wiring import CMCPipeline, TickOutcome, build_cmc_pipeline
from src.integrations import (
    IntegrationRegistry,
    SensorContext,
    build_providers,
    default_integrations,
    enabled_sensors,
    to_affordances,
)
from src.mcp.probe import (
    AffordanceMap,
    ProbeRequest,
    ProbeResult,
    default_affordances,
    select_affordance,
)
from src.memory import (
    MemoryRouter,
    MemoryStore,
    build_embedder,
    embedder_settings_from_env,
)
from src.memory.consolidation import should_consolidate
from src.telemetry import TelemetryLogger, TelemetryWriter

_log = logging.getLogger(__name__)

# Любой float-вектор: float32, float64 и т.д. (идиома src/memory/serialize.py).
# Без параметров «голый» np.ndarray в strict-режиме даёт каскад Unknown.
Vector = np.ndarray[Any, np.dtype[np.floating[Any]]]


@runtime_checkable
class SupportsClose(Protocol):
    """Объект с ``close()`` (телеметрия/store закрываются опционально)."""

    def close(self) -> None: ...


@dataclass
class HostLoop:
    """Imperative Shell: гоняет полный конвейер тик за тиком.

    Attributes:
        bus: Сенсорная шина (провайдеры → ``u(t)``).
        pipeline: Per-tick конвейер (без I/O).
        logger: Телеметрия (loop владеет writer'ом).
        estimator: Оценщик точности γ.
        meter: Ресурсный meter (латентность/RSS).
        drift: Детектор дрейфа (заготовка).
        tick_dt: Номинальная длительность тика, с (> 0).
        clock_mode: "synthetic" (tick·tick_dt) или "wall" (реальное время).
        paced: Спать между тиками, чтобы реальное время ≈ tick_dt.
        precision_mode: "variance" (γ=1/var) или "ones" (baseline).
        time_scale: Множитель субъективного времени.
        memory: Роутер памяти (S2); None → контур без памяти (S1).
        message_provider: Коммуникативный вход (S2); None → нет текста.
        importance: Веса важности каналов шины (по компонентам, с учётом
            приора памяти). None → единицы (обратная совместимость).
        clock: Источник wall-clock (инъекция для тестов).
    """

    bus: SignalBus
    pipeline: CMCPipeline
    logger: TelemetryLogger
    estimator: PrecisionEstimator
    meter: ResourceMeter
    drift: DriftDetector
    homeostat: Homeostat | None = None
    throttle_k_scale: float = 0.5
    throttle_dt_scale: float = 2.0
    throttle_severity_threshold: float = 0.9
    escape_hatch_ticks: int = 3
    attention_gate: bool = False
    attention_gamma_ref: float = 1.0
    attention_floor: float = 0.0
    policy_config: PolicyConfig | None = None
    tick_dt: float = 0.01
    clock_mode: str = "synthetic"
    paced: bool = False
    precision_mode: str = "variance"
    time_scale: float = 1.0
    memory: MemoryRouter | None = None
    message_provider: TextMessageProvider | None = None
    recall_enabled: bool = True
    selfcontrol: SelfMonitor | None = None
    autonomy_config: AutonomyConfig | None = None
    probe_effector: ProbeEffector | None = None
    actuation_config: ActuationConfig | None = None
    executor: ActuatorExecutor | None = None
    goal_director: GoalDirector | None = None
    # S9 (SPEC §10): среда запроса — источник S9-фактов для телеметрии тика
    # (читается duck-typing'ом через ``telemetry_fields``; None → дефолты).
    environment: Environment | None = None
    # A-мин (S9, ADR-0017): `ThrottlePlan.active` → отзыв ACT_REVERSIBLE у
    # gate зондирования. Дефолт False → поведение S1–S8 идентично.
    state_channel: bool = False
    importance: Vector | None = None
    clock: Callable[[], float] = time.time
    _prev_now: float | None = field(default=None, init=False, repr=False)
    _prev_f: float = field(default=0.0, init=False, repr=False)
    _last_text: str = field(default="", init=False, repr=False)
    _cached_query: Vector | None = field(default=None, init=False, repr=False)
    _cached_prior: Vector | None = field(default=None, init=False, repr=False)
    last_outcome: TickOutcome | None = field(default=None, init=False, repr=False)
    last_drift: bool = field(default=False, init=False, repr=False)
    last_memory_hit: bool = field(default=False, init=False, repr=False)
    last_homeostasis: HomeostasisState | None = field(
        default=None, init=False, repr=False
    )
    last_throttle: ThrottlePlan = field(
        default_factory=lambda: ThrottlePlan(active=False),
        init=False,
        repr=False,
    )
    last_policy_trace: PolicyTrace | None = field(default=None, init=False, repr=False)
    _policy_action_pending: str = field(default="", init=False, repr=False)
    _policy_reason_pending: str = field(default="", init=False, repr=False)
    _spoke_pending: bool = field(default=False, init=False, repr=False)
    _base_k: int = field(default=0, init=False, repr=False)
    _throttle_streak: int = field(default=0, init=False, repr=False)
    _throttle_revoked: bool = field(default=False, init=False, repr=False)
    _throttle_revoked_was_granted: bool = field(default=False, init=False, repr=False)
    _escape_hatch_pending: bool = field(default=False, init=False, repr=False)
    _partner_trust_pending: float = field(default=0.0, init=False, repr=False)
    _partner_uncertainty_pending: float = field(default=0.0, init=False, repr=False)
    _partner_name_pending: str = field(default="", init=False, repr=False)
    _pause_s_pending: float = field(default=0.0, init=False, repr=False)
    _claim_conflict_pending: float = field(default=0.0, init=False, repr=False)
    _metacog_conflict_pending: float = field(default=0.0, init=False, repr=False)
    _metacog_metastability_pending: float = field(default=0.0, init=False, repr=False)
    _metacog_saturation_pending: float = field(default=0.0, init=False, repr=False)
    _reset_level_pending: str = field(default="", init=False, repr=False)
    _change_kind_pending: str = field(default="", init=False, repr=False)
    _consolidated_pruned_pending: int = field(default=0, init=False, repr=False)
    _last_consolidation_tick: int = field(default=0, init=False, repr=False)
    _current_tick: int = field(default=0, init=False, repr=False)
    _probe_affordance_pending: str = field(default="", init=False, repr=False)
    _probe_success_pending: bool = field(default=False, init=False, repr=False)
    _actuation_status_pending: str = field(default="", init=False, repr=False)
    _actuation_goal_pending: str = field(default="", init=False, repr=False)
    _actuation_impatience_pending: float = field(default=0.0, init=False, repr=False)
    _actuation_steps_pending: int = field(default=0, init=False, repr=False)
    _actuation_preemptions_pending: int = field(default=0, init=False, repr=False)
    _goal_selected_last: str = field(default="", init=False, repr=False)
    _goal_reason_last: str = field(default="", init=False, repr=False)
    _goal_attempt_last: int = field(default=0, init=False, repr=False)
    _goal_achieved_last: bool = field(default=False, init=False, repr=False)
    _goal_call_status_last: str = field(default="", init=False, repr=False)
    _goal_deferred_last: bool = field(default=False, init=False, repr=False)
    _goal_deferred_seen: bool = field(default=False, init=False, repr=False)
    _active_specialization_last: str = field(default="", init=False, repr=False)
    # Последние значения для ``log_state()`` (вне тика, S9).
    _last_memory_prior: float = field(default=0.0, init=False, repr=False)
    _last_episode_stored: bool = field(default=False, init=False, repr=False)

    def __post_init__(self) -> None:
        if self.tick_dt <= 0.0:
            raise ValueError(f"tick_dt must be > 0, got {self.tick_dt}")
        if self.clock_mode not in ("synthetic", "wall"):
            raise ValueError(
                f"clock_mode must be 'synthetic' or 'wall', got {self.clock_mode!r}"
            )
        if self.precision_mode not in ("variance", "ones"):
            raise ValueError(
                f"precision_mode must be 'variance' or 'ones', "
                f"got {self.precision_mode!r}"
            )
        if self.time_scale <= 0.0:
            raise ValueError(f"time_scale must be > 0, got {self.time_scale}")
        if self.escape_hatch_ticks < 0:
            raise ValueError(
                f"escape_hatch_ticks must be >= 0, got {self.escape_hatch_ticks}"
            )
        # Базовое k запоминается для восстановления после throttle
        # (throttle — обратимая регуляция, а не дрейф конфигурации).
        self._base_k = self.pipeline.voting.k
        # Память включена, но сообщений ещё не было → нулевой приор
        # (ширина шины стабильна: prior всегда присутствует).
        if self.memory is not None and self._cached_prior is None:
            self._cached_prior = np.zeros(self.memory.prior_dim, dtype=np.float64)

    @property
    def total_dim(self) -> int:
        """Полная входная размерность колонок: шина + приор памяти."""
        prior_dim = self.memory.prior_dim if self.memory is not None else 0
        return self.bus.bus_dim + prior_dim

    def _time_for_tick(self, tick: int) -> tuple[float, float]:
        """Вернуть (dt, now) для тика в соответствии с clock_mode и time_scale.

        ``time_scale`` масштабирует субъективное время: 1.0 = жизнь,
        >1 = ускоренная симуляция (ADR-0006).

        Args:
            tick: Номер тика (с 0).

        Returns:
            (dt, now) — шаг интегрирования и wall-clock время, секунды.
        """
        if self.clock_mode == "synthetic":
            dt = self.tick_dt * self.time_scale
            return dt, tick * dt

        now = self.clock()
        if self._prev_now is None:
            dt = self.tick_dt
        else:
            dt = max(now - self._prev_now, 1e-9)
        self._prev_now = now
        return dt, now

    def _gamma_bus(self, u: Vector) -> Vector:
        """Точность γ по каналам шины (без tile по колонкам).

        ``variance`` — γ = 1/var по окну (PrecisionEstimator).
        ``ones`` — baseline (фоллбэк FEP, ADR-0005 §4).

        Args:
            u: Вектор шины (с приором памяти) shape=(total_dim,).

        Returns:
            Вектор γ shape=(total_dim,).
        """
        if self.precision_mode == "ones":
            return np.ones(int(u.shape[0]), dtype=np.float64)
        return self.estimator.update(u)

    def precision(self, u: Vector) -> Vector:
        """Точность γ для всех каналов.

        Args:
            u: Вектор шины (с приором памяти) shape=(total_dim,).

        Returns:
            Вектор γ shape=(N_columns * total_dim,).
        """
        return np.tile(self._gamma_bus(u), self.pipeline.ensemble.n_columns)

    def _update_prior_if_new_text(self, text: str) -> Vector | None:
        """Обновить приор памяти только при новом тексте (event-triggered).

        Эмбеддинг и recall — дорогие (сеть, SQLite); текст приходит редко,
        а тики частые. При неизменном тексте используется сохранённый приор.

        Args:
            text: Текущий текст собеседника ("" → нет сообщения).

        Returns:
            Эмбеддинг нового текста (query) или None; приор доступен через
            ``_cached_prior``.
        """
        if self.memory is None:
            return None
        if text == self._last_text:
            return self._cached_query

        self._last_text = text
        if not text:
            self._cached_query = None
            self._cached_prior = np.zeros(self.memory.prior_dim, dtype=np.float64)
            return None

        query = self.memory.context_embedding(text)
        self._cached_query = query
        # Ablation содержания памяти: recall выключен → канал остаётся, но
        # «молчит» (нулевой prior). Провайдер/размерность не меняются.
        self._cached_prior = (
            self.memory.recall_prior(query)
            if self.recall_enabled
            else np.zeros(self.memory.prior_dim, dtype=np.float64)
        )
        return query

    def step_once(self, tick: int) -> TickOutcome:
        """Один тик: время → шина → память → precision → pipeline → guard → log.

        Коммуникативный вход — **событийный**: эмбеддинг и recall запускаются
        только при появлении нового текста (сравнение с предыдущим). Между
        сообщениями используется сохранённый приор — сеть не трогается на
        каждом тике (манифест §3.Е, ADR-0006: непрерывный аффективный контур,
        event-triggered рациональный).

        Args:
            tick: Номер тика (влияет на шину, провайдеры и время).

        Returns:
            TickOutcome текущего тика.

        Raises:
            HostIntegrityError: Если аффективные метрики не конечны.
        """
        self._current_tick = tick
        dt, now = self._time_for_tick(tick)

        # Сенсорная фаза (включая эмбеддинг — сетевой I/O) НЕ входит в
        # ресурсную латентность: сеть — внешняя нагрузка, а «тахикардия»
        # измеряет собственные вычисления хоста.
        u_base = self.bus.step(tick, now)

        # Рефлекс (S4): критический интеро-сигнал → throttle в этом же тике,
        # минуя policy, dwell и attractor (манифест §3.К). Гомеостаз оценивает
        # сигналы прошлого тика; реакция ≤ 1 тик (VALIDATION §2.3).
        homeostasis = (
            self.homeostat.evaluate(self.bus.last_signals)
            if self.homeostat is not None
            else None
        )
        throttle = (
            plan_throttle(
                homeostasis,
                severity_threshold=self.throttle_severity_threshold,
                k_scale=self.throttle_k_scale,
                dt_scale=self.throttle_dt_scale,
            )
            if homeostasis is not None
            else ThrottlePlan(active=False)
        )
        if throttle.active:
            dt *= throttle.dt_scale
            k_eff = max(1, round(self._base_k * throttle.k_scale))
            self.pipeline.voting.set_k(k_eff)
            self._throttle_streak += 1
        else:
            # Обратимость: восстановить базовое k, когда сигнал нормализовался.
            self.pipeline.voting.set_k(self._base_k)
            self._throttle_streak = 0
        # A-мин (S9, ADR-0017): канал состояния. При `state_channel=True`
        # `ThrottlePlan.active` отзывает право обратимого действия у gate
        # зондирования (временный отказ → «отложить»), при нормализации —
        # возвращает только то, что было выдано до отзыва. При
        # `state_channel=False` gate не трогается (S1–S8).
        if self.state_channel and self.probe_effector is not None:
            gate = self.probe_effector.gate
            if throttle.active:
                if not self._throttle_revoked:
                    self._throttle_revoked_was_granted = (
                        Capability.ACT_REVERSIBLE in gate.granted
                    )
                    gate.revoke(
                        Capability.ACT_REVERSIBLE,
                        reason=GateDenialReason.THROTTLE_REVOKED,
                    )
                    self._throttle_revoked = True
            elif self._throttle_revoked:
                if self._throttle_revoked_was_granted:
                    gate.grant(Capability.ACT_REVERSIBLE)
                self._throttle_revoked = False
                self._throttle_revoked_was_granted = False
        # Escape hatch (S4-долг): при удержании throttle дольше порога хост
        # получает право сообщить оператору о перегрузке, не жгя дорогой
        # инициативный LLM-вызов. Триггер — удержание, а не мгновение
        # (анти-дребезг). Отдельно от ``llm_gate``: инициатива запрещена,
        # escape hatch разрешён.
        self._escape_hatch_pending = (
            self.escape_hatch_ticks > 0
            and self._throttle_streak >= self.escape_hatch_ticks
        )

        text = self.message_provider.text_at(tick) if self.message_provider else ""
        has_new_message = bool(text) and text != self._last_text
        query = self._update_prior_if_new_text(text)
        prior = self._cached_prior
        u = np.concatenate([u_base, prior]) if prior is not None else u_base

        compute_start = time.perf_counter()
        gamma_bus = self._gamma_bus(u)
        u_eff = u
        if self.attention_gate:
            # Пред-колоночный барьер внимания (S4, ADR-0005 §2): доверие
            # каналу γ управляет прохождением входа. Обратимо: gate=False →
            # u_eff == u (контур S1–S3).
            weights = attention_gate(
                gamma_bus,
                gamma_ref=self.attention_gamma_ref,
                floor=self.attention_floor,
            )
            u_eff = apply_attention(u, weights)
        gamma = np.tile(gamma_bus, self.pipeline.ensemble.n_columns)
        segments = self.bus.segments
        if self.memory is not None:
            segments = segments + (
                BusSegment(
                    name="memory",
                    offset=self.bus.bus_dim,
                    dim=self.memory.prior_dim,
                    period=1,
                ),
            )
        reflex_tags = tuple(s.tag for s in self.bus.last_signals if s.is_reflex)
        outcome = self.pipeline.tick(
            u_eff, gamma, dt, segments, reflex_tags, self.importance
        )
        check_finite(outcome.result)
        drift = self.drift.update(outcome.result)
        self.meter.record_tick(time.perf_counter() - compute_start)

        # Selfcontrol (S6, read-only): наблюдаемые + план сброса. Не влияет на
        # F(t) того же тика (анти-circularity, ADR-0009 §1). Сбой → безопасный
        # дефолт, loop жив (инвариант 1).
        if self.selfcontrol is not None:
            metacognition, reset_plan = self.selfcontrol.observe(
                scores=outcome.activities
                if outcome.activities is not None
                else np.zeros(1),
                switched=outcome.switched,
                f=outcome.result.f,
                partner_uncertainty=self._partner_uncertainty_pending,
            )
            self._metacog_conflict_pending = metacognition.conflict
            self._metacog_metastability_pending = metacognition.metastability
            self._metacog_saturation_pending = metacognition.saturation
            self._reset_level_pending = (
                reset_plan.level.value if reset_plan.triggered else ""
            )
            assessment = self.selfcontrol.last_assessment
            self._change_kind_pending = (
                assessment.kind.value if assessment is not None else ""
            )

        memory_prior_value = 0.0
        memory_hit = False
        episode_stored = False
        if self.memory is not None and prior is not None:
            memory_prior_value = float(prior[0])
            memory_hit = bool(np.any(prior != 0.0))
            stored_id = self.memory.maybe_store(
                text=text,
                query=query,
                f=outcome.result.f,
                prev_f=self._prev_f,
                valence=outcome.result.valence,
                stress=outcome.result.allostatic_stress,
                active_tags=outcome.active_tags,
                reflex_tags=outcome.reflex_tags,
                now=now,
                has_new_message=has_new_message,
            )
            episode_stored = stored_id is not None

        self._prev_f = outcome.result.f

        # Ночной цикл (S6 проход 2): консолидация по расписанию/объёму.
        # Вне аффективного контура: не влияет на F этого тика (инвариант 6).
        self._maybe_consolidate(tick, now)

        # Целевой контур (S8 проход 2): наблюдение → цель → цепочка →
        # исполнение → проверка. Вне аффективного контура: не влияет на F этого
        # тика (как policy/consolidation). `goal_director=None` → no-op
        # (совместимость: контур S7/S8 прохода 1 идентичен).
        if self.goal_director is not None:
            attempt = self.goal_director.tick(tick)
            self._goal_selected_last = (
                attempt.goal.fact.name if attempt.goal is not None else ""
            )
            self._goal_reason_last = attempt.reason
            self._goal_attempt_last = attempt.attempts
            self._goal_achieved_last = attempt.achieved
            self._goal_call_status_last = attempt.call_status
            self._goal_deferred_last = attempt.deferred
            self._goal_deferred_seen = self._goal_deferred_seen or attempt.deferred
            self._active_specialization_last = self.active_task()

        self._last_memory_prior = memory_prior_value
        self._last_episode_stored = episode_stored
        self._emit_telemetry(
            outcome,
            tick=tick,
            drift=drift,
            memory_prior=memory_prior_value,
            memory_hit=memory_hit,
            episode_stored=episode_stored,
            throttle=throttle,
            homeostasis=homeostasis,
        )
        self._spoke_pending = False
        self._policy_action_pending = ""
        self._policy_reason_pending = ""
        self._consolidated_pruned_pending = 0
        self._probe_affordance_pending = ""
        self._probe_success_pending = False
        self._actuation_status_pending = ""
        self._actuation_goal_pending = ""
        self._actuation_impatience_pending = 0.0
        self._actuation_steps_pending = 0
        self._actuation_preemptions_pending = 0
        self.last_outcome = outcome
        self.last_drift = drift
        self.last_memory_hit = memory_hit
        self.last_homeostasis = homeostasis
        self.last_throttle = throttle
        return outcome

    def _s9_fields(self) -> dict[str, Any]:
        """Поля телеметрии S9 (SPEC §10) из среды и флагов тика.

        ``RequestEnvironment`` отдаёт снимок через ``telemetry_fields()``
        (duck-typing): ядро не импортирует S9-специфику (инвариант 1).
        """
        getter = getattr(self.environment, "telemetry_fields", None)
        raw: Mapping[str, Any] = getter() if callable(getter) else {}
        return {
            "interp_act": raw.get("interp_act", ""),
            "interp_result": raw.get("interp_result", ""),
            "interp_confidence": raw.get("interp_confidence", 0.0),
            "request_open": raw.get("request_open", False),
            "time_result": raw.get("time_result", False),
            "result_in_bus": raw.get("result_in_bus", False),
            "reply_spoken": raw.get("reply_spoken", False),
            "request_closed": raw.get("request_closed", False),
            "deferred": self._goal_deferred_last,
            "deferred_notice": raw.get("deferred_notice", False),
            "deferred_recovered": raw.get("deferred_recovered", False),
            "request_expired": raw.get("request_expired", False),
            "request_dropped": raw.get("request_dropped", False),
            "tool_result_len": raw.get("tool_result_len", 0),
            "state_channel": self.state_channel,
        }

    def _emit_telemetry(
        self,
        outcome: TickOutcome,
        *,
        tick: int,
        drift: bool,
        memory_prior: float,
        memory_hit: bool,
        episode_stored: bool,
        throttle: ThrottlePlan,
        homeostasis: HomeostasisState | None,
        event_kind: str = "tick",
    ) -> None:
        """Записать событие телеметрии (тик или ``log_state``).

        ``event_kind`` отличает строку тика (``tick``) от снимка фактов вне
        тика (``state``): анализ по строкам (отпечатки/метрики) берёт только
        ``tick``, чтобы не удваивать ответные тики.
        """
        self.logger.log(
            free_energy=outcome.result.f,
            valence=outcome.result.valence,
            allostatic_stress=outcome.result.allostatic_stress,
            active_columns=self.pipeline.ensemble.active,
            tick=tick,
            gamma=outcome.result.gamma,
            active_tags=",".join(outcome.active_tags),
            reflex_tags=",".join(outcome.reflex_tags),
            bus_dim=self.bus.bus_dim,
            latency_ms=self.meter.last_latency_s * 1000.0,
            rss_mb=self.meter.last_rss_mb,
            drift=drift,
            memory_prior=memory_prior,
            memory_hit=memory_hit,
            episode_stored=episode_stored,
            spoke=self._spoke_pending,
            throttle=throttle.active,
            homeostasis=(homeostasis.max_deviation if homeostasis is not None else 0.0),
            policy_action=self._policy_action_pending,
            policy_reason=self._policy_reason_pending,
            escape_hatch=self._escape_hatch_pending,
            partner_trust=self._partner_trust_pending,
            partner_uncertainty=self._partner_uncertainty_pending,
            partner_name=self._partner_name_pending,
            pause_s=self._pause_s_pending,
            claim_conflict=self._claim_conflict_pending,
            metacog_conflict=self._metacog_conflict_pending,
            metacog_metastability=self._metacog_metastability_pending,
            metacog_saturation=self._metacog_saturation_pending,
            reset_level=self._reset_level_pending,
            change_kind=self._change_kind_pending,
            consolidated_pruned=self._consolidated_pruned_pending,
            probe_affordance=self._probe_affordance_pending,
            probe_success=self._probe_success_pending,
            actuation_status=self._actuation_status_pending,
            actuation_goal=self._actuation_goal_pending,
            actuation_impatience=self._actuation_impatience_pending,
            actuation_steps=self._actuation_steps_pending,
            actuation_preemptions=self._actuation_preemptions_pending,
            selected_goal=self._goal_selected_last,
            goal_reason=self._goal_reason_last,
            goal_attempt=self._goal_attempt_last,
            goal_achieved=self._goal_achieved_last,
            goal_call_status=self._goal_call_status_last,
            active_specialization=self._active_specialization_last,
            channel_contrib=",".join(
                f"{tag}:{value:.4f}" for tag, value in outcome.channel_contrib
            ),
            event_kind=event_kind,
            **self._s9_fields(),
        )

    def log_state(self) -> None:
        """Записать событие телеметрии без тика (S9, «нет действия без следа»).

        Нужен для фактов, возникающих между тиками (например,
        ``request_closed`` после озвучивания ответа): без этого запись о
        закрытии запроса не попадала бы в журнал до нового хода, который
        сбрасывает запрос.
        """
        outcome = self.last_outcome
        if outcome is None:
            return
        self._emit_telemetry(
            outcome,
            tick=self._current_tick,
            drift=self.last_drift,
            memory_prior=self._last_memory_prior,
            memory_hit=self.last_memory_hit,
            episode_stored=self._last_episode_stored,
            throttle=self.last_throttle,
            homeostasis=self.last_homeostasis,
            event_kind="state",
        )

    def mark_spoke(self) -> None:
        """Отметить, что хост сгенерировал реплику (попадёт в телеметрию)."""
        self._spoke_pending = True

    @property
    def current_tick(self) -> int:
        """Номер последнего выполненного тика (для диагностического снимка)."""
        return self._current_tick

    @property
    def last_free_energy(self) -> float:
        """Свободная энергия F последнего выполненного тика (S1).

        Публичный доступ к F нужен для контроля содержательности выбора (§13:
        сопоставимое возбуждение → разное действие) без чтения приватного поля.
        """
        return self._prev_f

    @property
    def last_reset_level(self) -> str:
        """Уровень сброса последнего тика ("", soft/freeze/hard) — S6."""
        return self._reset_level_pending

    @property
    def last_change_kind(self) -> str:
        """Классификация изменения последнего тика (S6)."""
        return self._change_kind_pending

    @property
    def last_partner_trust(self) -> float:
        """Доверие к партнёру, зафиксированное для следующего тика (S5)."""
        return self._partner_trust_pending

    @property
    def last_partner_uncertainty(self) -> float:
        """Неопределённость идентичности партнёра (S5)."""
        return self._partner_uncertainty_pending

    @property
    def last_metacog_conflict(self) -> float:
        """Несогласие ансамбля колонок последнего тика (S6)."""
        return self._metacog_conflict_pending

    @property
    def last_metacog_metastability(self) -> float:
        """Метастабильность аттрактора последнего тика (S6)."""
        return self._metacog_metastability_pending

    @property
    def last_metacog_saturation(self) -> float:
        """Насыщение/тренд F последнего тика (S6)."""
        return self._metacog_saturation_pending

    @property
    def escape_hatch_active(self) -> bool:
        """Разрешён ли escape hatch: throttle удерживается ≥ порога тиков.

        Право сообщить оператору о перегрузке без дорогого LLM-вызова
        (S4-долг). Не путать с ``last_throttle.llm_gate``: инициатива
        запрещена, escape hatch — разрешён.
        """
        return self._escape_hatch_pending

    def policy_context(
        self,
        *,
        has_new_message: bool,
        mode: str = "free",
        partner: PartnerView | None = None,
    ) -> PolicyContext:
        """Собрать расширяемый контекст policy из состояния хоста.

        Policy-слой (S4) решает речевое действие вне тика; loop поставляет
        ему актуальное состояние. Метакогниция (S6) добавится новым полем
        ``PolicyContext`` без изменения этого метода. ``partner`` (S5) —
        модель партнёра из ``tm``; ``None`` → S4-совместимость.

        Args:
            has_new_message: Пришло ли новое сообщение оператора.
            mode: Режим хоста (макро-контекст).
            partner: Состояние партнёра (ToM, S5) или None.

        Returns:
            PolicyContext с F/аффектом/задачей/гомеостазом/партнёром.
        """
        outcome = self.last_outcome
        homeostasis = self.last_homeostasis
        if homeostasis is None:
            homeostasis = HomeostasisState(
                signals=(), max_deviation=0.0, severity=0.0, is_critical=False
            )
        macro = MacroContext(task=self.active_task(), mode=mode)
        return PolicyContext(
            f=outcome.result.f if outcome is not None else 0.0,
            valence=outcome.result.valence if outcome is not None else 0.0,
            stress=outcome.result.allostatic_stress if outcome is not None else 0.0,
            task=macro.task,
            homeostasis=homeostasis,
            has_new_message=has_new_message,
            mode=macro.mode,
            partner=partner,
            metacognition=(
                self.selfcontrol.metacognition if self.selfcontrol is not None else None
            ),
        )

    def active_task(self) -> str:
        """Тег активной задачи (специализация колонки-аттрактора)."""
        mask = self.pipeline.attractor.current_mask
        if mask is None:
            return "none"
        idx = int(np.argmax(mask))
        columns = self.pipeline.ensemble.column_configs
        if 0 <= idx < len(columns):
            return columns[idx].specialization
        return "none"

    def record_social(
        self,
        *,
        trust: float = 0.0,
        uncertainty: float = 0.0,
        name: str = "",
        pause_s: float = 0.0,
        claim_conflict: float = 0.0,
    ) -> None:
        """Зафиксировать социальные метрики для телеметрии следующего тика (S5).

        Args:
            trust: Доверие к партнёру, [0, 1].
            uncertainty: Неопределённость идентичности, [0, 1].
            name: Принятое имя партнёра ("" если нет).
            pause_s: Интервал с прошлой реплики, с.
            claim_conflict: Рассогласование последнего утверждения, [0, 1].
        """
        self._partner_trust_pending = trust
        self._partner_uncertainty_pending = uncertainty
        self._partner_name_pending = name
        self._pause_s_pending = pause_s
        self._claim_conflict_pending = claim_conflict

    def record_consolidation(self, pruned: int) -> None:
        """Зафиксировать число удалённых при консолидации эпизодов (S6).

        Args:
            pruned: Сколько эпизодов удалено (попадёт в телеметрию).
        """
        self._consolidated_pruned_pending = pruned

    def consolidate_memory(self) -> int:
        """Выполнить явную консолидацию памяти (S6) и вернуть число удалённых.

        Требует ``autonomy``-параметров и включённой памяти. Удаление логируется
        (инвариант 6). Возвращает 0, если память/автономия выключены.

        Returns:
            Число удалённых эпизодов.
        """
        return self._consolidate(self.clock(), self._current_tick)

    def _consolidate(self, now: float, tick: int) -> int:
        """Исполнить консолидацию в момент ``now`` (Shell, общий путь).

        Args:
            now: Время для расчёта давности эпизодов.
            tick: Тик, к которому привязывается консолидация.

        Returns:
            Число удалённых эпизодов.
        """
        if self.memory is None or self.autonomy_config is None:
            return 0
        from src.memory import consolidate

        result = consolidate(
            self.memory.store,
            min_weight=self.autonomy_config.consolidate_min_weight,
            schema_threshold=self.autonomy_config.schema_threshold,
            max_schemas=self.autonomy_config.max_schemas,
            now=now,
            recency_tau_s=self.autonomy_config.recency_tau_s,
        )
        self.record_consolidation(result.pruned)
        self._last_consolidation_tick = tick
        return result.pruned

    def _maybe_consolidate(self, tick: int, now: float) -> None:
        """Запустить ночной цикл, если пора (S6 проход 2).

        Триггер — по расписанию (``consolidate_every_ticks``) и объёму
        (``consolidate_min_episodes``). Вызывается в конце тика: удаление
        логируется в телеметрию **этого** тика (инвариант 6). Выключено при
        ``every_ticks == 0`` (S5/S6-проход-1-совместимость). Время берётся из
        источника loop (``now``), чтобы synthetic-прогон оставался
        детерминированным.

        Args:
            tick: Текущий тик.
            now: Время текущего тика (из ``_time_for_tick``).
        """
        if self.memory is None or self.autonomy_config is None:
            return
        trigger = should_consolidate(
            tick=tick,
            last_tick=self._last_consolidation_tick,
            episode_count=self.memory.episode_count(),
            every_ticks=self.autonomy_config.consolidate_every_ticks,
            min_episodes=self.autonomy_config.consolidate_min_episodes,
        )
        if trigger.due:
            self._consolidate(now, tick)

    def explore(self, *, reason: str = "epistemic drive") -> ProbeResult | None:
        """Выполнить эпистемическое зондирование (S6 проход 2).

        Мягкий драйв: зондируем только если метакогнитивная неопределённость
        выше порога пресета и доступен обратимый аффорданс. Исполнение идёт
        через capability gate (fail-safe deny). Результат попадёт в телеметрию
        следующего тика (как ``record_policy``).

        Args:
            reason: Причина зондирования (для аудита).

        Returns:
            ProbeResult или None (нет effector'а / неопределённость ниже порога).
        """
        if self.probe_effector is None:
            return None
        # Сосуществование S6/S8 (S8 проход 2, §8): при активном целевом контуре
        # зондирование подавляется, пока есть цель или действие в полёте — иначе
        # два маршрута дерутся за один эффектор.
        if self.goal_director is not None and self.goal_director.active:
            return None
        uncertainty = (
            self.selfcontrol.metacognition.epistemic_uncertainty
            if self.selfcontrol is not None
            and self.selfcontrol.metacognition is not None
            else 0.0
        )
        threshold = (
            self.autonomy_config.explore_threshold
            if self.autonomy_config is not None
            else 1.0
        )
        affordance = select_affordance(
            uncertainty, self.probe_effector.affordances, threshold=threshold
        )
        if affordance is None:
            return None
        result = self.probe_effector.probe(
            ProbeRequest(affordance=affordance.name, reason=reason)
        )
        self._probe_affordance_pending = result.affordance
        self._probe_success_pending = result.success
        return result

    def record_policy(self, trace: PolicyTrace) -> None:
        """Зафиксировать решение policy для телеметрии следующего тика.

        Args:
            trace: Причинная трасса решения (explainability, S4).
        """
        self.last_policy_trace = trace
        self._policy_action_pending = trace.chosen.value
        self._policy_reason_pending = trace.reason

    def tick_actuation(
        self,
        root: Node,
        facts: Mapping[str, float] | None = None,
    ) -> ExecutorOutcome | None:
        """Провести тик секвенирования актуаций (S8 этап 7).

        Вызывается Shell'ом (chat/behavioral) поверх ``step_once``: ведёт
        выведенное дерево ``root`` во времени через эффекторы. Секвенирование
        выключено (``executor is None``) → no-op, поля телеметрии пусты → контур
        S7 идентичен. Завершённые активации возвращаются в ``outcome.completed``
        (→ шина, ADR-0012 §7).

        Args:
            root: Корень текущего deliberative-дерева (из генератора, этап 5).
            facts: Снимок фактов мира (для кондишенов); None → пусто.

        Returns:
            ExecutorOutcome текущего тика или None (секвенирование выключено).
        """
        if self.executor is None:
            return None
        outcome = self.executor.tick(root, dict(facts) if facts else {})
        self._actuation_status_pending = outcome.status.value
        self._actuation_goal_pending = outcome.running_goal or ""
        self._actuation_impatience_pending = outcome.impatience
        self._actuation_steps_pending = len(outcome.completed)
        self._actuation_preemptions_pending = outcome.preemptions
        return outcome

    @property
    def actuation_enabled(self) -> bool:
        """Включено ли секвенирование актуаций (S8)."""
        return self.executor is not None

    @property
    def last_goal_deferred(self) -> bool:
        """Последний тик целевого контура — «отложено» (S9, ADR-0017)."""
        return self._goal_deferred_last

    def consume_goal_deferred(self) -> bool:
        """Был ли отказ gate по throttle с прошлого вызова (сбрасывает флаг)."""
        deferred = self._goal_deferred_seen
        self._goal_deferred_seen = False
        return deferred

    @property
    def last_actuation_goal(self) -> str:
        """Бегущая активация последнего тика ("" — ничего не бежит) — S8."""
        return self._actuation_goal_pending

    @property
    def last_actuation_telemetry(self) -> tuple[str, str, float, int, int]:
        """Поля телеметрии актуаций последнего тика (S8).

        Returns:
            (status, goal, impatience, steps, preemptions).
        """
        return (
            self._actuation_status_pending,
            self._actuation_goal_pending,
            self._actuation_impatience_pending,
            self._actuation_steps_pending,
            self._actuation_preemptions_pending,
        )

    @property
    def last_goal_telemetry(self) -> tuple[str, str, int, bool, str, str]:
        """Поля телеметрии целевого контура последнего тика (S8 проход 2).

        Returns:
            (selected_goal, goal_reason, goal_attempt, goal_achieved,
            goal_call_status, active_specialization).
        """
        return (
            self._goal_selected_last,
            self._goal_reason_last,
            self._goal_attempt_last,
            self._goal_achieved_last,
            self._goal_call_status_last,
            self._active_specialization_last,
        )

    def attach_speech(self, speak: Callable[[Actuation], str | None]) -> None:
        """Подключить речевой эффектор к секвенированию (S8, Shell).

        Речь доступна только в диалоговом стенде (``SpeechController`` создаётся
        после loop), поэтому эффектор подключается отдельно. Секвенирование
        выключено (``executor is None``) → no-op.

        Args:
            speak: Функция генерации речи (актуация → текст или None).
        """
        if self.executor is None:
            return
        latency = self.actuation_config.latency_ticks if self.actuation_config else 0
        self.executor.effectors[ActuationKind.SPEAK] = SpeechEffector(
            speak, latency_ticks=latency
        )

    def run(self, max_ticks: int) -> int:
        """Прогнать цикл: до ``max_ticks`` тиков.

        Args:
            max_ticks: Максимальное число тиков (0 → ничего не делать).

        Returns:
            Фактически выполненные тики.

        Raises:
            ValueError: Если max_ticks < 0.
        """
        if max_ticks < 0:
            raise ValueError(f"max_ticks must be >= 0, got {max_ticks}")

        for tick in range(max_ticks):
            self.step_once(tick)
            if self.paced and tick < max_ticks - 1:
                time.sleep(self.tick_dt)
        return max_ticks

    def close(self) -> None:
        """Graceful shutdown: закрыть телеметрию и store (идемпотентно)."""
        writer = self.logger.writer
        if isinstance(writer, SupportsClose):
            writer.close()
        if self.memory is not None:
            store = self.memory.store
            if isinstance(store, SupportsClose):
                store.close()


def build_host_loop(
    config: HostConfig | None = None,
    meter: ResourceMeter | None = None,
    messages: tuple[tuple[int, str], ...] = (),
    integrations: IntegrationRegistry | None = None,
    probe_fn: ProbeFn | None = None,
    affordances: AffordanceMap | None = None,
    environment: Environment | None = None,
    gate: CapabilityGate | None = None,
) -> HostLoop:
    """Собрать host loop: провайдеры → шина → колонки → конвейер → телеметрия.

    Ширина шины определяется составом провайдеров, поэтому колонки создаются
    под фактический ``bus_dim``. Все пороги берутся из ``HostConfig``.

    Args:
        config: Полная конфигурация хоста. None → HostConfig() с дефолтами.
        meter: Источник ресурсных метрик (инъекция). None → реальный
            ResourceMeter. Для детерминированного replay/synthetic-прогонов
            следует передать fake-meter (реальный RSS различается между
            запусками — см. ADR-0006, stages/S1_SPEC.md §5).
        messages: Скрипт коммуникативных сообщений ``(tick, text)`` для
            ``TextMessageProvider`` (S2; в S3 заменится живым вводом).
        integrations: Реестр интеграций (ADR-0011) — единственный источник
            состава шины: SENSOR-записи → провайдеры ``u(t)``. None → база
            ``default_integrations()`` (порядок circadian/battery/cpu/message/
            resources совпадает с прежним ``default_providers()``). Карта
            аффордансов: None → ``default_affordances()`` (совместимость S6),
            иначе из реестра.
        probe_fn: Реальный транспорт зондирования (ADR-0011). None → mock.
        affordances: Готовая карта аффордансов (приоритетнее реестра). None →
            из реестра, иначе ``default_affordances()``.
        environment: Источник снимка фактов мира (обязателен при ``goal.enabled``).
        gate: Capability gate (единая точка side-effect). None → дефолтный
            (T4 + чтение/обратимое/необратимое). Инъекция нужна для проверки
            отказа **до** вызова (deny) в тестах.

    Returns:
        Готовый к ``run()`` HostLoop.

    Raises:
        ValueError: Если число колонок меньше k (ансамбль не соберётся).
    """
    if config is None:
        config = HostConfig()

    if meter is None:
        meter = ResourceMeter()
    resource_provider = ResourceProvider(
        meter=meter,
        tick_budget_ms=config.tick_budget_ms,
        rss_budget_mb=config.rss_budget_mb,
    )

    memory: MemoryRouter | None = None
    message_provider: TextMessageProvider | None = None
    if config.memory.enabled:
        api = embedder_settings_from_env()
        embedder = build_embedder(
            mode=config.memory.embedder_mode,
            dim=config.memory.embedding_dim,
            model=str(api["model"]),
            base_url=str(api["base_url"]),
            api_dim=int(api["api_dim"]),  # type: ignore[call-overload]
        )
        store = MemoryStore(db_path=config.memory.db_path, embedding_dim=embedder.dim)
        memory = MemoryRouter(
            store=store,
            embedder=embedder,
            spike_threshold=config.memory.episode_spike_threshold,
            recall_limit=config.memory.recall_limit,
            prior_dim=config.memory.prior_dim,
        )
        message_provider = TextMessageProvider(embedder=embedder, messages=messages)

    # Реестр интеграций — единственный источник состава шины (ADR-0011 §6).
    # None → база default_integrations() (порядок circadian/battery/cpu/
    # message/resources идентичен прежнему default_providers()).
    bus_registry = (
        integrations
        if integrations is not None
        else IntegrationRegistry(default_integrations())
    )
    sensor_ctx = SensorContext(
        seed=config.seed,
        message_dim=config.memory.embedding_dim,
        resource_provider=resource_provider,
        message_provider=message_provider,
    )
    providers = build_providers(bus_registry.specs, sensor_ctx)
    # S9: сегмент tool_result шины — провайдер боевой среды запроса
    # (RequestEnvironment, SPEC §6). Только при interp.enabled: при False
    # шина и телеметрия S1–S8 идентичны.
    if (
        config.interp.enabled
        and environment is not None
        and isinstance(environment, SignalProvider)
        and environment.tag not in {p.tag for p in providers}
    ):
        providers = [*providers, environment]
    bus = SignalBus(providers)
    prior_dim = config.memory.prior_dim if memory is not None else 0
    total_dim = bus.bus_dim + prior_dim

    # Важность каналов (BACKLOG): rank₀ → per-component wᵢ = rank/dim.
    # Ранги берутся из записей SENSOR (``IntegrationSpec.rank``) по tag
    # провайдера; ``config.channel_ranks`` — override на переходный период.
    # Пусто (никто не объявил ранг) → None: legacy F = 0.5·Σγ·e² (S1–S8).
    ranks: dict[str, float] = {
        provider.tag: spec.rank
        for spec, provider in zip(
            enabled_sensors(bus_registry.specs),
            providers[: len(enabled_sensors(bus_registry.specs))],
            strict=True,
        )
        if spec.rank is not None
    }
    ranks.update(config.channel_ranks)
    importance: Vector | None = None
    if ranks:
        importance_segments = bus.segments
        if prior_dim > 0:
            importance_segments = importance_segments + (
                BusSegment(name="memory", offset=bus.bus_dim, dim=prior_dim, period=1),
            )
        importance = channel_importance(
            importance_segments,
            ranks,
            total_dim=total_dim,
        )

    columns = [
        params.build(input_dim=total_dim, state_dim=total_dim)
        for params in config.columns
    ]
    if len(columns) < config.k:
        raise ValueError(f"k={config.k} exceeds number of columns {len(columns)}")

    # Полная карта входных сегментов ансамбля — для разрешения reads (ADR-0013).
    # Включает memory-сегмент (вне реестра): часть входа не должна остаться
    # недоступной явной конфигурации проекций.
    input_segments = bus.segments
    if prior_dim > 0:
        input_segments = input_segments + (
            BusSegment(name="memory", offset=bus.bus_dim, dim=prior_dim, period=1),
        )
    segment_dims = {seg.name: seg.dim for seg in input_segments}

    pipeline = build_cmc_pipeline(
        columns=columns,
        k=config.k,
        log_path=Path(config.log_path),
        active_threshold=config.active_threshold,
        attractor=config.attractor.build(n_tasks=len(columns)),
        calculator=config.energy.build(),
        segment_dims=segment_dims,
    )
    resolved = pipeline.ensemble.resolved_reads
    if any(cfg.reads is not None for cfg in columns):
        _log.info(
            "column reads: %s",
            ", ".join(
                f"{cfg.specialization}={list(names)}"
                for cfg, names in zip(columns, resolved, strict=True)
            ),
        )

    writer = TelemetryWriter(log_path=Path(config.log_path))
    logger = TelemetryLogger(writer=writer, phase="phase1", mode="free")

    homeostat = Homeostat(
        setpoints=config.homeostasis.setpoints,
        reflex_threshold=config.homeostasis.reflex_threshold,
    )

    selfcontrol: SelfMonitor | None = None
    probe_effector: ProbeEffector | None = None
    if config.autonomy.enabled:
        selfcontrol = SelfMonitor(
            window=config.autonomy.metacog_window,
            variance_gain=config.autonomy.csd_variance_gain,
            autocorr_gain=config.autonomy.csd_autocorr_gain,
            warning_threshold=config.autonomy.csd_warning_threshold,
            soft_threshold=config.autonomy.reset_soft_threshold,
        )
        # MCP-зондирование (S6 проход 2): карта аффордансов + gate. Права —
        # обратимое действие автономно (T3), необратимое — с HITL (T4).
        # ADR-0011: карта берётся из реестра интеграций, если он передан;
        # иначе — прежний default_affordances() (совместимость S6).
        if affordances is None:
            if integrations is not None:
                affordances = to_affordances(integrations.specs)
            else:
                affordances = default_affordances()
        probe_effector = ProbeEffector(
            affordances=affordances,
            gate=(
                gate
                if gate is not None
                else CapabilityGate(
                    max_tier=CapabilityTier.T4,
                    granted=frozenset(
                        {
                            Capability.READ,
                            Capability.ACT_REVERSIBLE,
                            Capability.ACT_IRREVERSIBLE,
                        }
                    ),
                )
            ),
            probe_fn=probe_fn,
        )

    # Секвенирование актуаций (S8 этап 7): executor над эффекторами. Дефолт
    # enabled=False → S7-совместимость (речь как была, без BT-контура). Тул-
    # эффектор подключается лишь при доступном probe_effector (иначе гейта нет
    # и вызовы молча «проходили» бы — так делать нельзя). Речевой эффектор
    # подключается Shell'ом позже (`attach_speech`), когда есть SpeechController.
    executor: ActuatorExecutor | None = None
    if config.actuation.enabled:
        effectors: dict[ActuationKind, Effector] = {}
        if probe_effector is not None:
            effectors[ActuationKind.INVOKE_TOOL] = ToolEffector(
                probe_effector, latency_ticks=config.actuation.latency_ticks
            )
        executor = ActuatorExecutor(
            effectors=effectors,
            expected_ticks=config.actuation.expected_ticks,
        )

    # Целевой контур (S8 проход 2): директор собирается при `goal.enabled`,
    # доступном executor'е и явной среде (`environment`). Дефолт
    # `goal.enabled=False` → контур S7/S8 прохода 1 идентичен. Среда обязательна
    # (снимок фактов мира измеряет приложение, не Core): `goal.enabled` без неё —
    # fail-fast, а не молчаливая деградация.
    if config.goal.enabled:
        if executor is None:
            raise ValueError(
                "goal.enabled requires actuation.enabled (executor is absent)"
            )
        if environment is None:
            raise ValueError("goal.enabled requires an environment (fact snapshot)")

    loop = HostLoop(
        bus=bus,
        pipeline=pipeline,
        logger=logger,
        estimator=PrecisionEstimator(
            dim=total_dim,
            window=config.precision_window,
            eps=config.precision_eps,
            gamma_max=config.gamma_max,
        ),
        meter=meter,
        drift=DriftDetector(
            f_threshold=config.drift_f_threshold,
            stress_threshold=config.drift_stress_threshold,
        ),
        homeostat=homeostat,
        throttle_k_scale=config.homeostasis.throttle_k_scale,
        throttle_dt_scale=config.homeostasis.throttle_dt_scale,
        throttle_severity_threshold=config.homeostasis.reflex_threshold,
        escape_hatch_ticks=config.homeostasis.escape_hatch_ticks,
        attention_gate=config.policy.attention_gate,
        policy_config=config.policy,
        tick_dt=config.dt,
        clock_mode=config.clock_mode,
        paced=config.paced,
        precision_mode=config.precision_mode,
        time_scale=config.time_scale,
        memory=memory,
        message_provider=message_provider,
        recall_enabled=config.memory.recall_enabled,
        importance=importance,
        selfcontrol=selfcontrol,
        autonomy_config=config.autonomy,
        probe_effector=probe_effector,
        actuation_config=config.actuation,
        executor=executor,
        environment=environment,
        state_channel=config.interp.state_channel,
    )

    if config.goal.enabled and environment is not None:
        loop.goal_director = GoalDirector(
            loop=loop,
            outcomes=config.goal.outcomes,
            declarations=config.option_declarations,
            environment=environment,
            preferences=config.actuation.preferences,
            max_attempts=config.goal.max_attempts,
            deadline_ticks=config.goal.deadline_ticks,
            cooldown_ticks=config.goal.cooldown_ticks,
            max_depth=config.actuation.max_depth,
        )

    return loop
