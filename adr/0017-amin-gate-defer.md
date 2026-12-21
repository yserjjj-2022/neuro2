# ADR-0017: A-мин — отказ gate по `ThrottlePlan` означает «отложить», а не провал

## Date
2026-12-21

## Status
Draft (срез 3 — на подтверждение)

## Context

Спринт S9 (`stages/S9_SPEC.md`) вводит **канал состояния A-мин**: при
критическом гомеостатическом сигнале (`ThrottlePlan.active=True`, порог 0.9)
gate отзывает `Capability.ACT_REVERSIBLE`, и вызов инструмента получает отказ
(`GateDecision.allowed=False`).

Это ставит **два отдельных архитектурных вопроса**, которые нельзя смешивать
с решением ADR-0016 (интерпретатор — сенсор смысла):

1. **Семантика отказа gate в `GoalDirector`.** Сейчас **любой** отказ gate
   (`ProbeResult.success=False` → `ActuationResult(status=FAILURE)` →
   `_finish_failed`) трактуется как **провальная попытка**: инкрементит
   `attempts`, при `max_attempts` уходит в `exhausted`, а счётчик сбрасывается
   только по значимому изменению факта цели. Но отказы gate бывают разной
   природы: отзыв права под нагрузкой (`ThrottlePlan`) — временный, ожидание
   нормализации; а отказ из-за уровня доступа (`max_tier`), отсутствия
   HITL-токена для необратимого действия или статически не выданного права —
   постоянный, его повторять до TTL бессмысленно. «Отложить» допустимо только
   для первого случая; для остальных отказ остаётся провалом попытки.
2. **Привязка gate к состоянию хоста.** `CapabilityGate` сейчас решает только
   по статическим правам (`granted`, `max_tier`, HITL) и от состояния хоста не
   зависит. A-мин связывает его с `ThrottlePlan`.

Ограничения: ADR-0005 §9 (fail-safe deny, единая точка side-effect), ADR-0014
(целевой контур), ADR-0015 (pragmatic), `stages/S9_SPEC.md` §4, §8.1.

## Options

1. **Оставить отказ gate как провал** — просто, но при ресурсной нагрузке
   запрос сжигает `max_attempts` и уходит в `exhausted`; после нормализации
   может не запуститься без изменения факта цели.
2. **Отдельный статус/исключение в `GoalDirector`** (выбрано): `deferred` —
   отказ gate не тратит попытку, цель остаётся открытой до TTL/нормализации.
3. **Состояние внутри целевого контура** (вариант B, H-0016c) — `GoalDirector`
   сам читает F/valence/stress. Отложено: дублирует policy S4, вне Must.

## Decision

### 1. Отказ gate по `ThrottlePlan` = «отложить» (deferred), прочие отказы = провал

- **Структурная причина отказа.** `GateDecision` (или `ProbeResult`) несёт не
  только строку `reason` для аудита, но и код причины отказа
  (`GateDenialReason`): `THROTTLE_REVOKED` — право отозвано под
  `ThrottlePlan.active`; `MISSING_CAPABILITY` — право не выдано статически;
  `TIER_EXCEEDED` — `tier > max_tier`; `HITL_REQUIRED` — необратимое действие
  без HITL-токена; `NONE` — разрешено. Строка `reason` остаётся для
  телеметрии, решение принимается по коду.
- `CapabilityGate` помнит причину отзыва права: при `ThrottlePlan.active=True`
  Shell вызывает `revoke(ACT_REVERSIBLE, reason=RevocationReason.THROTTLE)`;
  при `active=False` право возвращается (`grant`), причина сбрасывается.
  Отсутствие права, которое не было выдано статически, — `MISSING_CAPABILITY`,
  а не `THROTTLE_REVOKED`.
- `ProbeResult.denied: bool = False` — `True` при любом отказе gate
  (`GateDecision.allowed == False`), не при ошибке транспорта/сервиса; плюс
  `ProbeResult.denied_reason: GateDenialReason | None`.
- `ActuationResult.deferred: bool = False` — `ToolEffector` ставит
  `deferred = (result.denied_reason == THROTTLE_REVOKED)`. Только этот случай
  означает «отложить»; прочие отказы gate → `_finish_failed` (попытка
  тратится, как раньше).
- `ExecutorOutcome.last_deferred` пробрасывает признак.
- `GoalDirector._defer()`: при терминальном провале с `deferred=True` —
  `_running=False`, `_tree=None`, **`attempts` не увеличивается**, `exhausted`
  не выставляется, `cooldown = cooldown_ticks` (анти-дребезг). `GoalAttempt`
  получает `deferred: bool = False`, `reason="deferred (throttle)"`.
- Цель остаётся открытой (`request_open=1`, `time_result=0`) до успеха или
  истечения TTL (`close_request(reason="ttl")` → `request_open=0`,
  `time_result=1`).
- **Шаблон оператору «Сейчас перегружен, отложу запрос.» — только для
  `THROTTLE_REVOKED`.** При постоянном отказе gate (`MISSING_CAPABILITY`,
  `TIER_EXCEEDED`, `HITL_REQUIRED`) шаблон «перегружен» не выдаётся; это
  обычный провал попытки с существующей обработкой (и телеметрией причины).

### 2. Gate связан с `ThrottlePlan` (A-мин), с откатом по флагу

- При `InterpConfig.state_channel=True`: `ThrottlePlan.active=True` → Shell
  **отзывает** `Capability.ACT_REVERSIBLE` у gate зондирования
  (`probe_effector.gate`); `active=False` → **возвращает** право.
- `state_channel=False` → поведение S1–S8 идентично (канал выключен).
- Речевой gate (`speech/chat.py`) не затрагивается: A-мин — про право вызова
  инструмента, не про речь.
- Новых порогов нет: используется уже откалиброванный `HomeostasisConfig.
  reflex_threshold = 0.9` и существующий сценарий C6 «ресурсный перегруз».

### 3. Граница утверждения

Доказывается влияние **гомеостатического** состояния (ресурсы/батарея/CPU →
`ThrottlePlan`) на решение «действовать / отложить». Влияние **аффективного**
состояния (F, valence, stress) не проверяется — это A-политика (P1, после
пилота) и H-0016c. Проверка (а) при `state_channel=True` vs `False` — приёмка
механизма (проводка + детерминизм), а не открытие, что «состояние влияет».

## Consequences

### Положительные
- Отложенный запрос не сжигает попытки и дожидается нормализации; после
  нормализации инструмент вызывается штатно.
- `GoalDirector` — Shell; логика цели не читает состояние хоста: признак
  `deferred` приходит из Shell (`ExecutorOutcome.last_deferred`), без чтения
  F/stress внутри Core.
- Новых порогов нет; сценарий C6 переиспользуется.
- Обратимость: `state_channel=False` → прежний контур.

### Отрицательные
- Появляется семантика «отложить» и жизненный цикл (TTL, шаблон оператору,
  recovery/expiry/reset) — это код и тесты среза 3.
- Gate становится зависимым от состояния (через Shell), а не только от
  статических прав; нужно следить, чтобы отзыв/возврат права был обратимым.
- «Отложить» при `ThrottlePlan` — только гомеостатика; аффект остаётся за
  рамками.

### Tradeoffs
- **Провал vs отложить:** «провал» проще, но неверен для нагрузки; «отложить»
  добавляет жизненный цикл, зато честен и не тратит `max_attempts`.
- **Gate по состоянию vs состояние в Core (B):** A-мин сохраняет единую точку
  side-effect (ADR-0005 §9) и не дублирует policy; B ближе к «состоянию в
  решении», но нарушает границу и отложен (H-0016c).

## Confidence
High для «отказ gate = отложить». Средняя для стартового TTL 20 тиков
(калибровка после пилота; под throttle с `dt_scale=2` TTL растягивается по
реальному времени вдвое — см. SPEC §8.1).

## References
- `stages/S9_SPEC.md` §4 (A-мин), §8.1 (жизненный цикл deferred), §11 (приёмка)
- `stages/S9_PLAN.md` — срез 3
- ADR-0016 (интерпретатор — сенсор смысла; ссылка на этот ADR)
- ADR-0005 §9 (fail-safe deny), ADR-0012 (секвенирование актуаций),
  ADR-0014 (целевой контур), ADR-0015 (pragmatic)
- `hypotheses/H-0016c.md` (вариант B — состояние внутри целевого контура)
