# src/interp — интерпретатор входа (S9, срез 1)

Сенсор смысла (ADR-0016): последние 1–2 реплики текста → закрытая схема
(`act`, `result`, `slots`, `confidence`). Не называет инструменты и действия,
не получает состояние хоста; решение — за хостом.

```python
from src.interp import FakeInterpLlmClient, InputInterpreter

interp = InputInterpreter(
    FakeInterpLlmClient(
        '{"act": "request", "result": "time_now", '
        '"slots": [{"role": "time_phrase", "span": "который час"}], '
        '"confidence": 0.9}'
    ),
    window_turns=2,
    min_confidence=0.5,
)
result = interp.interpret(["Который час?"])
# InputInterpretation(act=ActKind.REQUEST, result=ResultKind.TIME_NOW, ...)
```

Подробности — `SPEC.md`, `PLAN.md`, `stages/S9_SPEC.md` §3.
