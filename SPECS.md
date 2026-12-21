# SPECS — реестр спецификаций проекта

Единая точка навигации: какой модуль, где его SPEC/PLAN/README и на какой
стадии он находится. Модульные спеки живут **рядом с кодом** (CONSTITUTION §5.1);
этот файл — только индекс.

Сквозные документы (не принадлежат модулю):
- [`CONSTITUTION.md`](CONSTITUTION.md) — правила проекта
- [`host_architecture_manifest.md`](host_architecture_manifest.md) — архитектура (что строим)
- [`BUILD_ROADMAP.md`](BUILD_ROADMAP.md) — порядок сборки S1–S8
- [`VALIDATION.md`](VALIDATION.md) — проверка и ворота
- [`BACKLOG.md`](BACKLOG.md) — задачи
- [`adr/`](adr/) — Architecture Decision Records (0001–0015)

---

## Реестр модулей

| Модуль | SPEC | PLAN | README | Статус | Стадия |
|---|---|---|---|---|---|
| `core/cmc` | [SPEC](src/core/cmc/SPEC.md) | [PLAN](src/core/cmc/PLAN.md) | [README](src/core/cmc/README.md) | ✅ реализовано | S1 |
| `core/energy` | [SPEC](src/core/energy/SPEC.md) | [PLAN](src/core/energy/PLAN.md) | [README](src/core/energy/README.md) | ✅ реализовано (S1) | S1 |
| `core/voting` | [SPEC](src/core/voting/SPEC.md) | [PLAN](src/core/voting/PLAN.md) | [README](src/core/voting/README.md) | ✅ реализовано | S1 |
| `core/attractors` | [SPEC](src/core/attractors/SPEC.md) | [PLAN](src/core/attractors/PLAN.md) | [README](src/core/attractors/README.md) | ✅ реализовано (опережение) | S4 |
| `core/homeostasis` | [SPEC](src/core/homeostasis/SPEC.md) | [PLAN](src/core/homeostasis/PLAN.md) | [README](src/core/homeostasis/README.md) | ✅ реализовано (S4) | S4 |
| `core/policy` | [SPEC](src/core/policy/SPEC.md) | [PLAN](src/core/policy/PLAN.md) | [README](src/core/policy/README.md) | ✅ реализовано (S4) | S4 |
| `memory` | [SPEC](src/memory/SPEC.md) | [PLAN](src/memory/PLAN.md) | [README](src/memory/README.md) | ✅ store/recall + эмбеддер/приор/роутер (S2) | S2 |
| `telemetry` | [SPEC](src/telemetry/SPEC.md) | [PLAN](src/telemetry/PLAN.md) | [README](src/telemetry/README.md) | ✅ реализовано (S1–S4 + поля S9, `event_kind`) | S1–S4/S9 |
| `mcp` | [SPEC](src/mcp/SPEC.md) | [PLAN](src/mcp/PLAN.md) | [README](src/mcp/README.md) | ✅ контракт + аффордансы + transport stdio | S1/S2/S6 |
| `integrations` | [SPEC](src/integrations/SPEC.md) | [PLAN](src/integrations/PLAN.md) | [README](src/integrations/README.md) | ✅ реализовано (реестр + MCP-транспорт stdio) | S6+ |
| `host` | [SPEC](src/host/SPEC.md) | [PLAN](src/host/PLAN.md) | [README](src/host/README.md) | ✅ реализовано (S1/S2/S4/S6/S7) | S1/S2/S4/S6/S7 |
| `config` | [SPEC](src/config/SPEC.md) | [PLAN](src/config/PLAN.md) | [README](src/config/README.md) | ✅ реализовано (S1/S2/S3/S4/S7) | S1–S4/S7 |
| `speech` | [SPEC](src/speech/SPEC.md) | [PLAN](src/speech/PLAN.md) | [README](src/speech/README.md) | ✅ реализовано (S3/S4/S7) | S3/S4/S7 |
| `interp` | [SPEC](src/interp/SPEC.md) | [PLAN](src/interp/PLAN.md) | [README](src/interp/README.md) | ✅ срезы 1–4: интерпретатор, time_goal, A-мин/deferred, «уточнить», телеметрия | S9 |
| `tm` | [SPEC](src/tm/SPEC.md) | [PLAN](src/tm/PLAN.md) | [README](src/tm/README.md) | ✅ реализовано (S5) | S5 |
| `core/selfcontrol` | [SPEC](src/core/selfcontrol/SPEC.md) | — | [README](src/core/selfcontrol/README.md) | ✅ реализовано (S6/S7) | S6/S7 |
| `core/factorization` | [SPEC](src/core/factorization/SPEC.md) | — | [README](src/core/factorization/README.md) | ✅ реализовано (S6) | S6 |
| `host/fingerprint` | — | — | — | ✅ реализовано (S7) | S7 |
| `host/sensitivity` | — | — | — | ✅ реализовано (S7) | S7 |
| `host/diagnostic` | — | — | — | ✅ реализовано (S7) | S7 |
| `host/probes` | — | — | — | ✅ реализовано (S7) | S7 |
| `host/behavioral_chain` | — | — | — | ✅ реализовано: звенья 1–5 + ablation + fidelity + предусловия + §7.10 | VALIDATION §7 |
| `config/presets` | — | — | — | ✅ реализовано (S7) | S7 |
| `core/actuation` | [SPEC](src/core/actuation/SPEC.md) | [PLAN](src/core/actuation/PLAN.md) | — | ✅ реализовано (окно/скорер/факты/эффекты/BT/генератор) | S8 |
| `host/executor` | — | — | — | ✅ реализовано (эффекторы + executor + async) | S8 |
| `host/goal_director` | — | — | — | ✅ реализовано (целевой контур в runtime) | S8 п2 |
| `config/actuation` | — | — | — | ✅ реализовано (`ActuationConfig`, дефолт off) | S8 |
| `config/goal` | — | — | — | ✅ реализовано (`GoalConfig`/`OptionDeclaration`, дефолт off) | S8 п2 |
| `tests` | — | — | [README](src/tests/README.md) | ✅ pytest (1563) | все |

SPEC стадии — `stages/S6_SPEC.md`, `stages/S6_PLAN.md`;
диагностика — `stages/S7_SPEC.md`, `stages/S7_PLAN.md`,
`stages/S7_HITL_PROTOCOL.md` (предыдущие — `stages/S5_SPEC.md`,
`stages/S5_PLAN.md`); спринт — `stages/ACTUATION_PLAN.md`
(секвенирование актуаций, S8, ✅ реализовано). Фундамент S8 (2026-10-09) —
открытое окно выбора + тотальный скорер; BT/async — надстройка. **Проход 2 S8**
(`stages/S8_PASS2_SPEC.md`/`PLAN.md`, ADR-0014/0015) замыкает целевой контур в
рабочем цикле (цель из снимка фактов, pragmatic относительно цели, жизненный
цикл исполнения; `host/goal_director.py`, `config/goal`).

**Легенда:** ✅ реализовано · 🟡 частично · ✗ не начато · ⛔ заблокировано.

---

## Порядок стадий (ADR-0005)

`S1` честные сигналы → `S2` непрерывность (память+эмбеддер) → `S3` голос ✅ →
`S4` воля ✅ (проход 1 — ворота; проход 2 — γ-барьер, gate, control,
макро-контекст; долги аудита закрыты) → `S5` социальность (ToM) ✅ (сигнатура/
узнавание/тайминг/ToM→policy, Vigilance, имена, Joint Agency) → `S6` автономия
🟡 (проход 1: selfcontrol, консолидация, EXPLORE, факторизация; проход 2 ✅:
длинный горизонт, ночной цикл, MCP-зондирование) → `S7` HITL-диагностика ✅
(harness, пресеты, дерево проб, самоотчёт сброса; ADR-0010) → `S8` секвенирование
актуаций ✅ (executive, BT, async, MCP-действие; ADR-0012;
`stages/ACTUATION_PLAN.md`) → `S8` проход 2 ✅ (целевой контур в runtime:
цель из снимка фактов, pragmatic относительно цели, жизненный цикл исполнения;
ADR-0014/0015, `stages/S8_PASS2_SPEC.md`) → `S9` мост «сообщение → состояние →
действие» ✅ срезы 1–4 (интерпретатор входа, среда запроса, A-мин/deferred,
«уточнить», телеметрия; ADR-0016/0017, `stages/S9_SPEC.md`).

Подробно — [`BUILD_ROADMAP.md`](BUILD_ROADMAP.md); ворота — [`VALIDATION.md`](VALIDATION.md).

---

## Правило добавления

Новый модуль → создать `src/<path>/SPEC.md` + `PLAN.md` + `README.md`
до кода (CONSTITUTION §5.1), затем добавить строку в таблицу выше.
