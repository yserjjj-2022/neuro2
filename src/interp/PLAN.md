# PLAN.md — src/interp (S9, срез 1)

Реализация `stages/S9_SPEC.md` §3 (срез 1 PLAN — «Интерпретатор», 1–1,5 д).
Порядок SDD: SPEC → PLAN → задачи → код. Контур S1–S8 не затрагивается
(`InterpConfig.enabled=False`).

## Шаги

- [x] T1.1 `InterpConfig` в `src/config/params.py` (`enabled=False`,
      `window_turns=2`, `min_confidence=0.5`, `result_dim=4`,
      `result_hold_ticks=1`, `request_ttl_ticks=20`, `state_channel=False`),
      поле `HostConfig.interp`, экспорт в `src/config/__init__.py`,
      валидация, `src/config/SPEC.md`.
- [x] T1.2 `src/interp/models.py`: `ActKind`, `ResultKind`, `Slot`,
      `InputInterpretation`, `SAFE_DEFAULT`; `errors.py`: `InterpError`.
- [x] T1.3 `src/interp/schema.py`: закрытая JSON-схема, `parse_interpretation`,
      `to_json_dict`, `FORBIDDEN_KEYS`.
- [x] T1.4 `src/interp/prompt.py`: `SYSTEM_PROMPT`,
      `build_interp_messages(turns, window_turns=2)` — только реплики текстом.
- [x] T1.5 `src/interp/interpreter.py`: `InterpLlmClient` Protocol,
      `FakeInterpLlmClient`, `InputInterpreter`; ошибки → `SAFE_DEFAULT`.
- [x] T1.6 `src/interp/SPEC.md`, `PLAN.md`, `README.md`; строка в `SPECS.md`.
- [x] T1.7 Тесты: `src/tests/test_interp_schema.py`,
      `src/tests/test_interp_interpreter.py`, `src/tests/test_interp_config.py`.

## Проверка

- `pytest src/tests/test_interp_schema.py src/tests/test_interp_interpreter.py src/tests/test_interp_config.py`
- `ruff check src/interp src/config src/tests/test_interp_*.py`
- Существующие тесты зелёные (конфиг аддитивен, дефолты сохраняют S1–S8).

## Демо среза

Разбор «Который час?» в изоляции (fake LLM) →
`InputInterpretation(act=request, result=time_now, ...)`; тест «без имён
инструментов/действий» зелёный; вход — только 1–2 реплики текста.

---

# Срез 2 — счастливый путь (в части `src/interp`)

- [x] T4.0 Проверка `reversible` для `get_current_time`: `ToolInfo.annotations`
      (`src/mcp/client.py`), `classify_reversible(annotations,
      trusted=Provenance.OFFICIAL)` в `connect_probe_transport`
      (`src/integrations/runtime.py`), `ToolRoute.reversible` →
      `Affordance.reversible`; тесты на fake `tools/list` (OFFICIAL /
      COMMUNITY / без аннотаций) и opt-in на реальном `mcp-server-time`.
- [x] T2.0 Переносчик результата: `ProbeObservation`, `ProbeResult.text` /
      `denied` / `denied_reason`, `ProbeFn` → `ProbeObservation | tuple`,
      `ProbeTransport` возвращает текст + вектор, `ToolEffector` заполняет
      `ActuationResult.text`/`deferred`, `ResultCarrier`,
      `IntentFrame.tool_result` + блок «Результат инструмента»,
      `SpeechController.respond(tool_result=...)`.
- [x] T3.1–T3.3 `RequestEnvironment` (без TTL): факты `request_open`,
      `time_result`, `result_in_bus`, `reply_spoken`, `request_closed`;
      `open_request`/`submit_result`/`mark_reply_spoken`/`reset`; провайдер
      `tool_result` (`dim=result_dim`, `result_hold_ticks`); `time_result=1` в
      простое; тесты (`src/tests/test_request_environment.py`,
      `test_s9_slice.py`).
- [x] T4.1–T4.4 `time_goal.py` (цель, декларация, `backward_chain`); тест
      «простой не тратит попытки; `open_request()` → первая попытка»;
      сегмент `tool_result` в `u(t)`; `result_in_bus=1` → `goal_achieved`.
- [x] T6.1, T6.2, T6.5 (счастливый путь) `ChatSession`: интерпретатор →
      «действовать» → `open_request` → тики → озвучивание с `tool_result` →
      `mark_reply_spoken` → `request_closed=1`; без результата время не
      выдумывается; `act=other` → обычный речевой путь S3/S4.
- [x] T7.2 (часть) CLI `--interp`: `RequestEnvironment`, цель/декларация
      `time`, fake LLM/probe (по умолчанию) или реальный MCP
      (`--integrations configs/integrations.toml`).

Не входит (срезы 3–4): A-мин (`state_channel`), `_defer`, TTL/`close_request`,
шаблон «перегружен», ветка «уточнить», поля телеметрии S9.

---

# Срез 3 — A-мин и жизненный цикл deferred (в части `src/interp`)

- [x] T5.1 `HostLoop.state_channel` (из `InterpConfig.state_channel`): при
      `ThrottlePlan.active` — `revoke(ACT_REVERSIBLE,
      reason=THROTTLE_REVOKED)`, при нормализации — `grant`.
- [x] T4.4b `GoalDirector._defer`: `ExecutorOutcome.last_deferred` →
      `GoalAttempt.deferred=True`, `reason="deferred (throttle)"`; попытка не
      сгорает; `last_goal_deferred` / `consume_goal_deferred()` в `HostLoop`.
- [x] T5.2 Тесты: `test_goal_director.py::TestDeferOnThrottle` (throttle →
      инструмент не вызван, попытки не растут; `state_channel=False` → S1–S8);
      `test_s9_slice.py::TestDeferredLifecycle` (шаблон, recovery, TTL, reset).
- [x] T5.3 Проверка (а): `test_s9_slice.py::TestStateChannelAcceptance` —
      одно сообщение, `state_channel=True/False` → разные решения;
      интерпретатор вызван один раз (приёмка механизма).
- [x] T3.5 TTL (`request_ttl_ticks`, `close_request(reason)`), флаги
      `last_expired`/`deferred_notice`/`deferred_recovered`/`request_dropped`;
      тесты `test_request_environment.py::TestRequestEnvironmentLifecycle`.
- [x] T6.3 Deferred-жизненный цикл в `ChatSession`: шаблон «Сейчас перегружен,
      отложу запрос.» (без LLM, только throttle), `pump()` без нового ввода
      (recovery / expiry), `env.reset()` на новом ходе.
- [x] CLI: `--state-channel`, `--interp-overload` (демо перегруза); реальное
      MCP-демо `time` с `UV_PYTHON=.venv/bin/python` (системный Python 3.9).

Не входит (срез 4): ветка «уточнить», поля телеметрии S9 §10 SPEC, остаток
CLI-демо, e2e на все критерии §11, синхронизация документов (T8.1–T8.3).
