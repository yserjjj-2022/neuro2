# PLAN.md — S9, срез 1 (G0): мост «сообщение → time → ответ»

Реализация `stages/S9_SPEC.md` (ветка G0). Предмет — **минимальный реактивный
контур**: сообщение → интерпретатор входа → цель хоста → `tool:get_current_time`
→ результат (вектор в шину + текст в переносчик) → вторая LLM → ответ.

Порядок SDD (CONSTITUTION §5.1): SPEC → PLAN → задачи → код. SPEC подтверждён
(§13). Этот PLAN — шаг G0; ADR-0016/ADR-0017 (черновики) и карточки гипотез —
вместе с ним. Код — **после подтверждения PLAN**.

**Принцип темпа: вертикальные срезы, результат виден уже на срезе 2.** Каждый
срез заканчивается работающим (пусть и узким) контуром, тестом и демо-прогоном;
существующие 1425 тестов остаются зелёными. Слои не строятся целиком до первого
сквозного пути: сначала «счастливый путь» с fake LLM и fake probe, затем
состояние и жизненный цикл, затем ветки и наблюдаемость.

Связанные документы: `stages/S9_SPEC.md`, `BACKLOG.md` (раздел S9),
`adr/0007`, `adr/0012`, `adr/0014`, `adr/0015`, **ADR-0016** (сенсор смысла),
**ADR-0017** (A-мин: отказ gate = «отложить»), `hypotheses/H-0016a.md`,
`H-0016b.md`, `H-0016c.md`.

---

## 1. Срезы и оценки

| Срез | Что даёт (видимый результат) | Оценка |
|---|---|---|
| **1. Интерпретатор** | `src/interp/` + тесты закрытой схемы (без имён инструментов, без состояния); разбор сообщения работает в изоляции | **1–1,5 д** |
| **2. Счастливый путь** | сквозной «сообщение → time → ответ» с fake LLM и fake probe «12:00»; CLI-демо печатает время; переносчик T2.0, `RequestEnvironment` (без TTL), цель/цепочка, минимальный ход | **3–4 д** (в т.ч. T2.0 1,5–2 д) |
| **3. A-мин** | перегруз → gate deny → `deferred` (попытка не сгорает); жизненный цикл deferred: TTL, шаблон, recovery, expiry, reset; проверка (а) | **1–1,5 д** |
| **4. Ветки и наблюдаемость** | ветка «уточнить», поля телеметрии, синк документов, прогон всех тестов/ruff | **0,5–1 д** |
| **Итого** | | **5,5–8 рабочих дней** |

**Граница недели:** срезы 1–2 (рабочий контур с реальным временем на fake-LLM,
демо в CLI) укладываются в ~4–5,5 дня. Срезы 3–4 могут выйти за неделю —
это честная оценка; при нехватке времени режем §3 (T2.0) и переносим часть
среза 4, но не сдвигаем срез 2: он даёт результат первым.

---

## 2. Срез 1 — Интерпретатор (1–1,5 д)

- T1.1 `InterpConfig` в `src/config` (`enabled=False`, `window_turns=2`,
  `min_confidence=0.5`, `result_dim=4`, `result_hold_ticks=1`,
  `request_ttl_ticks=20`, `state_channel=False`).
- T1.2 `models.py`: `ActKind`, `ResultKind`, `Slot`, `InputInterpretation`
  (frozen, валидация).
- T1.3 `schema.py`: закрытая JSON-схема (`extra="forbid"`), парсинг/валидация;
  безопасный дефолт (`act="other"`, `result=None`, `confidence=0.0`).
- T1.4 `prompt.py`: детерминированный промпт по 1–2 репликам; тест «нет
  состояния хоста».
- T1.5 `interpreter.py`: `InterpLlmClient` Protocol + `InputInterpreter`
  (Shell); fake-клиент в тестах; ошибки LLM/валидации не роняют ход.
- T1.6 `src/interp/SPEC.md`, `PLAN.md`, `README.md`; строка в `SPECS.md`.
- T1.7 Тесты: `test_interp_schema.py`, `test_interp_interpreter.py` — схема,
  валидация, 100% «без имён инструментов/действий», отсутствие состояния,
  fake-LLM.

**Демо среза:** разбор сообщения «Который час?» в изоляции (fake LLM) →
`InputInterpretation(act="request", result="time_now", ...)`; тест «без имён
инструментов» зелёный.

---

## 3. Срез 2 — Счастливый путь (3–4 д, в т.ч. T2.0 1,5–2 д)

Цель среза: **сообщение → time → ответ работает end-to-end** на fake LLM и
fake probe «12:00»; CLI-демо показывает реальное время. Без TTL, шаблонов
отложенного, ветки «уточнить», A-мин (это срезы 3–4).

### 3.0 Первая задача среза — проверка `reversible` для `get_current_time`

**T4.0 (первая задача среза 2, до T2.0; 0,25 д, входит в оценку среза).**
Для A-мин нужно, чтобы аффорданс `get_current_time` в реальном `tools/list`
получил `reversible=True`. По `classify_reversible` это требует доверенного
источника (`Provenance.OFFICIAL` → `trusted=True`) и подсказки
`readOnlyHint` без `destructiveHint`. Если инструмент не помечен так, проба
потребует `ACT_IRREVERSIBLE` и HITL-токен: реальное демо упрётся в gate, а
отзыв `ACT_REVERSIBLE` ничего не изменит.

- Тест на реальном `mcp-server-time` и fake с тем же `tools/list`:
  `classify_reversible(annotations, trusted=True) is True` и аффорданс в
  `AffordanceMap`/`ProbeTransport.affordances()` имеет `reversible=True`.
- Если разметки нет — **отдельная задача конфигурации** (declarations /
  доверие к источнику: `reversible` в `IntegrationSpec`/`integrations.toml`)
  до продолжения среза 2; A-мин не считается подтверждённым до её закрытия.
- Проверить также, что `ProbeEffector.probe` передаёт `reversible` из
  аффорданса в `ActionRequest` (иначе tier T4 и HITL).

### 3.1 T2.0 — переносчик результата (1,5–2 д, 7 задач)

| # | Задача | Оценка |
|---|---|---|
| T2.0.1 | `ProbeObservation(data, text)` + адаптер tuple (`src/mcp/probe.py`); `ProbeResult.text`, `ProbeResult.denied` | 0,25 д |
| T2.0.2 | `ProbeEffector.probe` копирует `text`/`denied`; `ProbeFn` принимает `ProbeObservation`/tuple (`src/host/probe.py`) | 0,25 д |
| T2.0.3 | `ProbeTransport.__call__` → `ProbeObservation(data=hash, text=result.text)` (`src/integrations/runtime.py`) | 0,25 д |
| T2.0.4 | `ToolEffector._invoke` заполняет `ActuationResult.text`/`deferred` (`src/host/effectors.py`) | 0,25 д |
| T2.0.5 | `ResultCarrier` (или поле `RequestEnvironment`): последний успешный текст (`affordance`, `text`, `tick`) | 0,25 д |
| T2.0.6 | `IntentFrame.tool_result: str = ""` + рендер блока «Результат инструмента» (`src/speech/intent.py`); `SpeechController.respond(..., tool_result=None)` | 0,25 д |
| T2.0.7 | Тесты: fake-probe «12:00» → промпт второй LLM содержит текст; в шину только вектор; без `tool_result` поведение S3–S8 идентично; совместимость `AbEnvironment` | 0,25–0,5 д |

**Резка объёма при нехватке времени:** сначала только `get_current_time` (без
`convert_time`), `ResultCarrier` — как поле `RequestEnvironment` (без
отдельного файла), без отдельного лога результата.

### 3.2 `RequestEnvironment` — минимум для счастливого пути (0,5 д)

- T3.1 `src/host/request_environment.py`: факты `request_open`, `time_result`,
  `result_in_bus`, `reply_spoken`, `request_closed`; `open_request`,
  `submit_result`, `mark_reply_spoken`, `reset`; SignalProvider `tool_result`
  (`dim=result_dim`, `result_hold_ticks`).
- T3.2 `time_result` в простое = 1; `open_request()` → 0 (SPEC §5.1–5.2).
- T3.3 Тесты: простой не тратит попытки (`attempts` не растут, `exhausted=False`,
  `active=False`, `explore()` не подавлен); `open_request()` → цель с первой
  попытки; сегмент `tool_result` в `u(t)`.
- TTL и `close_request` — **в срезе 3** (здесь только открытие/результат/reset).

### 3.3 Цель, декларация, цепочка `time` (0,5 д)

- T4.1 `TIME_RESULT`, `REQUEST_OPEN`, `PreferredOutcome`, `OptionDeclaration`
  (`tool:get_current_time`: `effect=Effect(TIME_RESULT, 1.0)`,
  `guard=Guard(REQUEST_OPEN, 1.0)`) — в S9-сборке (конфиг/пресет, не в коде
  логики).
- T4.2 `backward_chain` → `Sequence(Condition(request_open), Action)`; тест на
  построение и запуск через `GoalDirector`.
- T4.3 `ToolEffector` → `ActuationResult.text`/`deferred` (из T2.0);
  `ExecutorOutcome.last_deferred` (поле добавляется здесь, используется в срезе 3).
- T4.4 Тест: fake `get_current_time` → `time_result=1` → `submit_result` →
  `result_in_bus=1` → `goal_achieved`.

### 3.4 Минимальный ход в `ChatSession` и озвучивание (1–1,5 д)

- T6.1 `IntentFrame.tool_result` + рендер; `SpeechController.respond(...,
  tool_result=None)` (из T2.0).
- T6.2 `ChatSession` S9-путь (счастливый путь): разбор → ветвление «действовать
  / не действовать» → `open_request` → тики → озвучивание с реальным
  результатом → `mark_reply_spoken` → `request_closed=1`.
- T6.5 Тесты: «12:00» в ответе (реальный текст, не выдумка); без результата
  время не выдумывается.
- T7.2 (часть) CLI: флаг S9 (например `--interp`) и сборка (fake LLM/fake
  probe по умолчанию в CI; реальный MCP — opt-in) + CLI-демо печатает время.

**Демо среза:** `--interp` + fake LLM/probe → «Который час?» → «12:00» в
ответе; тест e2e `test_s9_slice.py` (счастливый путь) зелёный.

---

## 4. Срез 3 — A-мин и жизненный цикл deferred (1–1,5 д)

- T5.1 Синхронизация gate с `ThrottlePlan` при `state_channel=True`: отзыв
  `Capability.ACT_REVERSIBLE` при `active=True`, возврат при `active=False`
  (`HostLoop`/`ChatSession` wiring).
- T4.4b `GoalDirector._defer`: отказ gate не тратит `attempts`, `exhausted` не
  выставляется, `cooldown`; `GoalAttempt.deferred`; тест. (Решение — ADR-0017.)
- T5.2 Тесты: перегруз → gate deny → инструмент не вызван (`calls` пуст) →
  `deferred`; норма → вызов проходит; `state_channel=False` → поведение
  S1–S8 идентично.
- T5.3 Проверка (а): воспроизводимый разбор (`InputInterpretation` записан),
  `state_channel=True` vs `False` → разные решения; LLM заново не вызывается;
  отчёт — «приёмка механизма».
- T3.5 TTL (`request_ttl_ticks`, стартовое 20 тиков; под throttle с
  `dt_scale=2` растягивается по реальному времени — SPEC §8.1) и
  `close_request(reason)`.
- T6.3 Deferred-жизненный цикл (SPEC §8.1): шаблон «Сейчас перегружен, отложу
  запрос.» (без LLM); повтор в пределах TTL; успех без нового ввода
  (`deferred_recovered=1`); TTL → `request_expired=1` без второго сообщения;
  новый ход → `reset`/`request_dropped=1`.
- Тесты: `test_request_environment.py` (TTL/reset), `test_goal_director.py`
  (`_defer`), `test_s9_slice.py` (перегруз/норма, recovery, expiry, reset).

**Демо среза:** при `ThrottlePlan.active=True` инструмент не вызван, оператор
видит шаблон; после нормализации — реальное время без нового ввода; при
новом ходе старый запрос не озвучивается.

---

## 5. Срез 4 — Ветки и наблюдаемость (0,5–1 д)

- T6.4 Ветка «уточнить»: `confidence < min_confidence` → без инструмента,
  `request_open=0`, вторая LLM задаёт уточняющий вопрос; тест с fake LLM.
- T7.1 Поля телеметрии §10 SPEC (`interp_*`, факты среды, `deferred*`,
  `request_expired`, `request_dropped`, `tool_result_len`, `state_channel`).
- T7.2 (остаток) CLI-демо с `configs/integrations.toml` (`time`), описание
  флагов.
- T7.3 e2e `test_s9_slice.py` на все критерии §11 SPEC.
- T8.1 `SPECS.md`, `src/host/SPEC.md`, `src/config/SPEC.md`, `README.md`,
  `BACKLOG.md` (отметить сделанное в срезе 1).
- T8.2 Прогон всех тестов (1425 + новые) + `ruff check . && ruff format .`.
- T8.3 Демо-прогон CLI с `time`; зафиксировать наблюдения для G1.

---

## 6. Файлы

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
   счастливый путь; A-мин (норма/перегруз); проверка (а); «уточнить»;
   отложенный жизненный цикл; простой не тратит попытки.
9. `adr/0016-input-interpreter-as-sensor.md`, `adr/0017-amin-gate-defer.md`
   (черновики), `hypotheses/H-0016a.md`, `H-0016b.md`, `H-0016c.md` — **в этом
   PR (G0)**.

### Изменяемые

1. `src/config/params.py` — `InterpConfig` (см. T1.1); `HostConfig.interp`.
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

## 7. Зависимости

- **Внешние:** новых нет (stdlib + `numpy`; `mcp` уже есть).
- **Внутренние:** `interp` — чистый Core + Shell-интерпретатор; `interp` **не
  импортирует `speech`** (свой `InterpLlmClient` Protocol); `host` ← `interp`
  (только типы/разбор), `core/actuation`, `config`; `speech` ← `interp`
  (только `tool_result`-строка, не интерпретатор). Циклов нет.

---

## 8. Критерии приёмки (соответствие SPEC §11)

| Критерий SPEC §11 | Срез | Задачи |
|---|---|---|
| Интерпретатор: схема, валидация, 100% без имён, вход без состояния | 1 | T1.2–T1.7 |
| Простой не тратит попытки (N тиков, `active=False`, `explore()` не подавлен) | 2 | T3.1–T3.3 |
| `tool:get_current_time` в окне, цепочка, вызов через `ProbeEffector` | 2 | T4.1–T4.4 |
| Переносчик T2.0: текст доходит до второй LLM, в шину только вектор | 2 | T2.0.1–T2.0.7 |
| `RequestEnvironment`: факты, `request_closed`, включение в `u(t)` | 2 | T3.1–T3.3 |
| Счастливый путь e2e: «12:00» в ответе; CLI-демо | 2 | T6.1–T6.2, T6.5, T7.2 |
| A-мин: отзыв `ACT_REVERSIBLE`, deny, `deferred`, попытка не сгорает | 3 | T5.1–T5.2, T4.4b |
| Жизненный цикл deferred: шаблон, TTL, recovery, expiry, reset | 3 | T3.5, T6.3 |
| Проверка (а): воспроизводимый разбор, `state_channel` True/False | 3 | T5.3 |
| Ветка «уточнить» | 4 | T6.4 |
| Телеметрия §10 SPEC | 4 | T7.1 |
| Существующие тесты зелёные, ruff чист | 4 | T8.2 |

---

## 9. Риски и запасные варианты

- **`get_current_time` не получает `reversible=True`** (нет `readOnlyHint`/
  `destructiveHint` в `tools/list` или источник не доверен) → проба требует
  `ACT_IRREVERSIBLE`/HITL, реальное демо упирается в gate, а отзыв
  `ACT_REVERSIBLE` ничего не меняет. Первая задача среза 2 (T4.0) проверяет это
  на реальном и fake `tools/list`; при отсутствии разметки — отдельная задача
  конфигурации (declarations / доверие к источнику) до продолжения среза.
- **MCP `time` в окружении не поднимается** (npx/uvx, сеть) → fake-probe с
  текстом «12:00» для CI; реальный MCP — opt-in демо; критерий приёмки не
  блокируется.
- **Реальная LLM недоступна** → fake LLM для интерпретатора и озвучивания в
  CI; реальная — opt-in.
- **T2.0 выходит за бюджет** → резка §3.1 (только `get_current_time`, без
  отдельного файла `ResultCarrier`); срез 2 всё равно даёт e2e.
- **Срезы 3–4 не влезают в неделю** → честно фиксируем: срезы 1–2 дают рабочий
  контур, 3–4 переносим; порядок приоритетов — A-мин (срез 3) раньше
  телеметрии/синка (срез 4).
- **`time_result` в простое ломает существующие сценарии** → среда только при
  `InterpConfig.enabled=True`; при `False` контур S1–S8 идентичен (инвариант 7).
- **Расхождение с `AbEnvironment`/тестами S8** → адаптер tuple в `ProbeFn`;
  существующие тесты не меняют контракт.

---

## 10. Границы (что не делаем в срезе 1)

См. SPEC §12: weather, аргументы, анализ результатов, gold-корпус, harness (в),
A-политика, H-0016a/b/c, steering, обучение, память интерпретатора, цепочка
`tool → speak` в BT.
