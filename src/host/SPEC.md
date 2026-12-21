# SPEC.md — src/host

## Назначение

Host-слой: сенсорная шина, per-tick конвейер и host loop. Оживляет модули
во времени и владеет телеметрией (S1).

Компоненты:
- `sources.py` — провайдеры сигналов → `u(t)`, карта сегментов, `tags_above_threshold`.
- `wiring.py` — чистая композиция `CMCPipeline` → `TickOutcome` (без I/O).
- `resources.py` — `ResourceMeter` + `ResourceProvider` (интероцепция ресурсов).
- `throttle.py` — `ThrottlePlan` + `plan_throttle` (рефлекс-throttle, S4).
- `gate.py` — `CapabilityGate` + tiers + `Capability`-флаги (единая точка
  side-effect, S4; гранулярные права — S4-долг).
- `control.py` — `ControlChannel` (status/pause/resume/step, S4).
- `effectors.py` — `Effector` Protocol + адаптеры (S8 этап 6).
- `executor.py` — `ActuatorExecutor` (tick BT над эффекторами, S8 этап 6).
- `goal_director.py` — `GoalDirector` + `Environment`/`GoalAttempt` (целевой
  контур в runtime, S8 проход 2; ADR-0014/0015).
- `loop.py` — `HostLoop`: время, precision, гомеостаз, throttle, attention,
  ресурсы, guard, drift, policy-контекст, телеметрия.

См. ADR-0006 (временные шкалы), `stages/S1_SPEC.md`, `stages/S4_SPEC.md`.

## Поток одного тика (S4)

```
dt, now = time source (synthetic: tick·tick_dt·time_scale; wall: measured)
u_base  = SignalBus.step(tick, now)
# S4 рефлекс: критический интеро-сигнал → throttle в этом же тике
homeo   = homeostat.evaluate(bus.last_signals)     # S4
throttle= plan_throttle(homeo)                     # S4
if throttle.active: dt *= dt_scale; voting.set_k(...)  # S4
# escape hatch: streak удержания throttle → право голоса шаблоном (S4-долг)
text    = message_provider.text_at(tick)           # S2
if text != last_text:
    query = memory.context_embedding(text)         # S2 (event-triggered)
    prior = memory.recall_prior(query)             # S2
u       = concat(u_base, prior)                    # S2
segments = bus.segments + memory-сегмент           # полная карта входа
γ       = PrecisionEstimator.update(u)  (variance) или ones (baseline)
if attention_gate: u_eff = u · a(γ)                # S4: пред-колоночный барьер
importance = channel_importance(segments, channel_ranks)  # wᵢ=rank/dim (BACKLOG)
outcome = pipeline.tick(u_eff, γ, dt, segments, reflex_tags, importance)
# колонки читают свои reads (маска сегментов, ADR-0013):
#   x_{j,t} = x_{j,t-1} + α_j·m_j⊙(u−x_{j,t-1}); e_{j,t} = m_j⊙(u−x_{j,t})
check_finite(outcome.result)            # HostIntegrityError при NaN/inf
drift   = DriftDetector.update(outcome.result)
stored  = memory.maybe_store(...)       # S2: значимое событие → эпизод
telemetry.log(..., throttle, homeostasis, policy_action, policy_reason,
              escape_hatch)
```

**Рефлекс ≤ 1 тик** (S4): `homeostat.evaluate` читает сигналы текущего тика
(severity отражает метрики предыдущего — `ResourceProvider`), throttle
применяется немедленно, до `pipeline.tick` (манифест §3.К, VALIDATION §2.3).
Throttle обратим: базовое `k` восстанавливается при `active=False`; порог
берётся из `HomeostasisConfig.reflex_threshold`.

**Пред-колоночный барьер** (S4 проход 2): при `attention_gate=True` вход
аттенюируется весами `a(γ)` (`cmc/attention.py`) — доверие каналу управляет
прохождением. `attention_gate=False` → `u_eff == u` (S1–S3).

**Policy-контекст** (S4): `loop.policy_context(...)` собирает `PolicyContext`
(через `MacroContext`: task + mode) для речевого решения вне тика;
`loop.record_policy(trace)` фиксирует решение в телеметрию следующего тика
(explainability). S6 добавляет `PolicyContext.metacognition` (снимок
`SelfMonitor`) — read-only, `None` → S5-совместимость.

**Автономия** (S6): при `autonomy.enabled=True` loop владеет `SelfMonitor`
(`selfcontrol`), обновляет наблюдаемые на каждом тике (не влияя на F того же
тика) и логирует `metacog_*`/`reset_level`/`change_kind`. `consolidate_memory()`
выполняет явную консолидацию памяти (pruning + схемы) и логирует число
удалённых (инвариант 6). `autonomy.enabled=False` → контур S5 идентичен.

**Escape hatch** (S4-долг): `loop.escape_hatch_active` истинно, когда throttle
удерживается ≥ `HomeostasisConfig.escape_hatch_ticks` тиков (streak, сброс при
норме). Даёт право сообщить о перегрузке дешёвым шаблоном без дорогого
LLM-вызова (recognition heuristic, манифест §3.Е); флаг логируется
(`escape_hatch`). Отдельно от `throttle.llm_gate`: инициатива запрещена,
escape hatch разрешён. `escape_hatch_ticks=0` → выключено.

**Коммуникативный вход — событийный** (манифест §3.Е, ADR-0006): тик —
непрерывный аффективный контур (циркадное, батарея, ресурсы), а текст
обрабатывается **один раз при появлении**. Между сообщениями сеть/recall не
трогаются; хранится последний приор (нули до первого сообщения). Приор
держится до следующего сообщения (затухание веса — BACKLOG).

**Проекции колонок** (ADR-0013): каждая колонка читает объявленные сегменты
шины (`ColumnParams.reads`) — маска полного вектора, разрешаемая при сборке по
полной карте входа (включая `memory`). `reads=None` → весь вход (legacy).
Активность — `Σ e²` (legacy), FFF — сумма по колонкам; перекрытие reads
увеличивает вклад канала. Фактические reads логируются при сборке
(`ensemble.resolved_reads`).

`memory=None` / `MemoryConfig(enabled=False)` → контур S1 (prior не
добавляется, `total_dim == bus_dim`). Сегмент памяти:
`BusSegment("memory", offset=bus_dim, dim=prior_dim, period=1)`.

## Провайдеры (sources.py)

| Провайдер | Категория | dim | Поведение |
|---|---|---|---|
| `CircadianProvider` | extero | 2 | [sin, cos] фазы суток из `now` |
| `BatteryProvider` | intero | 1 | линейный разряд, severity=1−level |
| `CpuProvider` | intero | 1 | seeded random walk |
| `UserMessageProvider` | communicative | embedding_dim | фиксированный вектор |
| `ResourceProvider` | intero | 2 | [latency_norm, rss_norm] (S1) |
| `ConstantProvider` | extero | len(value) | константа (тест) |
| `StepProvider` | extero | len(before) | скачок (тест) |
| `NoisyProvider` | extero | dim | seeded шум (тест) |

`default_providers(resource_provider=...)` → circadian+battery+cpu+message+resources
→ ширина шины **14**.

`tags_above_threshold(errors, segments, threshold)` — чистая функция:
теги сегментов с агрегированной по колонкам ‖e‖² выше порога.

`channel_importance(segments, ranks, *, total_dim=None, default_rank=1.0)` —
чистая функция (BACKLOG «Честная обработка сигналов»): разворачивает важность
канала `rank` (скаляр) в per-component веса `wᵢ = rank/dim` по срезам сегментов.
Компенсирует скрытый вес размерности: суммарный вклад канала в F не зависит от
`dim`. Отсутствующий тег → `default_rank`; `rank <= 0`/`default_rank <= 0` →
`ValueError`. В loop веса включаются только при непустом
`HostConfig.channel_ranks` (иначе `importance=None` → legacy `F = 0.5·Σγ·e²`).

## SignalBus

```python
class SignalBus:
    def __init__(self, providers: list[SignalProvider]) -> None: ...
    def step(self, tick, now) -> Vector: ...
    @property
    def segments(self) -> tuple[BusSegment, ...]: ...
    @property
    def bus_dim(self) -> int: ...
    @property
    def last_signals(self) -> list[SignalSource]: ...
```

Инварианты: уникальные теги, `dim>0`, `period>=1`; медленный такт (period>1
кэшируется); конкатенация через `SignalRegistry.aggregate()`.

## CMCPipeline (wiring.py, без I/O)

```python
@dataclass(frozen=True)
class TickOutcome:
    result: FreeEnergyResult
    active_tags: tuple[str, ...]
    reflex_tags: tuple[str, ...]
    activities: Vector | None = None
    switched: bool = False
    channel_contrib: tuple[tuple[str, float], ...] = ()  # вклад каналов в F (BACKLOG)


@dataclass(frozen=True)
class CMCPipeline:
    ensemble: CMCEnsemble
    voting: VotingManager
    attractor: TaskAttractor
    observer: EnergyObserver
    active_threshold: float = 1e-8

    def tick(
        self, u, precision, dt, segments=(), reflex_tags=(), importance=None
    ) -> TickOutcome: ...
```

## ResourceMeter / ResourceProvider (resources.py)

```python
class ResourceMeter:
    def record_tick(self, latency_s: float) -> None: ...
    @property
    def last_latency_s(self) -> float: ...
    @property
    def last_rss_mb(self) -> float: ...
    @staticmethod
    def current_rss_mb() -> float: ...


@dataclass(frozen=True)
class ResourceProvider:
    meter: ResourceMeter
    tick_budget_ms: float = 50.0
    rss_budget_mb: float = 1024.0
    ...
```

`severity = max(latency_norm, rss_norm)` клип [0,1]; ≥0.9 → is_reflex.
**Недетерминирован** (реальный RSS) — инъекция meter для replay.

## HostLoop (loop.py)

```python
@dataclass
class HostLoop:
    bus, pipeline, logger, estimator, meter, drift
    homeostat: Homeostat | None = None  # S4
    throttle_k_scale: float = 0.5  # S4
    throttle_dt_scale: float = 2.0  # S4
    escape_hatch_ticks: int = 3  # S4-долг
    policy_config: PolicyConfig | None = None  # S4
    tick_dt: float = 0.01
    clock_mode: str = "synthetic"
    paced: bool = False
    precision_mode: str = "variance"
    time_scale: float = 1.0

    def precision(self, u) -> Vector: ...
    def step_once(self, tick) -> TickOutcome: ...
    def run(self, max_ticks) -> int: ...
    def close(self) -> None: ...
    # S4/S5/S6:
    def policy_context(
        self, *, has_new_message, mode="free", partner=None
    ) -> PolicyContext: ...
    def active_task(self) -> str: ...
    def record_policy(self, trace: PolicyTrace) -> None: ...
    def record_social(
        self, *, trust=0.0, uncertainty=0.0, name="", pause_s=0.0, claim_conflict=0.0
    ) -> None: ...  # S5
    def consolidate_memory(self) -> int: ...  # S6
    def record_consolidation(self, pruned: int) -> None: ...  # S6
    def explore(self, *, reason="epistemic drive") -> ProbeResult | None: ...  # S6 п2
    def tick_actuation(
        self, root: Node, facts=None
    ) -> ExecutorOutcome | None: ...  # S8
    def attach_speech(self, speak) -> None: ...  # S8
    @property
    def actuation_enabled(self) -> bool: ...  # S8
    @property
    def last_goal_telemetry(self) -> tuple[str, str, int, bool, str, str]: ...  # S8 п2
    @property
    def last_goal_deferred(self) -> bool: ...  # S9 срез 3
    def consume_goal_deferred(self) -> bool: ...  # S9 срез 3
    def log_state(self) -> None: ...  # S9 срез 4: событие вне тика
    @property
    def escape_hatch_active(self) -> bool: ...
```

`log_state()` (S9, срез 4) пишет событие телеметрии с фактами среды вне тика
(например, `request_closed=1` сразу после озвучивания) с тем же номером тика
и `event_kind="state"`. Обычные события `step_once` имеют `event_kind="tick"`.
Анализ по строкам (`behavioral_fingerprint`, `--behavioral-json`) берёт только
`tick`; снимки `state` не удваивают ответные тики. S9-факты в телеметрию
поставляются средой через `telemetry_fields()` (duck-typing; ядро S9 не
импортирует).

`state_channel: bool = False` (S9, срез 3, A-мин) — при `True` в `step_once`
после `plan_throttle` `ThrottlePlan.active` отзывает у gate зондирования
`Capability.ACT_REVERSIBLE` с причиной `GateDenialReason.THROTTLE_REVOKED`, а
при нормализации возвращает право (`grant`). При `state_channel=False` (дефолт)
gate не трогается — поведение S1–S8 идентично. `last_goal_deferred` —
последний тик целевого контура завершился «отложено»; `consume_goal_deferred()`
возвращает и сбрасывает накопленный признак (Shell — `ChatSession` — решает,
выдать ли шаблон оператору).

`probe_effector: ProbeEffector | None` — создаётся при `config.autonomy.enabled`
(карта аффордансов + gate). `explore()` — мягкий драйв: зондирует только при
неопределённости выше `autonomy.explore_threshold` и наличии обратимого
аффорданса; результат идёт в телеметрию следующего тика.

`executor: ActuatorExecutor | None` (S8) — создаётся при
`config.actuation.enabled` (дефолт False → контур S7 идентичен). Тул-эффектор
подключается лишь при доступном `probe_effector` (иначе вызовы шли бы в обход
гейта). `tick_actuation(root, facts)` ведёт выведенное дерево во времени
(request `step_once` уже прошёл); при выключении — no-op. `attach_speech(speak)`
подключает речевой эффектор, когда `SpeechController` создан (диалоговый
стенд). Поля актуаций пишутся в телеметрию следующего `step_once`
(`actuation_*`).

`goal_director: GoalDirector | None` (S8 проход 2) — создаётся в
`build_host_loop` при `config.goal.enabled` **и** `actuation.enabled`, и при
переданной среде `environment` (`Environment.observe() → Mapping[str, float]`).
`goal.enabled` без executor'а или среды → `ValueError` (fail-fast). В
`step_once` после аффективного тика вызывается `goal_director.tick(tick)`; поля
цели пишутся в телеметрию (`selected_goal`, `goal_reason`, `goal_attempt`,
`goal_achieved`, `goal_call_status`, `active_specialization`; доступ —
`loop.last_goal_telemetry`). `goal_director=None` → контур S7/S8 прохода 1
идентичен. При активном целевом контуре `explore()` подавляется, пока есть цель
или действие в полёте (§8 SPEC).

`build_host_loop(config, meter=None, ..., environment=None)` — колонки под
фактический `bus_dim`, гомеостат из `config.homeostasis`, `policy_config` из
`config.policy`; при `goal.enabled` — `GoalDirector` поверх собранного `loop`.

## ProbeEffector (probe.py, S6 проход 2)

```python
class ProbeEffector:
    def __init__(self, *, affordances=None, gate=None, probe_fn=None) -> None: ...
    def probe(self, request: ProbeRequest, *, hitl_token=None) -> ProbeResult: ...
```

Shell: исполняет эпистемическое зондирование через `CapabilityGate` (ADR-0005
§9, fail-safe deny). Обратимый аффорданс → T3/`ACT_REVERSIBLE`; необратимый →
T4/`ACT_IRREVERSIBLE` (нужен HITL-токен). Неизвестный аффорданс, отказ gate и
сбой транспорта → `ProbeResult(success=False)` без исключений (не роняет тик).
Транспорт инъецируется (`probe_fn`); по умолчанию — детерминированный mock.

S9 (срез 2): `ProbeFn` возвращает `ProbeObservation(data, text, error)` или
`Iterable[float]`; `ProbeResult` несёт `text`, `denied` и структурную причину
`denied_reason: GateDenialReason | None` (отказ gate — `denied=True`, ошибка
сервиса — `denied=False`). Сбой сервиса не выглядит успехом: при
`observation.error` (нет маршрута/ошибка клиента/`not result.success`) или
пустом наблюдении `ProbeEffector.probe` возвращает `success=False` с причиной
`probe error: …` и `denied=False`. `ToolEffector` переносит `text` в
`ActuationResult.text` и выставляет `ActuationResult.deferred` только при
`THROTTLE_REVOKED`.

`build_host_loop(config, meter=None)` — колонки под фактический `bus_dim`,
гомеостат из `config.homeostasis`, `policy_config` из `config.policy`.

## RequestEnvironment и ResultCarrier (request_environment.py, result_carrier.py, S9)

Боевая `Environment` + `SignalProvider` (тег `tool_result`) для среза S9.
Факты: `request_open`, `time_result`, `result_in_bus`, `reply_spoken`,
`request_closed = request_open and result_in_bus and reply_spoken`.
`time_result=1` в простое (нет открытого запроса) и после успешного
`submit_result`; `open_request(tick)` → `request_open=1`, `time_result=0`.
`submit_result(text, data, tick)` кладёт текст в `ResultCarrier` (для второй
LLM) и вектор в сегмент `tool_result` шины (`result_hold_ticks` тиков начиная
со следующего тика; в тик включения — `result_in_bus=1`).
Ограничение `pump()`: тики идут без реального времени (TTL истекает в пределах
одного вызова при удержанном throttle) — см. `stages/S9_SPEC.md` §8.1. `request_ttl_ticks`
(старт 20 тиков; под throttle `dt_scale=2` по реальному времени вдвое) →
`close_request(reason="ttl")`, `last_expired=True`. `reset()` на новом ходе
закрывает открытый запрос (`last_close_reason="reset"`, `request_dropped=True`).
Флаги deferred-жизненного цикла: `deferred_notice`, `deferred_recovered`
(`mark_deferred`, `submit_result`). `probe_fn(base)` — обёртка транспорта:
успешное наблюдение с текстом/вектором → `submit_result`.
Срез 4: `note_interp(act=..., result=..., confidence=...)` запоминает выход
интерпретатора для телеметрии; `telemetry_fields()` отдаёт снимок S9-фактов
для `HostLoop` (duck-typing, без импорта S9-специфики ядром).

`ResultCarrier`: `put(affordance, text, tick)` / `clear()` / `result` /
`text` — переносчик текста результата от инструмента к озвучиванию (в шину
идёт только вектор).

## Effectors (effectors.py, S8 этап 6)

Общий контракт эффектора — идиома ROS Action Server (ADR-0012 §7):
`Running`/`Success`/`Failure`/`Preempted`. Речь и тул-вызов — два эффектора за
одним контрактом; исполнение всегда идёт через `CapabilityGate` (fail-safe deny).

```python
class Effector(Protocol):
    @property
    def goal(self) -> str | None: ...  # что сейчас исполняется (None — простой)
    def start(self, actuation: Actuation) -> None: ...
    def poll(self) -> ActuationResult: ...
    def preempt(self) -> None: ...


WorkFn = Callable[[Actuation], ActuationResult]


class DeferredEffector:
    """База: синхронная работа, отложенная на ``latency_ticks`` (детерминизм)."""

    def __init__(self, work: WorkFn, *, latency_ticks: int = 0) -> None: ...


class ToolEffector(DeferredEffector):
    def __init__(self, probe: ProbeEffector, *, latency_ticks: int = 0) -> None: ...


class SpeechEffector(DeferredEffector):
    def __init__(
        self, speak: Callable[[Actuation], str | None], *, latency_ticks: int = 0
    ) -> None: ...
```

- `start` — начать активацию; работа **не** выполняется здесь (не блокирует тик).
- `poll` — текущий `ActuationResult`: `Running`, пока не истёк `latency_ticks`,
  затем работа выполняется **один раз** и кэшируется. Завершённый результат
  привязывается к активации (`actuation=...`) — для трассы/§7.10; речевой
  эффектор кладёт текст в `ActuationResult.text`.
- `preempt` — прервать: статус → `Preempted`, активация сбрасывается.
- `ToolEffector` зовёт `ProbeEffector.probe` (через gate); отказ/сбой → `Failure`,
  а причина (`ProbeResult.reason`) сохраняется в `ActuationResult.reason` — для
  атрибуции отказа (Gate deny / отказ сервиса, §11).
- `SpeechEffector` зовёт инъецированный `speak`; `None` → `Failure`.
- Неизвестный вид/ошибка транспорта не роняют тик (эффектор возвращает `Failure`).

## ActuatorExecutor (executor.py, S8 этап 6)

Shell: ведёт BT-дерево во времени, не блокируя тик (ADR-0012 §7–8).

```python
@dataclass(frozen=True)
class ExecutorOutcome:
    status: NodeStatus
    running_goal: str | None
    impatience: float  # 0..1 — сигнал нетерпения
    completed: tuple[ActuationResult, ...]  # завершилось в этом тике → в шину
    preemptions: int = 0  # прервано бегущих шагов (fail-safe)
    started_goal: str | None = None  # фактически запущенная активация (start)
    last_reason: str = ""  # причина терминального исхода (атрибуция отказа)


class ActuatorExecutor:
    def __init__(
        self, *, effectors: Mapping[ActuationKind, Effector], expected_ticks: int = 1
    ) -> None: ...
    def tick(self, root: Node, facts: Mapping[str, float]) -> ExecutorOutcome: ...
    @property
    def done(self) -> bool: ...
    @property
    def statuses(self) -> dict[str, NodeStatus]: ...  # исходы goal → статус
```

Алгоритм тика:

1. **Опросить** бегущие эффекторы → `action_status` (статус узла по `goal`);
   завершившиеся добавить в `completed` и в **накопитель** статусов.
2. **Tick BT** с `TickContext(facts, action_status)` (накопитель + бегущие).
3. **Разрешить бегущий узел** по `TickMemory.running_path` (`node_at`); это
   `Action`-лист → его `Actuation`.
4. **Преемпция:** эффектор, исполняющий **другой** `goal`, получает `preempt`
   (статус → `Preempted`, маппится в `Failure` дерева); освободившийся эффектор
   может быть переиспользован.
5. **Старт:** если бегущий `Action` ещё не запущен — `start` его эффектора
   (по `Actuation.kind`). Нет эффектора под вид → `Failure` для `goal`.
6. **Завершение:** корень вернул `Success`/`Failure` → `done`; повторные тики
   возвращают тот же итог, дерево **не** переигрывается (иначе готовый
   `Sequence` перезапустил бы пройденные листья).

Инварианты этапа 6:

- **Нет блокировки:** длинный шаг не держит тик; завершение приходит на
  следующем тике (при `latency_ticks=0`).
- **Преемпция через эффектор:** смена бегущего `goal` → `preempt` старого
  (fail-safe: прерванный шаг не считается успешным).
- **Ожидание — сигнал:** `impatience = clamp((elapsed − expected)/expected, 0, 1)`
  (0 при `expected_ticks=0`); питает перерешение (этап 7 — в шину).
- **Детерминизм:** при фиксированных `latency_ticks` прогон воспроизводим.
- **Завершённость:** `done` после `Success`/`Failure`; дерево не переигрывается.

## GoalDirector (goal_director.py, S8 проход 2)

Shell-владелец **целевого контура в runtime** (ADR-0014/0015). Наблюдает снимок
фактов, выбирает цель (`select_goal`), строит/ведёт цепочку по цели
(`backward_chain` + `ActuatorExecutor`), проверяет достижение новым наблюдением
(`goal_reached`). Core-функции чистые; здесь — I/O и жизненный цикл.

```python
class Environment(Protocol):
    def observe(self) -> Mapping[str, float]: ...  # снимок фактов мира


@dataclass(frozen=True)
class GoalAttempt:
    goal: Goal | None
    reason: str  # почему цель выбрана / не выбрана (+ причина отказа)
    trace: OptionTrace | None  # победитель глобального скоринга окна
    call_status: str  # статус последнего шага (success/failure/…)
    observed_after: Mapping[str, float]
    achieved: bool
    attempts: int
    chain_goal: str = ""  # корень выведенной цепочки (опция к цели)
    launched_goal: str = ""  # фактически запущенный лист (событие исполнителя)
    planned_first_action: str = ""  # структурный план (первый Action дерева)
    deferred: bool = False  # S9 срез 3: отказ gate по ThrottlePlan («отложить»)


class GoalDirector:
    def __init__(
        self,
        *,
        loop,
        outcomes,
        declarations,
        environment,
        preferences,
        max_attempts=3,
        deadline_ticks=8,
        cooldown_ticks=1,
    ) -> None: ...
    @property
    def attempts(self) -> int: ...  # S9 срез 3: публичный доступ к счётчику
    @property
    def exhausted(self) -> bool: ...
    def tick(self, tick: int) -> GoalAttempt: ...
```

### Правила (S8 проход 2)

- **Жизненный цикл (§7 SPEC):** одно действие в полёте; пока дерево `RUNNING`,
  директор его **не пересобирает**; повторный запуск запрещён до терминального
  статуса; между попытками — `cooldown_ticks`.
- **Порядок тика (разрешение активной попытки первым):** пока есть активная
  попытка, директор сначала фиксирует **её** завершение/достижение (проверка цели
  новым наблюдением, в т.ч. «достигнута в полёте» до терминального `poll`), и
  только затем выбирает следующую цель. Иначе достигнутая цель могла бы
  «исчезнуть» из-за перевыбора.
- **Периодическое наблюдение:** среда переспрашивается **только** после
  терминального статуса цепочки; наблюдение продолжается и после исчерпания
  `max_attempts` (иначе хост не обнаружит изменение среды). Запрет касается
  **запуска действий**, не наблюдения.
- **Сброс счётчика попыток:** по **значимому** изменению фактов цели или явному
  обновлению цели, а не по любому изменению снимка (защита от шума).
- **Преемпция ≠ отмена:** преемпция (смена цели) останавливает текущее дерево
  (в т.ч. внешнюю операцию через `effector.preempt()`) и запускает новое; уже
  совершённые внешние шаги не откатываются. Отмена (оператор снял исход) → дерево
  `FAILURE`, цель `None`, пауза до следующего наблюдения. **Граница отмены:**
  преемпция отменяет **ещё не отправленный** вызов (работа эффектора ещё не
  начата); остановка уже выполняющейся внешней операции не гарантируется —
  `DeferredEffector` выполняет работу синхронно внутри `poll`.
- **Два вида успеха и три вида отказа (§11 SPEC):** успех вызова
  (`ActuationStatus.SUCCESS`) не подменяет успех цели (`goal_reached` по новому
  наблюдению); Gate deny (нет вызова) и отказ сервиса (вызов есть) различимы.
  Причина отказа доходит до трассы: `ProbeResult.reason` → `ActuationResult.reason`
  → `ExecutorOutcome.last_reason` → `goal_reason`.
- **Три уровня трассы:** `trace` — победитель глобального скоринга окна;
  `chain_goal` — корень выведенной цепочки; `planned_first_action` — первый
  `Action` дерева (**структурный план**); `launched_goal` — **фактически
  запущенный** лист (событие исполнителя `started_goal`). «launched via» ссылается
  на реальный запуск; невыполненная предпосылка даёт `planned_first_action`, но
  пустой `launched_goal` и причину «not launched».
- **Сосуществование S6/S8 (§8 SPEC):** при активном S8 `HostLoop.explore()`
  подавляется, пока есть цель или действие в полёте.
- **Отложить ≠ провал (S9 срез 3, ADR-0017):** если терминальный итог
  исполнителя — `ExecutorOutcome.last_deferred` (отказ gate с
  `GateDenialReason.THROTTLE_REVOKED`), директор вызывает `_defer`: попытка
  **не сгорает** (`attempts` не растёт, `exhausted` не выставляется), ставится
  `cooldown_ticks`, `GoalAttempt.deferred=True`, `reason="deferred (throttle)"`.
  Прочие отказы gate (`MISSING_CAPABILITY`, `TIER_EXCEEDED`, `HITL_REQUIRED`) —
  обычный провал попытки (`_finish_failed`).
- **Сборка:** `build_host_loop` создаёт `GoalDirector` при `goal.enabled` и
  `actuation.enabled`; `HostLoop.step_once` вызывает `director.tick` после
  аффективного тика. Декларации (`OptionDeclaration`) накладываются на опции окна
  (`replace` по `option_id`), порядок окна сохраняется.
- **Валидация при сборке (fail-fast):** каждый `option_id` разрешается в
  существующую опцию окна; `effect.fact`/`guard.fact` присутствуют в объявленной
  схеме состояния и имеют значение ∈ [0, 1] (не каждый факт обязан быть конечной
  целью — вспомогательные/промежуточные допустимы для многошаговых цепочек);
  дубликаты `option_id` запрещены. Несогласованность → `ValueError`.
- **Телеметрия (аддитивные поля):** `selected_goal`, `goal_reason`,
  `goal_attempt`, `goal_achieved`, `goal_call_status`, `active_specialization`
  (трасса тега колонки; в оценку цели не входит).

## CapabilityGate (gate.py, S4 + гранулярные права)

```python
class CapabilityTier(Enum):
    T0 = "observation"
    T1 = "speech"
    T2 = "hitl_action"
    T3 = "autonomous_reversible"
    T4 = "bounded_irreversible"


class Capability(Enum):
    READ
    THINK
    SPEAK
    ACT_REVERSIBLE
    ACT_IRREVERSIBLE


class GateDenialReason(Enum):  # S9 срез 2
    NONE
    THROTTLE_REVOKED  # временный отзыв права по ThrottlePlan (A-мин)
    MISSING_CAPABILITY
    TIER_EXCEEDED
    HITL_REQUIRED


@dataclass(frozen=True)
class GateDecision:
    allowed: bool
    reason: str
    denial: GateDenialReason = GateDenialReason.NONE  # структурная причина


class CapabilityGate:
    def __init__(self, max_tier=CapabilityTier.T1, *, granted=None) -> None: ...
    def request(self, req: ActionRequest) -> GateDecision: ...
    def grant(self, capability: Capability) -> None: ...
    def revoke(
        self, capability: Capability, *, reason: GateDenialReason | None = None
    ) -> None: ...
```

Единая точка side-effect (ADR-0005 §9). Проверки по порядку: требуемые
`capabilities ⊆ granted` → tier ≤ max_tier → необратимое требует HITL-токена.
Fail-safe deny в каждом случае. Гранулярные права (S4-долг) позволяют, напр.,
под throttle сохранить `SPEAK`, отозвав `THINK` (дорогой инициативный LLM).
Речь (T1, обратимая) проходит через gate для аудита; внешних необратимых
действий на S4 нет.

**Структурная причина отказа (S9 срез 2–3):** `GateDecision.denial` отличает
временный отзыв права (`revoke(..., reason=THROTTLE_REVOKED)` по A-мин) от
постоянного (`MISSING_CAPABILITY`, `TIER_EXCEEDED`, `HITL_REQUIRED`). `grant`
сбрасывает записанную причину. `ProbeResult.denied`/`denied_reason` →
`ActuationResult.deferred = (denied_reason is THROTTLE_REVOKED)` →
`ExecutorOutcome.last_deferred` → `GoalDirector._defer` (ADR-0017). `THROTTLE_REVOKED`
выбирается, только если **все** недостающие права отозваны по throttle; при
смешанном отказе (throttle + постоянный) — `MISSING_CAPABILITY` (провал
попытки, не «отложить»). Успешный (озвученный) запрос по TTL не просрочивается.

## ControlChannel (control.py, S4 минимальный)

```python
@dataclass
class ControlChannel:
    loop: HostLoop
    paused: bool = False
    tick: int = 0

    def status(self) -> str: ...
    def pause(self) -> None: ...
    def resume(self) -> None: ...
    def step(self, n=1) -> int: ...
    def run(self, max_ticks=0) -> int: ...
```

Оперативный контроль (ADR-0005 §8). `step` работает и на паузе (ручное
наблюдение рефлекса); `status` переиспользует `format_status`. Расширение
(inject/set/snapshot/restore/freeze/kill) — позже.

## Fingerprint (fingerprint.py, S7-A)

Компактный числовой отпечаток прогона (VALIDATION §5), вынесенный в Core из
тестов (ADR-0010 §3, §7). Вход — строки телеметрии (`Mapping[str, Any]`, как в
JSONL), что делает отпечаток независимым от dataclass и удобным для replay.

```python
@dataclass(frozen=True)
class FProfile:
    mean: float
    std: float
    max: float


@dataclass(frozen=True)
class BehavioralFingerprint:
    f_profile: FProfile
    reflex_count: int
    stress_peaks: float
    active_fraction: float  # доля тиков с активной колонкой, [0, 1]
    resource_alarms: int
    talk_rate: float  # доля тиков с репликой, [0, 1]
    throttle_rate: float
    explore_rate: float
    initiative_rate: float

    def metric(self, name: str) -> float: ...


def behavioral_fingerprint(events) -> BehavioralFingerprint: ...
def fingerprint_distance(a, b) -> float: ...
def regression_fingerprint(events, valence_significance=1.0) -> dict[str, float]: ...
```

`behavioral_fingerprint` (чистая) собирает отпечаток; пустой вход или
отсутствие обязательного поля → `ValueError`. `fingerprint_distance` (чистая) —
среднее нормированное расстояние в [0, 1): 0 при равенстве, симметрично.
`regression_fingerprint` — историческая подробная сводка поведенческого
регресса, перенесена из тестов без изменения поведения (тест-хелпер
реэкспортирует её под прежним именем).

## Sensitivity harness (sensitivity.py, S7-A)

Формальный тест чувствительности к ручкам (ADR-0010 §3): матрица возмущений +
проверка **инвариантов направления**, а не точных значений (точные — калибровка,
BACKLOG `[S4][policy]`). Два входа: pytest-гейт (`test_sensitivity.py`) и CLI
`--sensitivity` (ADR-0010 §7).

```python
@dataclass(frozen=True)
class SensitivityCase:
    knob: str
    values: tuple[float, ...]
    metric: str  # имя метрики BehavioralFingerprint
    direction: str  # "nondecreasing" | "nonincreasing" | "bounded"


def build_sensitivity_matrix() -> tuple[SensitivityCase, ...]: ...
def check_direction(metric_values, *, direction, tol=1e-9) -> bool: ...


class SensitivityRunner:
    def __init__(self, *, ticks=120, workdir=None) -> None: ...
    def run_case(self, case, *, seed, ticks=None) -> tuple[float, ...]: ...
    def run_all(self, *, seed, ticks=None) -> list[SensitivityResult]: ...
```

`SensitivityRunner` (Shell) прогоняет `HostLoop` при каждом значении ручки,
ведя policy вручную (`select_action` + `record_policy` + `mark_spoke`, без LLM,
ADR-0007), и берёт метрику из `BehavioralFingerprint`. Прогоны детерминированы
(synthetic, fake embedder, детерминированный meter, фиксированный seed) →
одинаковый seed даёт одинаковые отпечатки. Хардкодятся ручки и диапазоны;
проверяются инварианты направления.

## Diagnostic session (diagnostic.py, probes.py, S7-C)

Диагностическая сессия (ADR-0010 §5): проба → числовой снимок → категориальный
вердикт → ветвление → журнал. **Ручки заморожены пресетом** (сессия не меняет
конфиг), вердикт — категория (не число), снимок привязан к вердикту и не
оценивается человеком. I/O инъектируется (`input_fn`/`output_fn`), журнал —
JSONL.

```python
class Verdict(Enum): MATCHES = "matches"; PARTIAL = "partial"; MISMATCH = "mismatch"
def parse_verdict(text) -> Verdict: ...
def next_probe(probe, verdict) -> str | None: ...

@dataclass(frozen=True)
class ProbeSetup: seed: int; ticks: int; messages: tuple[tuple[int, str], ...]
@dataclass(frozen=True)
class Probe: id; stage; preset; setup; question; branches; fallback
@dataclass(frozen=True)
class DiagnosticSnapshot: tick; f; valence; stress; gamma; task;
    partner_trust; partner_uncertainty; metacog_conflict; reset_level; change_kind
@dataclass(frozen=True)
class ProbeResult: probe_id; verdict; comment; snapshot; next_probe

def take_snapshot(loop) -> DiagnosticSnapshot: ...

class DiagnosticSession:
    def __init__(self, *, probes, input_fn=input, output_fn=print,
                 journal_path=None, workdir=Path(".diagnostic"),
                 loop_factory=...) -> None: ...
    def snapshot(self) -> DiagnosticSnapshot: ...
    def run_probe(self, probe) -> ProbeResult: ...
    def run(self, *, start, max_probes=0) -> list[ProbeResult]: ...
```

`probes.py` — реестр `id → Probe`: встроенное дерево S3–S6 с ветвлениями и
fallback (`default_probes`/`default_start`) и JSON-загрузчик (`load_probes`).
Порядок проб — по возрастанию стоимости (сначала дешёвые tone/attention).
`ControlChannel.snapshot()` переиспользует `take_snapshot` (единый источник
снимка). CLI: `--diagnose [--probes FILE] [--diagnose-start ID]
[--diagnose-log PATH]`.

## Behavioral chain (behavioral_chain.py, VALIDATION §7)

Поведенческий автотест хоста: проверяет **канал состояния** по звеньям, а не
«правильные ответы». Единица теста — звено; цепочка — композиция звеньев, чтобы
провал локализовался. Блок тестов S7 (отдельной стадии нет).

```python
class ReactionClass(Enum): RESPOND; SILENT; INITIATIVE; IDENTIFY_PARTNER; EXPLORE; ESCAPE_HATCH
class StateInvariant(Enum): FINITE; F_NONNEG; STRESS_NONNEG; PARTNER_BOUNDED
class IntentInvariant(Enum): GOAL_CONSISTENT; AFFECT_CONSISTENT; TASK_CONSISTENT
class ActuationInvariant(Enum): LLM_CALLED_IFF_SPEAK; RESPONSE_RETURNED; FRAME_GROUNDED
class ReplyInvariant(Enum): CLASS_MATCHES_GOAL; NONEMPTY
class ReplyClass(Enum): STATEMENT; QUESTION; EMPTY
class PreconditionKind(Enum): BORN; PRIMED; MATURED

@dataclass(frozen=True)
class Precondition:  # VALIDATION §7.8
    kind: PreconditionKind; warmup: int
    @classmethod
    def born(cls) -> Precondition: ...
    @classmethod
    def primed(cls, warmup: int) -> Precondition: ...
    @classmethod
    def matured(cls) -> Precondition: ...
    def applies_to(self, run: Precondition) -> bool: ...

@dataclass(frozen=True)
class StateView: tick; f; valence; stress; gamma; task; active_columns; drift;
    partner_trust; partner_uncertainty
@dataclass(frozen=True)
class IntentView: frame; action; state_valence; state_stress; state_task
@dataclass(frozen=True)
class ActuationView: decision; called; response; frame_goal
@dataclass(frozen=True)
class ReplyView: frame; text; reply_class

def classify_reaction(trace, *, escape_hatch=False) -> ReactionClass: ...
def check_state(view, invariants) -> tuple[str, ...]: ...
def check_intent(view, invariants) -> tuple[str, ...]: ...
def check_actuation(view, invariants) -> tuple[str, ...]: ...
def check_reply(view, invariants) -> tuple[str, ...]: ...
def intent_from_state(view, action) -> IntentView: ...
def classify_reply(text, frame) -> str: ...

@dataclass(frozen=True)
class Scenario: id; link; preset; seed; ticks; messages; expect_reaction;
    state_invariants; intent_invariants; actuation_invariants; reply_invariants;
    precondition
@dataclass(frozen=True)
class ScenarioResult: scenario; reactions; violations; intent_violations;
    actuation_violations; reply_violations; llm_calls; passed; reason;
    throttled_calls

def default_scenarios() -> tuple[Scenario, ...]: ...
def summarize(results) -> Mapping[str, object]: ...
def report_dict(results) -> dict[str, Any]: ...  # JSON-отчёт (summary + scenarios)
def operation_facts(result) -> tuple[OperationFact, ...]: ...  # декомпозиция §7.1
def observed_shares(result) -> dict[str, float]: ...  # доли наблюдаемых (без expected)
def baseline_dict(results) -> dict[str, Any]: ...  # JSON-эталон наблюдаемых долей
def compare_to_baseline(results, baseline, *, band=0.05) -> tuple[Deviation, ...]: ...

@dataclass(frozen=True)
class OperationFact: operation; count; reason; expected  # holds: count == expected

@dataclass(frozen=True)
class Deviation: scenario_id; operation; observed; baseline; band  # delta/within_band

class BehavioralChainRunner:
    def __init__(self, *, workdir=None, llm=None) -> None: ...
    def run(self, scenario) -> ScenarioResult: ...
    def run_all(self, scenarios=None, *, precondition=None) -> list[ScenarioResult]: ...
    def run_matured(self, scenarios=None) -> list[ScenarioResult]: ...
    def run_ablation(self, check) -> AblationResult: ...
    def run_ablations(self, checks=None) -> list[AblationResult]: ...

@dataclass(frozen=True)
class RecordingLlmClient:  # delegates to FakeLlmClient, records calls
    def reply(self, messages, max_tokens=256) -> str: ...
    @property
    def calls(self) -> tuple[list[dict], ...]: ...
```

`BehavioralChainRunner` (Shell) прогоняет `HostLoop` с детерминированными
ручками (preset + synthetic clock + fake embedder + `DeterministicMeter`),
ведёт policy вручную (без LLM — ADR-0007). Звено 4: при решении «говорить»
вызывается `SpeechController.respond(decision=...)` через `RecordingLlmClient`
(LLM вызван только тогда); звено 5: `classify_reply` извлекает класс ответа и
сверяется с `frame.goal`. При `policy.enabled=False` решения не принимаются
(ablation). Абсолютные значения не проверяются — только инварианты.

**Предусловия (VALIDATION §7.8).** Сценарий декларирует объём истории:
`Precondition.born()` (с нуля — ворота), `Precondition.primed(n)` (прогрев N
сообщений в том же прогоне) и `Precondition.matured()` (длинный прогон,
`long-horizon`). Для `primed(n)` первые N сообщений — прогрев: loop
прогоняется (история копится), но наблюдаемые не записываются, замер
начинается с тика следующего сообщения. `run_all(precondition=...)` оставляет
только применимые сценарии (`Precondition.applies_to`), `run_matured` — вход
длинного прогона. Предусловие — **формат прогона**, а не объект проверки:
`born/primed` проверяют исправность канала, накопление (узнавание/recall/дрейф)
— накопительный harness mature-уровня (§7.8).

Два входа, как у sensitivity: pytest-гейт (`test_behavioral_chain.py`) и CLI
`--behavioral [--behavioral-precondition born|primed|matured]
[--behavioral-warmup N] [--behavioral-json PATH] [--behavioral-baseline PATH]
[--behavioral-save-baseline PATH] [--behavioral-band F]` (ADR-0010 §7). CLI
печатает **микроотчёт** по сценарию: заголовок (id · звено · предусловие —
вердикт) и операции из `operation_facts` (число, доля от измеренных тиков,
причина, ожидаемое с ✓/✗); итог `summarize`. При `--behavioral-json` пишет
`report_dict` (сериализуемый `{"summary", "scenarios"}`); код выхода 0 без
провалов, иначе 1.

**Декомпозиция чисел (VALIDATION §7.1).** `operation_facts` разлагает прогон на
операции и делает числа интерпретируемыми: `llm_calls` выводится из числа
говорящих решений за вычетом `throttled_calls` (llm_gate), escape hatch —
отдельная операция (LLM не вызывается) и в говорящие не входит. Инварианты
показывают `expected` (точно выведенное значение), наблюдаемые — только число и
долю (калибруются по эталону, не проверяются). Пример строки:
`вызвал LLM: 125 раз (8%) — ожидаемо 125 ✓ (= 127 говорящих решений − 2 throttle)`.

**Эталон наблюдаемых (калибровка, §7.1).** `--behavioral-save-baseline PATH`
пишет снимок долей (`baseline_dict`), `--behavioral-baseline PATH` читает его и
дополняет наблюдаемые строки смещением: `эталон 42% (Δ+3%) ✓`. Полоса —
`--behavioral-band` (по умолчанию ±5%). `compare_to_baseline` сравнивает
**объединение** операций (отсутствующая = доля 0.0), ловя и появление, и
исчезновение поведения. Выход за полосу — калибровочный сигнал (§7.7), а не
провал: код выхода от него не зависит.

## Fidelity harness (behavioral_chain.py, VALIDATION §7.6)

Проверяет **преобразователь** (LLM), а не хост: сохранение сигнала, а не
«нейтральность». Абсолютные значения не проверяемы — проверяется **порядок**.

```python
class ToneAxis(Enum):
    VALENCE
    STRESS
    GOAL_SCOPE


class DistortionClass(Enum):
    NONE
    MASKING
    INVERSION
    FABRICATION


class ToneScorer(Protocol):
    def score(self, text: str, axis: ToneAxis) -> float: ...


@dataclass(frozen=True)
class LexiconToneScorer:  # deterministic polarity lexicon (CI baseline)
    def score(self, text, axis) -> float: ...


@dataclass(frozen=True)
class EmbeddingToneScorer:  # opt-in: anchors + Embedder
    embedder: Embedder

    def score(self, text, axis) -> float: ...


@dataclass(frozen=True)
class FidelityPair:
    id
    frame_a
    frame_b
    axis
    expect_ordered


@dataclass(frozen=True)
class FidelityResult:
    pair
    score_a
    score_b
    ordered
    distortion
    passed
    reason


def check_fidelity(pair, *, scorer) -> FidelityResult: ...


class FidelityHarness:
    def __init__(self, responder, *, scorer=None) -> None: ...
    def run(self, pair) -> FidelityResult: ...
    def run_all(self, pairs=None) -> list[FidelityResult]: ...
```

Классы искажения: маскирование (сигнал не читается), инверсия (знак
перевёрнут), фабрикация (сигнал добавлен). CI — детерминированный responder +
`LexiconToneScorer`; реальная LLM/эмбеддеры — opt-in. LLM-as-judge для ворот не
используется (ADR-0007).

## Sequenced reaction harness (behavioral_chain.py, VALIDATION §7.10)

Обобщает звенья 4–5 со «одной реплики/LLM-вызова» на **сложную реакцию**: одна
цель, достигаемая несколькими актуациями (текст и/или тул), цепочкой 2–3 шагов.
Шаг — актуация + исход + наблюдаемая форма результата; инвариант — «каждый
решённый шаг прошёл gate и завершился» (выводится точно, не тавтология).

```python
class StepForm(Enum): EMPTY; TEXT; TOOL
class ChainInvariant(Enum): STEP_GATED; STEP_COMPLETED; FORM_MATCHES_KIND;
    SCHEMA_MATCHES_DIM; STEP_COUNT; ARGUMENT_GROUNDED
class ArgumentGrounding(Enum): GROUNDED; EPISTEMIC; UNKNOWN

@dataclass(frozen=True)
class ChainStep: actuation; status; gated; form; data; expected_dim
@dataclass(frozen=True)
class ChainView: steps; decided; completed; tool_steps; options; expected_steps
    # prop: multi_step

def classify_step_form(*, status, text, data) -> StepForm: ...
def classify_argument(payload, options) -> ArgumentGrounding: ...
def check_chain(view, invariants) -> tuple[str, ...]: ...
def chain_shares(view) -> dict[str, float]: ...  # {"multi_step", "tool"}

@dataclass(frozen=True)
class ChainScenario: id; goal_fact; goal_value; options; facts; expected_steps;
    tool_dims  # реальное имя тула (Option.target) → длина данных
    def goal(self) -> Goal: ...
    def tree(self, *, max_depth=3) -> Node: ...

class ChainAblation(Enum): GENERATOR
@dataclass(frozen=True)
class ChainAblationCheck: id; scenario; mechanism; expect_change
@dataclass(frozen=True)
class ChainAblationResult: check; baseline_steps; ablated_steps; changed;
    passed; reason

class ChainHarness:
    def __init__(self, *, max_ticks=32) -> None: ...
    def run(self, scenario, *, max_depth=3, speak=None) -> ChainView: ...
    def run_ablation(self, check) -> ChainAblationResult: ...

def default_chain_scenarios() -> tuple[ChainScenario, ...]: ...
def default_chain_ablations() -> tuple[ChainAblationCheck, ...]: ...
```

`ChainHarness` (Shell) строит детерминированный BT из `ChainScenario`
генератором (`backward_chain`) и ведёт его `ActuatorExecutor`'ом (gated
tool-эффектор + речевой) до терминального статуса. Схема данных тула
(`tool_dims`) и ожидаемое число шагов (`expected_steps`) задаются сценарием;
аргумент tool-шага сверяется с окном (`ARGUMENT_GROUNDED` — имя тула должно
называть опцию с объявленным эффектом, fidelity-ось §7.10). Корпус покрывает
двухшаговую tool-цепочку, одношаговую и **смешанную** (speak + tool).
Ablation выключает генератор (пустое окно) — цепочка схлопывается; изменение
наблюдаемого подтверждает атрибуцию (анти-тавтология). Вход — pytest-гейт
(`test_actuation_chain.py`).

Сквозной интеграционный прогон (`TestChainIntegration`) ведёт ту же реакцию
через реальный `HostLoop.tick_actuation` (executor → `ToolEffector` →
`ProbeEffector`/gate → транспорт → данные в `completed`), включая mock-MCP
(`ProbeTransport` поверх fake-клиента) и no-op при выключенном `ActuationConfig`.

**Контракт имён (вариант A, решено).** Карта аффордансов именуется **реальными**
именами тулов (`probe`, `web_search`). Окно адресует опцию неймспейсом
(`option.id = tool:<name>`), а реальное имя вызова лежит в `Option.target` и
уходит в `Actuation.payload`; `ToolEffector` шлёт `payload` в `ProbeRequest`.
Так окно из `build_options` разрешается в probe через реальный wiring
(`to_affordances`/`default_affordances`/`ProbeTransport` не меняются).
`ChainHarness` строит карту из `option.target`, `classify_argument` сверяет
`payload` с `target` (откат на `id`), схема тула (`tool_dims`) ключуется
реальным именем. Детали — BACKLOG (S8) и VALIDATION §7.10.

## Инварианты

1. `dt > 0`; decay/интегралы в секундах.
2. `synthetic` + детерминированные каналы → replay; ресурсы — исключение.
3. `time_scale` масштабирует субъективное время (1.0 = жизнь).
4. Непрерывность: эмоциональный контур всегда включён (ADR-0006).
5. Non-finite → HostIntegrityError (fail-fast).
6. Телеметрия: 49 плоских полей (S4 + escape hatch + S8 актуации + целевой
   контур прохода 2).
7. **Рефлекс ≤ 1 тик:** критический сигнал → throttle в том же тике.
8. **Обратимость:** throttle восстанавливает базовое `k` при `active=False`;
   escape hatch сбрасывается при нормализации сигнала.
9. **Обратная совместимость:** `homeostat=None` → throttle неактивен;
   `policy_config=None`/`attention_gate=False` → контур S1–S3;
   `escape_hatch_ticks=0` → escape hatch выключен.

## Критерии приёмки (S1)

- [x] шина конкатенирует, карта сегментов непрерывна
- [x] медленный такт (period)
- [x] `tags_above_threshold` — чистая
- [x] `TickOutcome` без I/O; loop логирует
- [x] C1–C6 проходят; регресс-фингерпринт
- [x] synthetic детерминирован (с fake meter)

## Явно НЕ входит

- Реальные интеграции (datetime/psutil/MCP) — позже
- Нормировка активностей (mean по reads), разные alpha, единицы каналов,
  a-priori ошибка, вывод весов attention-гейта — отдельные шаги (ADR-0013 §9)
- Внешние действия / capability gate в полном виде (T2/HITL) — S5/S6
- Полный control channel (inject/set/snapshot/restore/freeze/kill) — позже
- Полный обход attractor/dwell рефлексом — осознанный техдолг (решение
  2026-10-04, BACKLOG `[S4][reflex]`): throttle + LLM-гейт дают наблюдаемый
  контракт; полный обход ядра — при реально тяжёлых критических операциях

## Open Questions

| Вопрос | Статус | Решение |
|---|---|---|
| Расположение провайдеров | Решено | `src/host/sources.py` |
| Карта сегментов | Решено | заложена сразу |
| Инъекция meter | Решено | `build_host_loop(config, meter)` |
| Частота heartbeat | Решено | 10 Гц (dt=0.1) |
