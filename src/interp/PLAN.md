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
