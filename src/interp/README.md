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

## Срез 2: цель и декларация `time` (`time_goal.py`)

Чистые константы S9-сборки (не логика): `TIME_RESULT`, `REQUEST_OPEN`,
`time_outcomes()` → `PreferredOutcome(time_result, target=1.0)`,
`time_declarations()` → `OptionDeclaration(tool:get_current_time,
effect=Effect(time_result, 1.0), guard=Guard(request_open, 1.0))`.

```python
from src.interp.time_goal import time_declarations, time_outcomes
```

## Срез 3: A-мин и deferred

`InterpConfig.state_channel=True` → `HostLoop` отзывает `ACT_REVERSIBLE` при
`ThrottlePlan.active`; `GoalDirector._defer` не тратит попытку; `ChatSession`
выдаёт шаблон «Сейчас перегружен, отложу запрос.» и повторяет запрос через
`pump()` без нового ввода. TTL — `request_ttl_ticks` (старт 20 тиков).
Подробности — `SPEC.md` (срез 3), `stages/S9_SPEC.md` §8.1, ADR-0017.
