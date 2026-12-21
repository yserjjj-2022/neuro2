# SPEC.md — src/interp

## Назначение

Интерпретатор входа (S9, срез 1; `stages/S9_SPEC.md` §3): **сенсор смысла**
(ADR-0016), а не центр рассуждения. Переводит последние 1–2 реплики текста в
**закрытую схему** (тип акта, семантический нужный результат, слоты,
уверенность). Решение (цель, план, инструмент) — за хостом.

## Вход

- Только последние `window_turns` реплик **текстом** (`InterpConfig.window_turns`,
  дефолт 2).
- **Состояние хоста входом не является:** F, valence, γ, активная
  специализация/аттрактор, цель, память, модель партнёра — не подаются.
  История диалога — вход, состояние — нет.

## Выход — закрытая схема

```json
{
  "act": "request | statement | correction | cancel | other",
  "result": "time_now | null",
  "slots": [{"role": "time_phrase", "span": "который час"}],
  "confidence": 0.0
}
```

- `act` — тип речевого акта (`ActKind`).
- `result` — семантический нужный результат (`ResultKind`; в срезе 1 —
  только `time_now`), **не** имя инструмента и не действие.
- `slots` — фрагменты входа с ролями (`Slot(role, span)`); `role` — из
  закрытого словаря `SlotRole` (`time_phrase`), `span` — подстрока входа
  (проверка без учёта регистра).
- `confidence` ∈ [0, 1].
- Схема закрыта (`additionalProperties: false` на всех уровнях); полей
  `tool`/`action`/`function`/`name` нет (`FORBIDDEN_KEYS`).
- Валидация: неизвестный `act`/`result`/`role`, `confidence` вне [0, 1], `span`
  не подстрока входа, лишние/недостающие ключи → `InterpError` → безопасный
  дефолт (`SAFE_DEFAULT`: `act=other`, `result=None`, `confidence=0.0`,
  `degraded=True`). Валидный разбор имеет `degraded=False`. Пустое окно
  реплик — не сбой: `EMPTY_INTERPRETATION` (`act=other`, `result=None`,
  `degraded=False`, LLM не вызывается).

## Публичный интерфейс

### Core (`models.py`, `schema.py`, `prompt.py`)

```python
class ActKind(str, Enum): REQUEST, STATEMENT, CORRECTION, CANCEL, OTHER
class ResultKind(str, Enum): TIME_NOW = "time_now"
class SlotRole(str, Enum): TIME_PHRASE = "time_phrase"

@dataclass(frozen=True)
class Slot: role: SlotRole; span: str

@dataclass(frozen=True)
class InputInterpretation:
    act: ActKind
    result: ResultKind | None
    slots: tuple[Slot, ...]
    confidence: float
    degraded: bool = False  # True только у SAFE_DEFAULT

SAFE_DEFAULT: InputInterpretation        # сбой: degraded=True
EMPTY_INTERPRETATION: InputInterpretation  # пустое окно: degraded=False

INTERPRETATION_JSON_SCHEMA: dict[str, Any]
FORBIDDEN_KEYS: frozenset[str]

def parse_interpretation(raw: str | Mapping[str, Any], *, input_text: str = "")
    -> InputInterpretation: ...
def to_json_dict(interpretation: InputInterpretation) -> dict[str, Any]: ...

def build_interp_messages(turns: Sequence[str], *, window_turns: int = 2)
    -> list[dict[str, str]]: ...
def operator_window(
    messages: Sequence[Mapping[str, Any]], *, window_turns: int = 2
) -> list[str]: ...  # только реплики оператора (role="user")
```

### Shell (`interpreter.py`)

```python
@runtime_checkable
class InterpLlmClient(Protocol):
    def reply(self, messages: list[dict[str, Any]], max_tokens: int = 256) -> str: ...


@dataclass(frozen=True)
class FakeInterpLlmClient:  # детерминированный payload для тестов/CI
    payload: str


class InputInterpreter:
    def __init__(
        self,
        llm: InterpLlmClient,
        *,
        window_turns: int = 2,
        min_confidence: float = 0.5,
        max_tokens: int = 128,
    ) -> None: ...
    def interpret(self, turns: Sequence[str]) -> InputInterpretation: ...
```

- `interpret` не бросает наружу: пустое окно → `EMPTY_INTERPRETATION`
  (без вызова LLM и warning); ошибка LLM/валидации → `SAFE_DEFAULT`
  (логируется warning).
- `interp` **не импортирует `src.speech`** (свой Protocol); адаптер к
  реальному LLM — в Shell среза 2.
- `min_confidence` хранится для решения хоста (срез 2); интерпретатор не
  решает и не планирует.

## Инварианты

1. **FC/IS:** `models`/`schema`/`prompt` — чистые; `interpreter` — Shell (DI).
2. **Состояние не вход:** в промпте нет F/valence/γ/задачи/цели/памяти/партнёра.
3. **Нет имён инструментов/действий:** схема закрыта, тест 100% на корпусе.
4. **LLM — не планировщик:** интерпретатор не называет инструмент.
5. **Обратимость:** флаг `InterpConfig.enabled=False` по умолчанию.
6. **Детерминизм:** промпт и fake детерминированы.

## Срез 2: цель `time_result` и декларация опции (`time_goal.py`, Core)

Чистые константы S9-сборки (не логика; `GoalDirector`/`HostLoop` S9-специфики
не знают):

```python
TIME_RESULT = Fact("time_result", ...)     # цель-исход «запрос закрыт/запроса нет»
REQUEST_OPEN = Fact("request_open", ...)   # guard опции

def time_outcomes() -> tuple[PreferredOutcome, ...]:
    # PreferredOutcome(TIME_RESULT, target=1.0)

def time_declarations() -> tuple[OptionDeclaration, ...]:
    # OptionDeclaration(option_id="tool:get_current_time",
    #                   effect=Effect(TIME_RESULT, 1.0),
    #                   guard=Guard(REQUEST_OPEN, 1.0))
```

Семантика `time_result`: `RequestEnvironment.observe()` отдаёт `1.0` в
простое и после успешного `submit_result`; `open_request()` сбрасывает в `0.0`
(`stages/S9_SPEC.md` §5.1). `backward_chain` по декларации даёт
`Sequence(Condition(request_open), Action tool:get_current_time)`.

## Срез 3: A-мин и жизненный цикл deferred (SPEC §4.2, §8.1)

- **A-мин (`state_channel=True`):** `HostLoop` при `ThrottlePlan.active`
  отзывает `Capability.ACT_REVERSIBLE` с `GateDenialReason.THROTTLE_REVOKED`,
  при нормализации возвращает право. При `state_channel=False` поведение
  S1–S8 идентично.
- **`GoalDirector._defer`:** `ExecutorOutcome.last_deferred` → попытка не
  сгорает (`attempts` не растёт, `exhausted=False`), `cooldown_ticks`,
  `GoalAttempt.deferred=True`, `reason="deferred (throttle)"`. Прочие отказы
  gate — обычный провал.
- **`RequestEnvironment`:** `request_ttl_ticks` (старт 20 тиков; под throttle
  `dt_scale=2` растягивается по реальному времени вдвое), `close_request(reason)`,
  флаги `last_expired`, `deferred_notice`, `deferred_recovered`,
  `request_dropped`.
- **`ChatSession`:** при отказе по throttle — детерминированный шаблон «Сейчас
  перегружен, отложу запрос.» (без LLM); `pump()` между ходами повторяет
  открытый запрос без нового ввода (успех → озвучивание,
  `deferred_recovered`; TTL → закрытие без второго сообщения); новый ход
  вызывает `env.reset()` (`request_dropped`).

## Ссылки

- `stages/S9_SPEC.md` §3, §5, §8.1, §9, §11; `stages/S9_PLAN.md` срезы 1–3
- ADR-0016 (интерпретатор — сенсор смысла), ADR-0017 (A-мин), ADR-0007
  (LLM — актюатор)
- `src/config/SPEC.md` (`InterpConfig`)
