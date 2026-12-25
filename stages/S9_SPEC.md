# SPEC.md — S9, срез 1 (G0): мост «сообщение → time → ответ»

Статус: **G0 подтверждён (2026-12-21)**; правки G0 внесены (§13). Ветка:
`docs/s9-g0-confirm` (от `main`). Стадия S9 — спринт «мост сообщение →
состояние → действие» (ворота G0–G2, `BACKLOG.md`). Этот документ описывает
**только срез 1**: сообщение оператора → интерпретатор входа → цель хоста →
вызов `time` → результат → ответ.

Связанные документы:
- `BACKLOG.md` — раздел S9 (решения, границы спринта, A-мин, H-0016a/b/c)
- `BUILD_ROADMAP.md`, `VALIDATION.md` — порядок стадий и ворота
- `CONSTITUTION.md` — SDD, FC/IS, тесты, стиль
- ADR-0004 (FC/IS), ADR-0007 (LLM — актюатор, не планировщик),
  ADR-0012 (секвенирование актуаций, окно, результат в шину),
  ADR-0014 (целевой контур), ADR-0015 (pragmatic),
  **ADR-0016** (черновик: интерпретатор как сенсор смысла, уточняет ADR-0007),
  **ADR-0017** (черновик: A-мин — отказ gate = «отложить»)

---

## 1. Открытый вопрос Q1 (первый пункт, подтверждён): переносчик результата `time` → вторая LLM

### 1.1 Что есть в коде сейчас

| Место | Что происходит | Что теряется |
|---|---|---|
| `src/host/probe.py` | `ProbeFn = Callable[[Affordance], tuple[float, ...]]`; `_mock_probe` возвращает вектор нулей | текст результата не входит в контракт |
| `src/integrations/runtime.py` | `ProbeTransport.__call__` вызывает `client.call_tool` и возвращает `hash_text_to_vector(result.text, dim)` | `ToolResult.text` (`src/mcp/client.py`) хешируется и теряется |
| `src/mcp/probe.py` | `ProbeResult.data: tuple[float, ...]` — вектор для шины | текстового поля нет |
| `src/host/effectors.py` | `ToolEffector._invoke` → `ActuationResult(status, result.data, reason=...)` | `ActuationResult.text` не заполняется |
| `src/speech/controller.py` | `SpeechController.respond` строит `IntentFrame` из `user_text`, аффекта, прецедентов | результата инструмента в промпте нет |
| `src/host/loop.py` | `ExecutorOutcome.completed` возвращается, но в `u(t)` не подаётся | ADR-0012 §7 «результат в шину» в runtime не реализован |

### 1.2 Вопрос

Как **текст** результата `time` попадает во вторую LLM (озвучивание) и чем он
отличается от **сигнала на шине**?

### 1.3 Предлагаемое решение (минимальное)

Один источник — `ProbeResult` — два **разных** канала: числовой (шина) и
текстовый (речь). Смешивать их нельзя.

1. **`ProbeObservation`** (frozen, `src/mcp/probe.py`):
   ```python
   @dataclass(frozen=True)
   class ProbeObservation:
       data: tuple[float, ...] = ()   # проекция для шины
       text: str = ""                 # сырой текст результата
   ```
   `ProbeFn = Callable[[Affordance], ProbeObservation | tuple[float, ...]]` —
   адаптер принимает и прежний tuple (совместимость тестов/`AbEnvironment`).
2. **`ProbeTransport.__call__`** (`src/integrations/runtime.py`) возвращает
   `ProbeObservation(data=hash_text_to_vector(result.text, dim), text=result.text)`:
   текст сохраняется как есть, вектор — проекция для шины.
3. **`ProbeResult`** получает `text: str = ""` (аддитивно, дефолт пустой);
   `ProbeEffector.probe` копирует `observation.text`.
4. **`ToolEffector._invoke`** кладёт `result.text` в `ActuationResult.text`
   (поле уже есть в контракте, сейчас используется только речью).
5. **`ResultCarrier`** (Shell, `src/host/result_carrier.py` или поле
   `RequestEnvironment`): хранит последний успешный текстовый результат
   инструмента (`affordance`, `text`, `tick`, `status`) и отдаёт его Shell'у
   (ChatSession) для озвучивания. Заполняется по `ExecutorOutcome.completed`
   (`status == SUCCESS`), очищается при новом запросе/ходе.
6. **`SpeechController.respond(..., tool_result: str | None = None)`**:
   при наличии `tool_result` в промпт второй LLM добавляется блок
   «Результат инструмента: `<text>`» с инструкцией опираться на него для
   факта. `IntentFrame` (Core) получает аддитивное поле `tool_result: str = ""`
   (дефолт — совместимость S3–S8); рендер — в `render_messages`.
7. **Шина**: в `u(t)` идёт **только** `data` (вектор) — через сегмент
   `tool_result` (`ToolResultFeed`, см. §6). `text` в шину не подаётся и в
   `u(t)` не входит.

### 1.4 Чем текст отличается от сигнала на шине

| | Сигнал на шине | Переносчик (текст) |
|---|---|---|
| Носитель | `tuple[float, ...]` фиксированной длины (`interp.result_dim`, дефолт 4) | строка — сырой вывод MCP-тула |
| Кто создаёт | `hash_text_to_vector` (Shell) | `ToolResult.text` (`MCPClient`, `ToolResult`) |
| Куда идёт | сегмент `tool_result` → `u(t)` → колонки / F / γ | `ResultCarrier` → `SpeechController` → вторая LLM |
| Семантика | нет: хеш необратим, текст не восстановить | есть: фактическое время |
| Потребитель | аффективный контур (Core) | речевой актюатор и метрика (в) |
| Влияние на F | да (через шину) | нет напрямую |
| Метрика (в) | не применима | эталон «реальный результат против выдуманного» |

**Вывод:** сигнал шины нужен аффективному контуру (хост «чувствует» результат
как число); текст нужен второй LLM и проверке (в). Это разные вещи, и
преобразование одного в другое (или обратно) не предусматривается.

### 1.5 Отдельная задача среза 2 и её оценка (до начала кода)

Новый `probe_fn` с текстовым результатом — **отдельная задача T2.0** внутри
среза 2, а не побочная правка:

- контракт `ProbeObservation` + адаптер tuple (Core/типы);
- `ProbeTransport` (текст + вектор), `ProbeResult.text`, `ProbeEffector`;
- `ToolEffector` → `ActuationResult.text`;
- `ResultCarrier` + `SpeechController.respond(tool_result=...)` + `IntentFrame`;
- тесты: fake-probe с текстом «12:00» → промпт второй LLM содержит текст;
  в шину уходит только вектор; без `tool_result` поведение S3–S8 идентично.

Предварительная оценка: **~1–2 рабочих дня** (6–8 атомарных задач, включая
тесты и совместимость `AbEnvironment`). Точная оценка — в PLAN до начала кода;
если оценка выходит за бюджет среза — режем объём (например, сначала только
`get_current_time`, без `convert_time`).

---

## 2. Назначение и границы среза 1

**Срез 1 (Must):** минимальный реактивный контур

```
сообщение «Который час?»
  → интерпретатор входа (первая LLM, закрытая схема)
  → хост решает: действовать / отложить / уточнить
  → tool:get_current_time (MCP time, через gate)
  → результат в шину (вектор) + текст в переносчик
  → вторая LLM озвучивает ответ с реальным временем
  → «запрос закрыт»
```

**Доказываем:**
- связку «запрос → действие → ответ» на одном инструменте `time`;
- **A-мин**: влияние **гомеостатического** состояния (ресурсы/батарея/CPU →
  `ThrottlePlan` → отзыв `ACT_REVERSIBLE` → gate deny → «отложить») на решение
  «действовать / отложить»;
- отсутствие выдуманного результата: ответ строится по реальному тексту
  инструмента; при отказе gate инструмент не вызывается.

**Не доказываем (честная граница утверждения):**
- влияние **аффективного** состояния (F, valence, stress) на решение —
  A-политика (`select_action` перед запуском) вынесена в P1 после пилота;
- выбор между инструментами (H-0016b), динамический исход из сообщения
  (H-0016a), состояние внутри целевого контура (H-0016c) — вне Must;
- weather, аргументы (город), анализ результатов, harness проверки (в) — не в
  этом срезе.

В отчёте G1/G2 формулировка строго: «доказано влияние **гомеостатического**
состояния; влияние аффективного — не проверялось».

**Как читать проверку (а).** Режим «без состояния» — это `state_channel=False`
(канал A-мин выключен). Тогда проверка (а) доказывает, что **проводка канала
работает и детерминирована**: при перегрузе с включённым каналом хост
откладывает, без канала — запускает. Это **приёмка механизма**, а не открытие,
что «состояние влияет на действие»: с выключенным каналом сравниваются два
режима одного механизма. Сквозной проход без хоста (режим (2)) — отдельно для
проверки (в), не для (а).

---

## 3. Вход: интерпретатор (закрытая схема)

### 3.1 Модуль `src/interp/` (вход хоста, не речь)

- **Core:** `models.py` (типы), `schema.py`/`validate.py` (чистая валидация и
  разбор JSON), `prompt.py` (детерминированный текст промпта).
- **Shell:** `interpreter.py` — вызов LLM через инъецированный
  `InterpLlmClient` Protocol; ошибки LLM/валидации → безопасный дефолт, не
  роняют ход.
- **Не зависит от `speech`:** свой Protocol, без импорта `speech.llm`.
  Адаптер к реальному LLM — в Shell (обёртка над `build_llm_client`/`LlmClient`).
- Флаг `InterpConfig.enabled` по умолчанию `False` (контур S1–S8 идентичен).
  Реальный LLM — только opt-in; в CI — детерминированный fake.

### 3.2 Вход

Только **последние 1–2 реплики текстом** (окно `interp_window_turns`, дефолт 2;
в `src/config`). **Состояние хоста входом не является:** F, valence, γ, активная
специализация/аттрактор, цель, память, модель партнёра — не подаются. История
диалога — вход, состояние — нет.

### 3.3 Выход — закрытая схема

```json
{
  "act": "request | statement | correction | cancel | other",
  "result": "time_now | null",
  "slots": [{"role": "time_phrase", "span": "который час"}],
  "confidence": 0.0
}
```

- `act` — тип речевого акта; `result` — **семантический** нужный результат из
  закрытого словаря (в срезе 1 осмыслен только `time_now`), **не** имя
  инструмента и не действие; `slots` — фрагменты с ролями (подстрока входа);
  `confidence` ∈ [0, 1].
- В выходе **нет идентификаторов инструментов и действий**: схема закрыта
  (`extra="forbid"`), полей `tool`/`action`/`function`/`name` нет; тест на
  корпусе — 100% выходов без имён инструментов/действий.
- Валидация: неизвестный `act`/`result`, `confidence` вне [0, 1], `span` не
  подстрока входа → `InterpError` → безопасный дефолт
  (`act="other"`, `result=None`, `confidence=0.0`).

### 3.4 Решения хоста по разбору

| Условие | Решение | Действие |
|---|---|---|
| `act=request`, `result=time_now`, `confidence ≥ min_confidence` | **действовать** | `request_open := 1`, `time_result := 0`, цепочка на `tool:get_current_time` |
| `act=request`, `result=time_now`, `confidence < min_confidence` | **уточнить** | без инструмента; вторая LLM задаёт уточняющий вопрос (тест — в приёмке §11) |
| `act=statement/correction/cancel/other` или `result=None` | **не действовать** | обычный речевой путь S3/S4 |
| сбой LLM/валидации интерпретатора | **деградация** | без инструмента; обычный речевой путь + телеметрия ошибки |

`min_confidence` — в `src/config` (стартовое значение 0.5, калибровка после
пилота). Интерпретатор **не решает** и **не планирует** — решение за хостом
(ADR-0007, ADR-0016).

---

## 4. Состояние и канал A-мин (Must)

### 4.1 A-мин: `ThrottlePlan` → gate → «отложить»

- Источник состояния — уже существующий `ThrottlePlan` (`HostLoop.step_once`):
  `active=True` при критическом сигнале гомеостаза (порог
  `HomeostasisConfig.reflex_threshold = 0.9`, сетпоинты `battery/resources/cpu`).
- **Новых порогов нет.**
- При `ThrottlePlan.active=True` Shell **отзывает** `Capability.ACT_REVERSIBLE`
  у gate зондирования (`probe_effector.gate`); при `active=False` —
  **возвращает**.
- Включается флагом среза (`InterpConfig.state_channel=True`, дефолт `False`);
  при `False` поведение S1–S8 идентично (обратимость).
- Речевой gate (`speech/chat.py`) не затрагивается: A-мин — про право вызова
  инструмента.

### 4.2 `GoalDirector`: отказ gate по throttle = «отложить», прочие = «провал»

Сейчас любой отказ gate в `ProbeEffector.probe` даёт `success=False`,
`ToolEffector` → `Failure`, `GoalDirector._finish_failed` тратит
`max_attempts` и уходит в `exhausted`. Но отказы gate разной природы: отзыв
права под `ThrottlePlan.active` — временный (ожидание нормализации);
`MISSING_CAPABILITY`, `TIER_EXCEEDED`, `HITL_REQUIRED` — постоянные, их
повторять до TTL бессмысленно. «Отложить» — только для первого случая.

Минимальные аддитивные изменения:
- **структурная причина отказа:** `GateDecision` несёт код причины
  (`GateDenialReason`: `NONE`, `THROTTLE_REVOKED`, `MISSING_CAPABILITY`,
  `TIER_EXCEEDED`, `HITL_REQUIRED`); строка `reason` остаётся для аудита;
  `CapabilityGate` помнит причину отзыва права (`revoke(..., reason=...)`):
  при `ThrottlePlan.active=True` — `THROTTLE`, при `active=False` — `grant`
  (причина сбрасывается); статически не выданное право — `MISSING_CAPABILITY`;
- `ProbeResult.denied: bool = False` — `True` при любом отказе gate
  (`GateDecision.allowed == False`), не при отказе сервиса/ошибке транспорта;
  `ProbeResult.denied_reason: GateDenialReason | None`;
- `ActuationResult.deferred: bool = False` — `ToolEffector` ставит
  `deferred = (result.denied_reason == THROTTLE_REVOKED)`; только это —
  «отложить»; прочие отказы gate → `_finish_failed` (попытка тратится);
- `ExecutorOutcome` несёт `last_deferred: bool = False`;
- `GoalDirector`: при терминальном провале с `deferred=True` — `_defer()`:
  `_running=False`, `_tree=None`, **`attempts` не увеличивается**, `exhausted`
  не выставляется, `cooldown = cooldown_ticks` (анти-дребезг); `GoalAttempt`
  получает `deferred: bool = False` и `reason="deferred (throttle)"`.
  На следующем тике, если throttle нормализовался, gate снова разрешает — цель
  перезапускается штатно.
- Шаблон оператору «Сейчас перегружен, отложу запрос.» — **только** для
  `THROTTLE_REVOKED`; при постоянном отказе gate шаблон не выдаётся (обычный
  провал попытки).

### 4.3 Проверка (а): вклад состояния

- Разбор **записывается и воспроизводится** при разных состояниях; LLM заново
  **не вызывается** (иначе шум модели подмешивается в оценку вклада состояния).
- Одно и то же понимание (`act=request`, `result=time_now`, `confidence ≥
  min_confidence`), два режима канала состояния:
  - **норма / `state_channel=False`:** gate разрешает → инструмент вызван →
    реальный результат в ответе; `request_closed=1`;
  - **перегруз / `state_channel=True`:** `ThrottlePlan.active=True` → gate
    отзывает `ACT_REVERSIBLE` → инструмент **не вызван** (транспорт не тронут)
    → `deferred`, шаблон; `request_closed=0`.
- Сценарий C6 «ресурсный перегруз» уже есть и детерминирован. Отчёт: это
  **приёмка механизма** (проводка + детерминизм), а не утверждение «состояние
  влияет» (см. §2).

---

## 5. Цель, факты и цепочка

### 5.1 Факты (реестр открыт; имена стабильны)

| Факт | Смысл | Кто выставляет |
|---|---|---|
| `request_open` | интерпретатор выделил исполнимый запрос (`act=request`, `result=time_now`, `confidence ≥ min_confidence`) | Shell (ChatSession) при разборе: `open_request()` |
| `time_result` | **«цель `time_result` удовлетворена»**: `1`, когда **открытого запроса нет** (цель простаивает, попытки не тратятся) **или** `get_current_time` вернул успех; `0` — пока запрос открыт и результата ещё нет | `RequestEnvironment.observe`/`open_request`/`submit_result` |
| `result_in_bus` | вектор результата включён в `u(t)` (шина прочитала сегмент `tool_result`) | `RequestEnvironment.read` на тике включения |
| `reply_spoken` | вторая LLM сформировала и выдала ответ | Shell после успешного `respond` |
| `request_closed` | `result_in_bus == 1` **и** `reply_spoken == 1` (при открытом запросе; без запроса — `0`, не отчёт) | `RequestEnvironment.observe` |

**Семантика `time_result` (важно — исправление G0).** Цель `PreferredOutcome(
TIME_RESULT, target=1.0)` не должна простаивать без открытого запроса: иначе
`GoalDirector` каждый тик выбирает её, `Condition(request_open)` проваливается
(«not launched»), `_finish_failed` тратит `max_attempts`, наступает `exhausted`,
а счётчик сбрасывается только по изменению `time_result` — настоящий запрос
после простоя может не запуститься; кроме того, `active` постоянно подавляет
S6 `explore()`. Поэтому:

- **нет открытого запроса** → `observe()` отдаёт `time_result=1.0` (цель
  выполнена, `select_goal` → `None`, попытки не тратятся, `active=False`);
- **`open_request()`** → `request_open=1`, `time_result=0` (цель выбрана,
  `Condition(request_open)` проходит, цепочка запускается);
- **`submit_result(...)`** (успех инструмента) → `time_result=1`;
- **`reset()` / TTL истёк / новый ход** → запрос закрывается, `request_open=0`,
  `time_result=1` (снова «нет запроса»);
- **отказ gate (deferred)** → `request_open=1`, `time_result=0` до истечения
  TTL или успеха (см. §8.1).

Тест приёмки: «N тиков без запроса → `attempts` не растут, `exhausted=False`,
`goal_director.active=False`, `explore()` не подавлен; после `open_request()`
цель запускается с первой попытки».

### 5.2 Цель и декларация опции

```python
TIME_RESULT = Fact("time_result", description="Цель time_result удовлетворена.")
REQUEST_OPEN = Fact("request_open", description="Запрос на time открыт.")

outcomes = (PreferredOutcome(TIME_RESULT, target=1.0),)
declarations = (
    OptionDeclaration(
        option_id="tool:get_current_time",
        effect=Effect(TIME_RESULT, value=1.0),
        guard=Guard(REQUEST_OPEN, threshold=1.0),
    ),
)
```

- `TIME_RESULT` — **цель-исход «запрос закрыт результатом или запроса нет»**:
  `RequestEnvironment.observe` возвращает `time_result=1.0` при отсутствии
  открытого запроса и после успешного `submit_result`; `open_request()`
  сбрасывает его в `0.0`. Так `select_goal` даёт `None` в простое (попытки не
  тратятся, S6 `explore()` не подавлен) и выбирает цель только при открытом
  запросе.

- Инструмент: интеграция `time` (`mcp-server-time`), MCP-тул
  `get_current_time`; в окне опций — `Option.id="tool:get_current_time"`,
  `Option.target="get_current_time"` (payload для `ProbeRequest`).
- `convert_time` в срезе 1 декларации не имеет и в цепочку не входит
  (выбор между инструментами — H-0016b).
- `backward_chain` от `time_result` даёт
  `Sequence(Condition(request_open), Action tool:get_current_time)` —
  одна актуация (вызов инструмента).

### 5.3 Речь — шаг Shell, не часть BT-цепочки среза 1

Цель `GoalDirector` в срезе 1 — `time_result` (получение результата
инструмента). Речь (вторая LLM) выполняется Shell'ом (ChatSession) после
результата, существующим путём `SpeechController.respond(...,
tool_result=...)`. `request_closed` — композитный факт среды (результат в
шине + ответ произнесён), критерий успеха среза и телеметрии; он **не**
является целью `GoalDirector` в срезе 1.

Почему так: речевой эффектор (`ActuationKind.SPEAK`) в продакшене не подключён
к `executor` (`attach_speech` вызывается только в тестах), а цепочка
`tool → speak` в BT требует отдельной интеграции речевого эффектора и
разделения путей речи. Это расширение (не срез 1); при желании владеть речью в
целевом контуре — отдельный шаг после G0.

---

## 6. Боевая реализация `Environment`

Сейчас `Environment` — только тестовая (`AbEnvironment`); в runtime
`goal.enabled` требует среды, но `__main__` её не создаёт и `goal.enabled` не
включает. Срез 1 вводит **боевую** среду.

**`RequestEnvironment`** (Shell, `src/host/request_environment.py`):

```python
class RequestEnvironment:
    """Снимок фактов запроса + провайдер сегмента tool_result."""

    def observe(self) -> Mapping[str, float]: ...  # request_open, time_result,
                                                   # result_in_bus, reply_spoken,
                                                   # request_closed
    def open_request(self) -> None: ...            # request_open=1, time_result=0,
                                                   # сброс прошлого результата
    def submit_result(self, text: str, data: tuple[float, ...], tick: int) -> None: ...
    def mark_reply_spoken(self) -> None: ...
    def close_request(self, *, reason: str) -> None: ...  # "ttl"|"reset"|"new"
    def reset(self) -> None: ...                   # новый ход (закрывает открытый запрос)

    # SignalProvider (сегмент tool_result)
    tag = "tool_result"
    category = SignalCategory.EXTEROCEPTIVE
    dim = interp.result_dim        # дефолт 4
    period = 1
    def read(self, tick: int, now: float) -> SignalSource: ...
```

- `submit_result` сохраняет текст в `ResultCarrier` и вектор в буфер;
  `time_result := 1`.
- `read(tick, now)` возвращает вектор в течение `result_hold_ticks` (дефолт 1)
  тика(ов) начиная со следующего после `submit_result`, затем нули; в тике
  включения в `u(t)` выставляет `result_in_bus := 1`.
- `request_closed` в `observe` = `1.0 if request_open and result_in_bus and
  reply_spoken else 0.0`.
- `open_request()` ставит `request_open=1`, `time_result=0`, сбрасывает
  `result_in_bus`/`reply_spoken` и запоминает тик открытия; `close_request`
  (TTL/новый ход) ставит `request_open=0`, `time_result=1`, `request_closed=0`.
- TTL (`request_ttl_ticks`) проверяется в `observe`/`read` по текущему тику;
  истечение → `close_request(reason="ttl")` + телеметрия `request_expired=1`.
- Создаётся Shell'ом (`_run_chat`/S9-wiring), передаётся в
  `build_host_loop(environment=env)` (как `Environment` для `GoalDirector`) и
  добавляется в шину как провайдер `tool_result` (когда `InterpConfig.enabled`).
- Среда — единственный источник фактов целевого контура в runtime; никаких
  тестовых веток в `GoalDirector`/`HostLoop` под S9.

**`ToolResultFeed`** (или `RequestEnvironment.read` как провайдер): результат
актуации → сегмент `tool_result` шины на следующем тике (ADR-0012 §7). Для
replay событие `submit_result` (текст/вектор/тик) пишется в телеметрию; при
детерминированном fake-транспорте прогон воспроизводим.

---

## 7. Определение «запрос закрыт»

**`request_closed = 1` тогда и только тогда, когда одновременно выполнены два
условия (при открытом запросе):**

1. **Результат в шине:** вектор результата `get_current_time` включён в `u(t)`
   (шина прочитала сегмент `tool_result`; факт `result_in_bus=1`). Текст при
   этом лежит в `ResultCarrier` — он не является сигналом шины.
2. **Ответ произнесён:** вторая LLM сформировала непустой ответ и он выдан
   (`reply_spoken=1`; `SpeechController.respond` вернул текст, gate речи
   разрешил).

Если хотя бы одно условие не выполнено — `request_closed=0`. Без открытого
запроса `request_closed=0` (не отчёт: закрывать нечего). При отказе gate
(A-мин) инструмент не вызывается, `time_result=0`, `result_in_bus=0`,
`request_closed=0`; ответ не должен содержать выдуманного времени (см. §8.1).

---

## 8. Поток одного хода (end-to-end)

В режиме S9 (`InterpConfig.enabled=True`), новый ввод оператора:

1. **Разбор (Shell, вне тика):** `InputInterpreter.interpret(window)` по
   последним 1–2 репликам. Результат валидируется закрытой схемой.
2. **Ветвление:**
   - *действовать* → `env.open_request()`; прогнать тики (`_advance_loop`);
   - *уточнить* → без инструмента; вторая LLM задаёт уточняющий вопрос;
   - *не действовать / сбой* → обычный речевой путь S3/S4.
3. **Тики (действовать):**
   - `GoalDirector.tick` → цель `time_result` → `backward_chain` →
     `tool:get_current_time` → `ToolEffector` → `ProbeEffector.probe` → gate →
     `probe_fn` (MCP `get_current_time` или fake).
   - **Gate deny (A-мин):** `ToolEffector` → `deferred`; `GoalDirector` →
     `_defer` (попытка не сгорает); инструмент не вызван; `request_open`
     остаётся открытым (можно повторить на следующем тике/ходе).
   - **Успех:** `time_result=1`; `ResultCarrier` получает текст; `submit_result`
     кладёт вектор в сегмент; на следующем тике `u(t)` включает его →
     `result_in_bus=1`; `GoalDirector` фиксирует достижение.
4. **Озвучивание (Shell):** если `ResultCarrier` содержит текст —
   `SpeechController.respond(..., tool_result=text)` (вторая LLM; gate речи —
   как в S4). **Policy S4 в S9-ходах не участвует:** ветки «действовать»,
   «уточнить» и озвучивание отложенного результата (`pump()`) вызывают
   `SpeechController.respond` напрямую, без `_decide_goal`/`select_action`;
   хост не может решить промолчать по policy. В срезе 1 ходы S9 обходят
   policy S4; управление через policy — после пилота. Успех →
   `env.mark_reply_spoken()` → `request_closed=1` (фиксируется в журнале
   сразу, `event_kind="state"`); вывод ответа.
5. **Если результата нет:** не выдумывать время; при deferred — короткий
   детерминированный шаблон (без LLM) и жизненный цикл §8.1; телеметрия
   фиксирует причину.

### 8.1 Жизненный цикл отложенного запроса (deferred)

Отказ gate (A-мин) — не провал, а **отложенный запрос** с ограниченным сроком
жизни:

- **TTL.** `InterpConfig.request_ttl_ticks` (стартовое значение 20 тиков,
  в `src/config`, калибровка после пилота). Считается от `open_request()`.
  **Важно:** TTL считается в тиках, а под throttle `dt_scale=2` (см.
  `HomeostasisConfig.throttle_dt_scale`) шаг времени вдвое больше, поэтому по
  реальному времени отложенный запрос живёт вдвое дольше (20 тиков ≈ 4 с при
  `dt=0.1` и `dt_scale=2` против 2 с в норме). Это осознанно: TTL — в
  субъективных тиках хоста, а не в секундах; при калибровке после пилота
  учитывать масштаб.
  Пока запрос открыт и TTL не истёк, `time_result=0`, `request_open=1`, и
  `GoalDirector` повторяет цепочку на каждом тике (с `cooldown_ticks`
  анти-дребезгом). Инструмент не вызывается, пока gate отказывает.
- **Что видит оператор при отказе.** Только при `THROTTLE_REVOKED` в том же
  ходе — короткий детерминированный шаблон без LLM (в стиле escape hatch):
  «Сейчас перегружен, отложу запрос.» Телеметрия: `deferred=1`,
  `deferred_notice=1`. Выдуманного времени в ответе нет. При постоянном отказе
  gate (`MISSING_CAPABILITY`, `TIER_EXCEEDED`, `HITL_REQUIRED`) шаблон
  «перегружен» не выдаётся — это провал попытки (см. §4.2).
- **Успех в пределах TTL.** Ресурсы нормализовались → gate разрешает →
  инструмент вызван → `time_result=1` → `submit_result` → `result_in_bus=1` →
  вторая LLM озвучивает реальный результат (даже без нового ввода) →
  `reply_spoken=1` → `request_closed=1`. Телеметрия: `deferred_recovered=1`.
- **Истечение TTL.** `close_request(reason="ttl")`: `request_open=0`,
  `time_result=1` (цель снова «выполнена», попытки не тратятся),
  `request_closed=0`; телеметрия `request_expired=1`. Дополнительного
  сообщения оператору нет (он уже предупреждён при отказе).
- **Новый ход.** Перед разбором нового ввода `env.reset()`: любой открытый
  запрос закрывается без результата (старый отложенный результат **не**
  озвучивается в новом ходе), `request_open=0`, `time_result=1`,
  `result_in_bus=0`, `reply_spoken=0`; телеметрия `request_dropped=1`, если
  запрос был открыт. Новый ввод разбирается с нуля.
- **Сбой/уточнение/не-действие** закрывают ход без открытого запроса
  (`request_open=0`, `time_result=1`).
- **Ограничение `pump()` (CLI):** `pump()` прогоняет тики без реального
  времени (без `sleep`/пейсинга) — до `request_ttl_ticks` тиков подряд за один
  вызов. Поэтому при удержанном throttle TTL истекает внутри одного вызова, и
  «успех в пределах TTL» достигается, только если ресурсы нормализуются между
  тиками (в тестах — явно). Темпирование `pump()` по реальным часам — задача
  калибровки/среза 4, не среза 3.

В тестах — детерминированные fake LLM (интерпретатор и озвучивание) и fake
`probe_fn`, возвращающий текст «12:00» и вектор; CLI-демо — с реальным
`mcp-server-time` (`--integrations configs/integrations.toml`).

---

## 9. Интерфейсы и изменения по модулям

| Модуль | Что меняется |
|---|---|
| `src/interp/` (новый) | `models.py`, `schema.py`/`validate.py`, `prompt.py` (Core); `interpreter.py` (Shell, `InterpLlmClient` Protocol) |
| `src/config/params.py` | `InterpConfig` (`enabled=False`, `window_turns=2`, `min_confidence=0.5`, `result_dim=4`, `result_hold_ticks=1`, `request_ttl_ticks=20`, `state_channel=False`) |
| `src/mcp/probe.py` | `ProbeObservation`; `ProbeResult.text`, `ProbeResult.denied`, `denied_reason` |
| `src/host/gate.py` | `GateDenialReason`; `GateDecision.denial`; `revoke(..., reason=...)` |
| `src/host/probe.py` | `ProbeFn` принимает `ProbeObservation`/tuple; `ProbeEffector.probe` копирует `text`/`denied`/`denied_reason` |
| `src/integrations/runtime.py` | `ProbeTransport` возвращает `ProbeObservation(data=..., text=...)` |
| `src/host/effectors.py` | `ToolEffector._invoke` заполняет `ActuationResult.text`/`deferred` |
| `src/host/executor.py` | `ExecutorOutcome.last_deferred` |
| `src/host/goal_director.py` | `_defer` (отказ gate не тратит попытку); `GoalAttempt.deferred` |
| `src/host/loop.py` | синхронизация gate с `ThrottlePlan` при `state_channel`; доступ к среде/провайдеру; поля телеметрии |
| `src/host/request_environment.py` (новый) | `RequestEnvironment` (Environment + SignalProvider `tool_result`) |
| `src/host/result_carrier.py` (новый) | переносчик текста результата (или поле `RequestEnvironment`) |
| `src/speech/intent.py` | `IntentFrame.tool_result: str = ""`; рендер блока результата |
| `src/speech/controller.py` | `respond(..., tool_result: str | None = None)` |
| `src/speech/chat.py` | S9-путь хода: интерпретатор → среда → тики → озвучивание; `request_closed` |
| `src/__main__.py` | флаги/сборка S9 (env, `InterpConfig`, fake/real LLM), CLI-демо |
| `src/tests/` | unit-тесты схемы/валидации/интерпретатора, переносчика, A-мин, e2e |

Все изменения — аддитивные с дефолтами, сохраняющими контур S1–S8 при
`InterpConfig.enabled=False` / `state_channel=False`.

### 9.1 T4.0: фактический результат на реальном `mcp-server-time`

Проверено на реальном `mcp-server-time` (запуск `uvx mcp-server-time`,
`provenance=OFFICIAL` в `configs/integrations.toml`): `tools/list` для
`get_current_time` отдаёт
`ToolAnnotations(read_only_hint=True, destructive_hint=False, idempotent_hint=True, open_world_hint=False)`
(те же аннотации у `convert_time` и `get_time_ago`). `classify_reversible(
annotations, trusted=True)` → **`reversible=True`**; аффорданс
`get_current_time` получает `reversible=True` и допускается к автономному
обращению через `ACT_REVERSIBLE`. Проверка — opt-in тест
`test_real_time_server_tools_list` (`KODA_TEST_REAL_TIME_MCP=1`); без
`readOnlyHint` или при недоверенном источнике — `reversible=False`
(fail-safe, ADR-0012 §4; `ToolRoute.reversible` по умолчанию `False`).

---

## 10. Телеметрия и наблюдаемость

Поля (в `TelemetryEvent`/JSONL, дефолты пустые/0 — совместимость):

- `interp_act`, `interp_result`, `interp_confidence` — выход интерпретатора;
- `request_open`, `time_result`, `result_in_bus`, `reply_spoken`,
  `request_closed` — факты среды;
- `deferred` (1/0) — отказ gate по A-мин; `deferred_notice` (1/0) — шаблон
  выдан; `deferred_recovered` (1/0) — отложенный запрос дошёл до успеха;
  `request_expired` (1/0) — истёк TTL; `request_dropped` (1/0) — закрыт новым
  ходом;
- `tool_result_len` (длина текста; сам текст — в отдельном логе результата,
  если нужен для replay/метрики (в));
- `state_channel` — признак режима A-мин;
- `event_kind` — вид события: `"tick"` (строка тика, `HostLoop.step_once`) или
  `"state"` (снимок фактов вне тика, `HostLoop.log_state`). Дефолт `"tick"`
  (совместимость со старыми журналами). Анализ по строкам (отпечатки,
  `behavioral_fingerprint`, `--behavioral-json`, метрики среза G1) берёт
  только `"tick"`, чтобы снимки `state` не удваивали ответные тики.

`interp_*` — выход последнего разбора хода; на тиках `pump()` (повтор
отложенного запроса без нового ввода) они остаются значениями прошлого хода.
Это ожидаемо: интерпретатор на `pump()` не вызывается.

Трассируемость: от `interp_*` → выбранной цели (`selected_goal`) →
`actuation_goal` → `actuation_status` → `goal_achieved` → `request_closed`.
При отказе gate — `deferred` и причина в `goal_reason`/`actuation` reason.
`request_closed=1` и `deferred_notice=1` попадают в журнал строкой
`event_kind="state"` сразу после озвучивания/шаблона (до следующего хода,
который сбрасывает запрос).

---

## 11. Инварианты и критерии приёмки (G0/G1)

**Инварианты:**
1. **FC/IS:** схема/валидация интерпретатора и факты — чистые; I/O (LLM, MCP,
   шина) — Shell. `GoalDirector`/`HostLoop` не знают про S9-специфику (кроме
   аддитивных полей `deferred`/`state_channel`).
2. **Состояние не вход интерпретатора:** в промпте нет F/valence/γ/задачи/цели/
   памяти/партнёра; тест проверяет отсутствие этих полей.
3. **Нет имён инструментов/действий в выходе интерпретатора:** тест 100% на
   корпусе; схема закрыта.
4. **LLM — не планировщик:** интерпретатор не называет инструмент; цель/план
   строит хост (`GoalDirector`/`backward_chain`).
5. **Нет действия без следа:** трасса выбора/отказа в телеметрии.
6. **Fail-safe deny:** отказ gate → инструмент не вызван; никакого выдуманного
   результата.
7. **Обратимость:** при `InterpConfig.enabled=False` и `state_channel=False`
   поведение и телеметрия S1–S8 идентичны (существующие тесты зелёные).
8. **Детерминизм:** fake LLM/probe/латентности → воспроизводимый прогон.

**Критерии приёмки среза 1 (для G1):**
- [ ] Интерпретатор: закрытая схема, валидация, 100% тест «без имён
      инструментов/действий», вход — только 1–2 реплики текста.
- [ ] **Простой не тратит попытки:** N тиков без открытого запроса
      (`time_result=1`, `select_goal` → `None`) → `goal_attempt` не растёт,
      `exhausted=False`, `goal_director.active=False`, S6 `explore()` не
      подавлен; после `open_request()` цель запускается с первой попытки.
- [ ] `tool:get_current_time` в окне; `backward_chain` строит цепочку по
      декларации; реальный вызов через `ProbeEffector` (fake и MCP).
- [ ] Переносчик результата (T2.0): текст `time` доходит до второй LLM; в шину
      уходит только вектор; тест «12:00» в ответе.
- [ ] `RequestEnvironment`: боевая среда; `request_closed` = `request_open` и
      `result_in_bus` и `reply_spoken`; факт включения в `u(t)` виден в
      телеметрии.
- [ ] A-мин: при `ThrottlePlan.active` gate отзывает `ACT_REVERSIBLE`,
      инструмент не вызван, `deferred`, попытка не сгорает; при нормализации —
      вызов проходит.
- [ ] **Жизненный цикл отложенного запроса (§8.1):** при отказе — шаблон
      «Сейчас перегружен, отложу запрос.»; повтор в пределах TTL; успех →
      реальный ответ без нового ввода (`deferred_recovered=1`); истечение TTL →
      `request_expired=1`, закрытие без второго сообщения; новый ход →
      `request_dropped=1`, старый результат не озвучивается.
- [ ] **Ветка «уточнить»:** `confidence < min_confidence` → инструмент не
      вызван, `request_open=0`, вторая LLM задаёт уточняющий вопрос (тест с
      fake LLM).
- [ ] Проверка (а): воспроизводимый разбор, `state_channel=True` vs `False` →
      разные решения (отложить/действовать), LLM заново не вызывается; в
      отчёте — «приёмка механизма», не «открытие».
- [ ] CLI-демо с `configs/integrations.toml` (`time`) печатает реальное время.
- [ ] Существующие тесты (1425) зелёные; новые — по модулям.

---

## 12. Явно не входит в срез 1

- weather и любые инструменты кроме `get_current_time`;
- кандидаты аргументов (город/таймзона) — H-0016b/args, P1;
- анализ результатов интерпретатора, gold-корпус, каппа Коэна — после G1;
- harness проверки (в) (исключение середины) — отдельный harness;
- A-политика (`select_action` перед запуском), H-0016a, H-0016c;
- steering, обучение по исходам, память интерпретатора, влияние состояния на
  разбор;
- цепочка `tool → speak` внутри BT и владение речью целевым контуром
  (расширение после среза 1).

---

## 13. Вопросы G0 — подтверждено (2026-12-21)

Статус: **подтверждено** (ответы ниже фиксируют SPEC среза 1).

1. **Q1 — переносчик результата (подтверждено):** да, схема §1.3
   (`ProbeObservation`/`text` → `ProbeResult.text` → `ToolEffector` →
   `ResultCarrier` → `SpeechController(tool_result=...)`; в шину — только
   вектор). Оценка T2.0 — в PLAN до кода.
2. **Q2 — режим «без состояния» (подтверждено):** для проверки (а) «без
   состояния» — это `state_channel=False` (канал A-мин выключен). Сквозной
   проход без хоста (вариант (2)) — отдельно для проверки (в), не для (а).
   Проверка (а) — приёмка механизма (детерминизм и проводка), не открытие, что
   «состояние влияет»; формулировка в отчёте — §2.
3. **Q3 — цель `GoalDirector` в срезе 1 (подтверждено):** `time_result` (одна
   актуация tool), речь — шаг Shell; `request_closed` — композитный факт
   среды. Цепочка `tool → speak` в BT — расширение после среза 1.
4. **Q4 — стартовые значения (подтверждено):** `min_confidence=0.5`,
   `window_turns=2`; без калибровки, калибровка — после G1.
5. **Q5 — размерности (подтверждено):** `result_dim=4` согласуется с
   `DEFAULT_PROBE_DIM=4`; `result_hold_ticks=1`, `request_ttl_ticks=20` —
   стартовые значения в `src/config`.

**Исправления G0, внесённые в SPEC:**
- семантика `time_result` (§5.1–5.2): цель выполнена без открытого запроса
  (`time_result=1` в простое, `open_request()` → `0`), чтобы простой не тратил
  попытки и не подавлял S6 `explore()`;
- жизненный цикл отложенного запроса (§8.1): TTL, повтор, что видит оператор,
  поведение при новом ходе;
- ветка «уточнить» — оставлена в срезе 1 и внесена в критерии приёмки (§11).
