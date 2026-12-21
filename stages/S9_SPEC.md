# SPEC.md — S9, срез 1 (G0): мост «сообщение → time → ответ»

Статус: **черновик G0** (на подтверждение). Ветка: `docs/s9-g0-spec` (от `main`).
Стадия S9 — спринт «мост сообщение → состояние → действие» (ворота G0–G2,
`BACKLOG.md`). Этот документ описывает **только срез 1**: сообщение оператора →
интерпретатор входа → цель хоста → вызов `time` → результат → ответ.

Связанные документы:
- `BACKLOG.md` — раздел S9 (решения, границы спринта, A-мин, H-0016a/b/c)
- `BUILD_ROADMAP.md`, `VALIDATION.md` — порядок стадий и ворота
- `CONSTITUTION.md` — SDD, FC/IS, тесты, стиль
- ADR-0004 (FC/IS), ADR-0007 (LLM — актюатор, не планировщик),
  ADR-0012 (секвенирование актуаций, окно, результат в шину),
  ADR-0014 (целевой контур), ADR-0015 (pragmatic),
  **ADR-0016** (черновик: интерпретатор как сенсор смысла, уточняет ADR-0007)

---

## 1. Открытый вопрос Q1 (первый пункт): переносчик результата `time` → вторая LLM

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
| `act=request`, `result=time_now`, `confidence ≥ min_confidence` | **действовать** | `request_open := 1`, цепочка на `tool:get_current_time` |
| `act=request`, `result=time_now`, `confidence < min_confidence` | **уточнить** | без инструмента; вторая LLM задаёт уточняющий вопрос |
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

### 4.2 `GoalDirector`: отказ gate = «отложить», а не «провал»

Сейчас отказ gate в `ProbeEffector.probe` даёт `success=False`, `ToolEffector`
→ `Failure`, `GoalDirector._finish_failed` тратит `max_attempts` и уходит в
`exhausted`. Для A-мин это неверно: «отложить» — не провал попытки.

Минимальные аддитивные изменения:
- `ProbeResult.denied: bool = False` — `True` только при отказе gate
  (`GateDecision.allowed == False`), не при отказе сервиса/ошибке транспорта;
- `ActuationResult.deferred: bool = False` — `ToolEffector` ставит
  `deferred = result.denied`;
- `ExecutorOutcome` несёт `last_deferred: bool = False` (или `deferred` по
  последнему терминальному исходу);
- `GoalDirector`: при терминальном провале с `deferred=True` — `_defer()`:
  `_running=False`, `_tree=None`, **`attempts` не увеличивается**, `exhausted`
  не выставляется, `cooldown = cooldown_ticks` (анти-дребезг); `GoalAttempt`
  получает `deferred: bool = False` и `reason="deferred (gate deny)"`.
  На следующем тике, если throttle нормализовался, gate снова разрешает — цель
  перезапускается штатно.

### 4.3 Проверка (а): вклад состояния

- Разбор **записывается и воспроизводится** при разных состояниях; LLM заново
  **не вызывается** (иначе шум модели подмешивается в оценку вклада состояния).
- Одно и то же понимание (`act=request`, `result=time_now`, `confidence ≥
  min_confidence`), два состояния хоста:
  - **норма:** `ThrottlePlan.active=False` → gate разрешает → инструмент
    вызван → реальный результат в ответе; `request_closed=1`;
  - **перегруз:** `ThrottlePlan.active=True` → gate отзывает
    `ACT_REVERSIBLE` → инструмент **не вызван** (транспорт не тронут) → ответ
    отложен/без выдуманного времени; `request_closed=0`.
- Сценарий C6 «ресурсный перегруз» уже есть и детерминирован.

---

## 5. Цель, факты и цепочка

### 5.1 Факты (реестр открыт; имена стабильны)

| Факт | Смысл | Кто выставляет |
|---|---|---|
| `request_open` | интерпретатор выделил исполнимый запрос (`act=request`, `result=time_now`, `confidence ≥ min_confidence`) | Shell (ChatSession) при разборе |
| `time_result` | `tool:get_current_time` вернул успех (получены текст и вектор) | Shell по `ExecutorOutcome.completed` (SUCCESS) |
| `result_in_bus` | вектор результата включён в `u(t)` (шина прочитала сегмент `tool_result`) | `RequestEnvironment.read` на тике включения |
| `reply_spoken` | вторая LLM сформировала и выдала ответ | Shell после успешного `respond` |
| `request_closed` | `result_in_bus == 1` **и** `reply_spoken == 1` | `RequestEnvironment.observe` (композитный) |

### 5.2 Цель и декларация опции

```python
TIME_RESULT = Fact("time_result", description="Результат time получен.")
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
    def open_request(self) -> None: ...            # request_open=1, сброс прошлого результата
    def submit_result(self, text: str, data: tuple[float, ...], tick: int) -> None: ...
    def mark_reply_spoken(self) -> None: ...
    def reset(self) -> None: ...                   # новый ход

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
- `request_closed` в `observe` = `1.0 if result_in_bus and reply_spoken else 0.0`.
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
условия:**

1. **Результат в шине:** вектор результата `get_current_time` включён в `u(t)`
   (шина прочитала сегмент `tool_result`; факт `result_in_bus=1`). Текст при
   этом лежит в `ResultCarrier` — он не является сигналом шины.
2. **Ответ произнесён:** вторая LLM сформировала непустой ответ и он выдан
   (`reply_spoken=1`; `SpeechController.respond` вернул текст, gate речи
   разрешил).

Если хотя бы одно условие не выполнено — `request_closed=0`. При отказе gate
(A-мин) инструмент не вызывается, `time_result=0`, `result_in_bus=0`,
`request_closed=0`; ответ не должен содержать выдуманного времени (допустим
шаблон «отложено» или молчание — см. §8).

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
   `SpeechController.respond(..., tool_result=text)` (вторая LLM; gate речи и
   policy — как в S4); успех → `env.mark_reply_spoken()` →
   `request_closed=1`; вывод ответа.
5. **Если результата нет:** не выдумывать время; при deferred — шаблон
   «отложено»/молчание; телеметрия фиксирует причину.

В тестах — детерминированные fake LLM (интерпретатор и озвучивание) и fake
`probe_fn`, возвращающий текст «12:00» и вектор; CLI-демо — с реальным
`mcp-server-time` (`--integrations configs/integrations.toml`).

---

## 9. Интерфейсы и изменения по модулям

| Модуль | Что меняется |
|---|---|
| `src/interp/` (новый) | `models.py`, `schema.py`/`validate.py`, `prompt.py` (Core); `interpreter.py` (Shell, `InterpLlmClient` Protocol) |
| `src/config/params.py` | `InterpConfig` (`enabled=False`, `window_turns=2`, `min_confidence=0.5`, `result_dim=4`, `result_hold_ticks=1`, `state_channel=False`) |
| `src/mcp/probe.py` | `ProbeObservation`; `ProbeResult.text`, `ProbeResult.denied` |
| `src/host/probe.py` | `ProbeFn` принимает `ProbeObservation`/tuple; `ProbeEffector.probe` копирует `text`/`denied` |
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

---

## 10. Телеметрия и наблюдаемость

Поля (в `TelemetryEvent`/JSONL, дефолты пустые/0 — совместимость):

- `interp_act`, `interp_result`, `interp_confidence` — выход интерпретатора;
- `request_open`, `time_result`, `result_in_bus`, `reply_spoken`,
  `request_closed` — факты среды;
- `deferred` (1/0) — отказ gate по A-мин;
- `tool_result_len` (длина текста; сам текст — в отдельном логе результата,
  если нужен для replay/метрики (в));
- `state_channel` — признак режима A-мин.

Трассируемость: от `interp_*` → выбранной цели (`selected_goal`) →
`actuation_goal` → `actuation_status` → `goal_achieved` → `request_closed`.
При отказе gate — `deferred` и причина в `goal_reason`/`actuation` reason.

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
- [ ] `tool:get_current_time` в окне; `backward_chain` строит цепочку по
      декларации; реальный вызов через `ProbeEffector` (fake и MCP).
- [ ] Переносчик результата (T2.0): текст `time` доходит до второй LLM; в шину
      уходит только вектор; тест «12:00» в ответе.
- [ ] `RequestEnvironment`: боевая среда; `request_closed` = `result_in_bus` и
      `reply_spoken`; факт включения в `u(t)` виден в телеметрии.
- [ ] A-мин: при `ThrottlePlan.active` gate отзывает `ACT_REVERSIBLE`,
      инструмент не вызван, `deferred`, попытка не сгорает; при нормализации —
      вызов проходит.
- [ ] Проверка (а): воспроизводимый разбор, два состояния → разные решения
      (действовать/отложить), LLM заново не вызывается.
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

## 13. Открытые вопросы G0 (к подтверждению)

1. **Q1 (первый пункт):** переносчик результата — `ProbeObservation`/`text` +
   `ResultCarrier` + `SpeechController(tool_result=...)`; оценка T2.0 до кода
   (§1). Подтверждаем?
2. **Определение «без состояния»** для проверки (а): рекомендация — (1)
   замороженное состояние хоста на базовом уровне для режима «без»; (2)
   сквозной проход без хоста — отдельно для проверки (в). Зафиксировать в
   SPEC/PLAN (см. BACKLOG).
3. **Цель `GoalDirector` в срезе 1:** `time_result` (одна актуация tool), а
   `request_closed` — композитный факт среды; либо директор владеет и речью
   (цепочка `tool → speak`) — дороже (нужен `attach_speech` в runtime).
   Рекомендация: первое.
4. **Порог `min_confidence`** (стартовое 0.5) и окно `window_turns=2` —
   подтвердить до пилота; калибровка — после G1.
5. **`result_dim`** сегмента `tool_result` (дефолт 4) и `result_hold_ticks=1` —
   согласовать с `DEFAULT_PROBE_DIM=4` (`src/integrations/runtime.py`).
