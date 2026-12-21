# PLAN.md — S9, срез 1 (G0): мост «сообщение → time → ответ»

Реализация `stages/S9_SPEC.md` (ветка G0). Предмет — **минимальный реактивный
контур**: сообщение → интерпретатор входа → цель хоста → `tool:get_current_time`
→ результат (вектор в шину + текст в переносчик) → вторая LLM → ответ.

Порядок SDD (CONSTITUTION §5.1): SPEC → PLAN → задачи → код. SPEC подтверждён
(§13). Этот PLAN — шаг G0; ADR-0016 (черновик) и карточки гипотез — вместе с
ним. Код — **после подтверждения PLAN**.

Принцип темпа: **вертикальные срезы с тестом и демо**; каждый шаг даёт
проверяемый результат, существующие 1425 тестов остаются зелёными.

Связанные документы: `stages/S9_SPEC.md`, `BACKLOG.md` (раздел S9),
`adr/0007`, `adr/0012`, `adr/0014`, `adr/0015`, **ADR-0016** (черновик),
`hypotheses/H-0016a.md`, `H-0016b.md`, `H-0016c.md`.

---

## 1. Оценка T2.0 (переносчик результата) — до кода

**Задача T2.0:** текст результата `time` доходит до второй LLM; в шину идёт
только вектор. Оценка — **1,5–2 рабочих дня** (6–8 атомарных задач).

| # | Задача | Оценка |
|---|---|---|
| T2.0.1 | `ProbeObservation(data, text)` + адаптер tuple (`src/mcp/probe.py`); `ProbeResult.text`, `ProbeResult.denied` | 0,25 д |
| T2.0.2 | `ProbeEffector.probe` копирует `text`/`denied`; `ProbeFn` принимает `ProbeObservation`/tuple (`src/host/probe.py`) | 0,25 д |
| T2.0.3 | `ProbeTransport.__call__` → `ProbeObservation(data=hash, text=result.text)` (`src/integrations/runtime.py`) | 0,25 д |
| T2.0.4 | `ToolEffector._invoke` заполняет `ActuationResult.text`/`deferred` (`src/host/effectors.py`) | 0,25 д |
| T2.0.5 | `ResultCarrier` (или поле `RequestEnvironment`): последний успешный текст (`affordance`, `text`, `tick`) | 0,25 д |
| T2.0.6 | `IntentFrame.tool_result: str = ""` + рендер блока «Результат инструмента» (`src/speech/intent.py`); `SpeechController.respond(..., tool_result=None)` | 0,25 д |
| T2.0.7 | Тесты: fake-probe «12:00» → промпт второй LLM содержит текст; в шину только вектор; без `tool_result` поведение S3–S8 идентично; совместимость `AbEnvironment` | 0,25–0,5 д |

**Резка объёма при нехватке времени:** сначала только `get_current_time`
(без `convert_time`), `ResultCarrier` — как поле `RequestEnvironment` (без
отдельного файла), без отдельного лога результата.

---

## 2. Файлы

### Новые

1. `src/interp/__init__.py`, `models.py`, `schema.py` (валидация), `prompt.py`
   (Core); `interpreter.py` (Shell, `InterpLlmClient` Protocol).
2. `src/interp/SPEC.md`, `PLAN.md`, `README.md` (CONSTITUTION §5.1; строка в
   `SPECS.md`).
3. `src/host/request_environment.py` — `RequestEnvironment` (Environment +
   SignalProvider `tool_result`), TTL, `ResultCarrier` (или внутри).
4. `src/tests/test_interp_schema.py` — Core: схема, валидация, 100% тест «без
   имён инструментов/действий», отсутствие состояния во входе.
5. `src/tests/test_interp_interpreter.py` — Shell: fake LLM, ошибки/дефолт.
6. `src/tests/test_result_carrier.py` — переносчик T2.0.
7. `src/tests/test_request_environment.py` — факты, `time_result` в простое,
   TTL, reset, сегмент `tool_result`.
8. `src/tests/test_s9_slice.py` — сквозной e2e (fake LLM + fake probe):
   запрос → time → ответ; A-мин (норма/перегруз); проверка (а); «уточнить»;
   отложенный жизненный цикл; простой не тратит попытки.
9. `adr/0016-input-interpreter-as-sensor.md` (черновик), `hypotheses/H-0016a.md`,
   `H-0016b.md`, `H-0016c.md` — **в этом PR (G0)**.

### Изменяемые

1. `src/config/params.py` — `InterpConfig` (`enabled=False`, `window_turns=2`,
   `min_confidence=0.5`, `result_dim=4`, `result_hold_ticks=1`,
   `request_ttl_ticks=20`, `state_channel=False`); `HostConfig.interp`.
2. `src/config/__init__.py`, `src/config/SPEC.md`.
3. `src/mcp/probe.py` — `ProbeObservation`, `ProbeResult.text`, `.denied`.
4. `src/host/probe.py` — `ProbeFn`, копирование `text`/`denied`.
5. `src/integrations/runtime.py` — `ProbeTransport` возвращает `ProbeObservation`.
6. `src/host/effectors.py` — `ToolEffector._invoke` → `text`/`deferred`.
7. `src/host/executor.py` — `ExecutorOutcome.last_deferred`.
8. `src/host/goal_director.py` — `_defer` (отказ gate не тратит попытку);
   `GoalAttempt.deferred`.
9. `src/host/loop.py` — синхронизация gate с `ThrottlePlan` при
   `state_channel`; среда/провайдер; поля телеметрии.
10. `src/speech/intent.py` — `IntentFrame.tool_result`; рендер.
11. `src/speech/controller.py` — `respond(..., tool_result=None)`.
12. `src/speech/chat.py` — S9-путь хода (интерпретатор → среда → тики →
    озвучивание; `request_closed`; deferred-шаблон; reset на новом ходе).
13. `src/telemetry/models.py`, `logger.py`, `SPEC.md` — поля §10 SPEC.
14. `src/__main__.py` — флаги/сборка S9 (env, `InterpConfig`, fake/real LLM),
    CLI-демо.
15. `SPECS.md`, `src/host/SPEC.md`, `README.md`, `BACKLOG.md` — синк.

## 3. Зависимости

- **Внешние:** новых нет (stdlib + `numpy`; `mcp` уже есть).
- **Внутренние:** `interp` — чистый Core + Shell-интерпретатор; `interp` **не
  импортирует `speech`** (свой `InterpLlmClient` Protocol); `host` ← `interp`
  (только типы/разбор), `core/actuation`, `config`; `speech` ← `interp`
  (только `tool_result`-строка, не интерпретатор). Циклов нет.

---

## 4. Порядок работ (атомарные задачи)

### Шаг 0. ADR-0016 (черновик) + карточки гипотез — **этот PR**

- T0.1 ADR-0016: интерпретатор — сенсор смысла (закрытая схема, без имён
  инструментов, без состояния хоста); решение (цель/план/инструмент) — за
  хостом; уточняет ADR-0007, не правит его.
- T0.2 `hypotheses/H-0016a.md` — динамический исход из сообщения (P1).
- T0.3 `hypotheses/H-0016b.md` — выбор между инструментами (P1, метод — вектор
  ↔ описание инструмента, без цепочки).
- T0.4 `hypotheses/H-0016c.md` — состояние внутри целевого контура (вариант B,
  P1, вне Must).

### Шаг 1. `src/interp/` — Core + Shell (срез 1)

- T1.1 `InterpConfig` в `src/config` (дефолт `enabled=False`).
- T1.2 `models.py`: `ActKind`, `ResultKind`, `Slot`, `InputInterpretation`
  (frozen, валидация).
- T1.3 `schema.py`: закрытая JSON-схема (`extra="forbid"`), парсинг/валидация;
  безопасный дефолт (`act="other"`, `result=None`, `confidence=0.0`).
- T1.4 `prompt.py`: детерминированный промпт по 1–2 репликам; тест «нет
  состояния хоста».
- T1.5 `interpreter.py`: `InterpLlmClient` Protocol + `InputInterpreter`
  (Shell); fake-клиент в тестах; ошибки LLM/валидации не роняют ход.
- T1.6 `src/interp/SPEC.md`, `PLAN.md`, `README.md`; строка в `SPECS.md`.
- T1.7 Тесты: схема, валидация, 100% «без имён инструментов/действий»,
  отсутствие состояния, fake-LLM.

### Шаг 2. Переносчик результата (T2.0) — см. §1

- T2.0.1–T2.0.7 (оценка 1,5–2 дня).

### Шаг 3. `RequestEnvironment` (боевая среда)

- T3.1 `src/host/request_environment.py`: факты `request_open`, `time_result`,
  `result_in_bus`, `reply_spoken`, `request_closed`; `open_request`,
  `submit_result`, `mark_reply_spoken`, `close_request`, `reset`; TTL
  (`request_ttl_ticks`); SignalProvider `tool_result` (`dim=result_dim`,
  `result_hold_ticks`).
- T3.2 `time_result` в простое = 1; `open_request()` → 0 (SPEC §5.1–5.2).
- T3.3 Тесты: простой не тратит попытки (`attempts` не растут, `exhausted=False`,
  `active=False`, `explore()` не подавлен); `open_request()` → цель с первой
  попытки; сегмент `tool_result` в `u(t)`; TTL; reset.
- T3.4 Wiring: `build_host_loop(environment=...)`, провайдер в шину при
  `InterpConfig.enabled`.

### Шаг 4. Цель, декларация, цепочка `time`

- T4.1 `TIME_RESULT`, `REQUEST_OPEN`, `PreferredOutcome`, `OptionDeclaration`
  (`tool:get_current_time`: `effect=Effect(TIME_RESULT, 1.0)`,
  `guard=Guard(REQUEST_OPEN, 1.0)`) — в S9-сборке (конфиг/пресет, не в коде
  логики).
- T4.2 `backward_chain` → `Sequence(Condition(request_open), Action)`; тест на
  построение и запуск через `GoalDirector`.
- T4.3 `ToolEffector` → `ActuationResult.text`/`deferred`; `ExecutorOutcome.
  last_deferred`.
- T4.4 `GoalDirector._defer`: отказ gate не тратит `attempts`, `exhausted` не
  выставляется, `cooldown`; `GoalAttempt.deferred`; тест.
- T4.5 Тест: реальный (fake) `get_current_time` → `time_result=1` →
  `submit_result` → `result_in_bus=1` → `goal_achieved`.

### Шаг 5. A-мин (канал состояния)

- T5.1 Синхронизация gate с `ThrottlePlan` при `state_channel=True`: отзыв
  `Capability.ACT_REVERSIBLE` при `active=True`, возврат при `active=False`
  (`HostLoop`/`ChatSession` wiring).
- T5.2 Тесты: перегруз → gate deny → инструмент не вызван (`calls` пуст) →
  `deferred`; норма → вызов проходит; `state_channel=False` → поведение
  S1–S8 идентично.
- T5.3 Проверка (а): воспроизводимый разбор (`InputInterpretation` записан),
  два режима канала → разные решения; LLM заново не вызывается; отчёт —
  «приёмка механизма».

### Шаг 6. Озвучивание и S9-ход (Shell)

- T6.1 `IntentFrame.tool_result` + рендер; `SpeechController.respond(...,
  tool_result=None)` (из T2.0).
- T6.2 `ChatSession` S9-путь: разбор → ветвление (§3.4 SPEC) → `open_request` →
  тики → озвучивание с реальным результатом → `mark_reply_spoken` →
  `request_closed=1`.
- T6.3 Deferred-жизненный цикл (§8.1 SPEC): шаблон «Сейчас перегружен, отложу
  запрос.» (без LLM); повтор в пределах TTL; успех без нового ввода
  (`deferred_recovered=1`); TTL → `request_expired=1` без второго сообщения;
  новый ход → `reset`/`request_dropped=1`.
- T6.4 Ветка «уточнить»: `confidence < min_confidence` → без инструмента,
  `request_open=0`, вторая LLM задаёт уточняющий вопрос; тест.
- T6.5 Тесты: «12:00» в ответе (реальный текст, не выдумка); при deny —
  выдуманного времени нет.

### Шаг 7. Телеметрия и CLI

- T7.1 Поля телеметрии §10 SPEC (`interp_*`, факты среды, `deferred*`,
  `request_expired`, `request_dropped`, `tool_result_len`, `state_channel`).
- T7.2 CLI: флаг S9 (например `--interp`) и сборка (env, fake/real LLM,
  `configs/integrations.toml` для `time`); CLI-демо печатает реальное время.
- T7.3 Тест e2e на собранном хосте (`test_s9_slice.py`): все критерии §11 SPEC.

### Шаг 8. Синк документов и G1

- T8.1 `SPECS.md`, `src/host/SPEC.md`, `src/config/SPEC.md`, `README.md`,
  `BACKLOG.md` (отметить сделанное в срезе 1).
- T8.2 Прогон всех тестов (1425 + новые) + `ruff check . && ruff format .`.
- T8.3 Демо-прогон CLI с `time`; зафиксировать наблюдения для G1.

---

## 5. Критерии приёмки (соответствие SPEC §11)

| Критерий SPEC §11 | Задачи |
|---|---|
| Интерпретатор: схема, валидация, 100% без имён, вход без состояния | T1.2–T1.7 |
| Простой не тратит попытки (N тиков, `active=False`, `explore()` не подавлен) | T3.1–T3.3 |
| `tool:get_current_time` в окне, цепочка, вызов через `ProbeEffector` | T4.1–T4.5 |
| Переносчик T2.0: текст доходит до второй LLM, в шину только вектор | T2.0.1–T2.0.7 |
| `RequestEnvironment`: факты, `request_closed`, включение в `u(t)` | T3.1–T3.4 |
| A-мин: отзыв `ACT_REVERSIBLE`, deny, `deferred`, попытка не сгорает | T5.1–T5.2 |
| Жизненный цикл deferred: шаблон, TTL, recovery, expiry, reset | T6.3 |
| Ветка «уточнить» | T6.4 |
| Проверка (а): воспроизводимый разбор, `state_channel` True/False | T5.3 |
| CLI-демо с `time` | T7.2–T7.3 |
| Существующие тесты зелёные, ruff чист | T8.2 |

---

## 6. Риски и запасные варианты

- **MCP `time` в окружении не поднимается** (npx/uvx, сеть) → fake-probe с
  текстом «12:00» для CI; реальный MCP — opt-in демо; критерий приёмки не
  блокируется.
- **Реальная LLM недоступна** → fake LLM для интерпретатора и озвучивания в
  CI; реальная — opt-in.
- **T2.0 выходит за бюджет** → резка §1 (только `get_current_time`, без
  отдельного файла `ResultCarrier`).
- **`time_result` в простое ломает существующие сценарии** → среда только при
  `InterpConfig.enabled=True`; при `False` контур S1–S8 идентичен (инвариант 7).
- **Расхождение с `AbEnvironment`/тестами S8** → адаптер tuple в `ProbeFn`;
  существующие тесты не меняют контракт.

---

## 7. Границы (что не делаем в срезе 1)

См. SPEC §12: weather, аргументы, анализ результатов, gold-корпус, harness (в),
A-политика, H-0016a/b/c, steering, обучение, память интерпретатора, цепочка
`tool → speak` в BT.
