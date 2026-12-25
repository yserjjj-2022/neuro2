"""ChatSession — CLI dialogue stand over the host loop (Shell).

Runs the affective loop while the operator talks. Each input becomes a
communicative message; the loop processes it event-triggered; the
SpeechController produces a reply. The LLM call happens here (not in the tick),
so a slow reply never blocks the affective contour.

Commands: ``/clear`` (drop dialogue history), ``/quit`` (exit).
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable

from src.config import PolicyConfig
from src.core.policy import Action, PartnerView, select_action
from src.core.selfcontrol import reset_self_report
from src.host.gate import (
    ActionRequest,
    Capability,
    CapabilityGate,
    CapabilityTier,
)
from src.host.loop import HostLoop
from src.host.request_environment import RequestEnvironment
from src.interp import (
    ActKind,
    InputInterpretation,
    InputInterpreter,
    ResultKind,
    operator_window,
)
from src.speech.controller import SpeechController, SpeechDecision
from src.speech.history import ConversationHistory
from src.speech.intent import (
    escape_hatch_message,
    goal_for_action,
    report_reset_intent,
)
from src.speech.status import format_status
from src.tm import JointAgency, PartnerModel, VigilanceGate

logger = logging.getLogger(__name__)

_CLEAR = "/clear"
_QUIT = "/quit"
_NAME = "/name "
# Детерминированный шаблон при отказе gate по ThrottlePlan (SPEC §8.1):
# только для THROTTLE_REVOKED, без LLM, выдуманного времени нет.
_OVERLOAD_NOTICE = "Сейчас перегружен, отложу запрос."


class ChatSession:
    """Диалоговый стенд: ввод оператора → тики → реплика хоста.

    Attributes:
        loop: Host loop (аффективный контур).
        controller: Генератор реплик.
        history: История диалога.
        input_fn: Источник ввода (инъекция для тестов).
        output_fn: Приёмник вывода (инъекция для тестов).
        ticks_per_turn: Сколько тиков прогнать на реплику (сообщение «осмыслено»).
        show_status: Печатать строку состояния перед каждой репликой (HITL).
        policy: Параметры policy (S4); None → S3-поведение (should_speak).
        gate: Capability gate (S4): единая точка аудита side-effect.
    """

    def __init__(
        self,
        loop: HostLoop,
        controller: SpeechController,
        history: ConversationHistory | None = None,
        input_fn: Callable[[str], str] = input,
        output_fn: Callable[[str], None] = print,
        ticks_per_turn: int = 3,
        show_status: bool = False,
        policy: PolicyConfig | None = None,
        gate: CapabilityGate | None = None,
        partner_model: PartnerModel | None = None,
        pause_tau_s: float = 5.0,
        clock: Callable[[], float] = time.monotonic,
        vigilance: VigilanceGate | None = None,
        joint_agency: JointAgency | None = None,
        interpreter: InputInterpreter | None = None,
        environment: RequestEnvironment | None = None,
    ) -> None:
        if ticks_per_turn < 1:
            raise ValueError(f"ticks_per_turn must be >= 1, got {ticks_per_turn}")
        self.loop = loop
        self.controller = controller
        self.history = history if history is not None else ConversationHistory()
        self.input_fn = input_fn
        self.output_fn = output_fn
        self.ticks_per_turn = ticks_per_turn
        self.show_status = show_status
        self.policy = policy
        self.gate = gate if gate is not None else CapabilityGate()
        self.partner_model = partner_model
        self.pause_tau_s = pause_tau_s
        self.clock = clock
        self.vigilance = vigilance
        self.joint_agency = joint_agency
        # S9 (срез 2): интерпретатор входа и боевая среда запроса. Оба None →
        # поведение S1–S8 идентично.
        self.interpreter = interpreter
        self.environment = environment
        self._tick = 0
        self._last_message = ""
        self._last_turn_at: float | None = None
        self._last_pause_s = 0.0

    def _advance_loop(self, message: str) -> None:
        """Прокрутить тики, подав новое сообщение (если есть)."""
        if message and self.loop.message_provider is not None:
            self.loop.message_provider = type(self.loop.message_provider)(
                embedder=self.loop.message_provider.embedder,
                messages=((self._tick, message),),
            )
            self._last_message = message
        for _ in range(self.ticks_per_turn):
            self.loop.step_once(self._tick)
            self._tick += 1

    def _handle_turn(self, user_input: str) -> bool:
        """Обработать одну реплику оператора.

        Args:
            user_input: Ввод оператора.

        Returns:
            False, если нужно завершить сессию (/quit), иначе True.
        """
        if user_input == _QUIT:
            return False
        if user_input == _CLEAR:
            self.history.clear()
            self.output_fn("[история очищена]")
            return True
        if user_input.startswith(_NAME):
            # Объявленное имя партнёра (ADR-0008 §4): символ-якорь, не выводим.
            name = user_input[len(_NAME) :].strip()
            if self.partner_model is not None and name:
                self.partner_model.set_name(name)
            self.output_fn(f"[принято имя: {name}]" if name else "[имя не задано]")
            return True
        if not user_input:
            return True

        # S9 (SPEC §8.1): новый ход закрывает открытый запрос без результата —
        # старый отложенный результат не озвучивается в новом ходе.
        if self.environment is not None and self.interpreter is not None:
            self.environment.reset()
            self.loop.consume_goal_deferred()

        # Тайминг диалога (S5): нормированная пауза с прошлой реплики.
        now = self.clock()
        pause_s = (
            0.0 if self._last_turn_at is None else max(0.0, now - self._last_turn_at)
        )
        self._last_turn_at = now
        self._last_pause_s = pause_s

        # S9 (срезы 2–4): интерпретатор входа → решение хоста
        # «действовать / уточнить» (SPEC §3.4).
        if self.interpreter is not None and self.environment is not None:
            interpretation = self._interpret_turn(user_input)
            self.environment.note_interp(
                act=interpretation.act.value,
                result=(
                    interpretation.result.value
                    if interpretation.result is not None
                    else ""
                ),
                confidence=interpretation.confidence,
            )
            if self._should_act(interpretation):
                return self._handle_s9_act(user_input, pause_s)
            if self._should_clarify(interpretation):
                return self._handle_s9_clarify(user_input, pause_s)

        self._advance_loop(user_input)
        self.history.add_user(user_input)

        outcome = self.loop.last_outcome
        f = outcome.result.f if outcome is not None else 0.0
        valence = outcome.result.valence if outcome is not None else 0.0
        stress = outcome.result.allostatic_stress if outcome is not None else 0.0
        gamma = outcome.result.gamma if outcome is not None else 0.0
        task = self._active_task()

        # ToM (S5): обновить сигнатуру партнёра по реплике (вне тика).
        partner = None
        if self.partner_model is not None:
            partner = self.partner_model.observe(
                user_input, pause_s=pause_s, valence=valence, stress=stress
            )

        # Vigilance Gate (S5): утверждение — гипотеза до подтверждения.
        # Не блокирует ответ; маркирует рассогласование с накопленным.
        claim = self.vigilance.observe(user_input) if self.vigilance else None

        # Социальная телеметрия (S5): ToM + тайминг + конфликт утверждения.
        self.loop.record_social(
            trust=partner.trust if partner is not None else 0.0,
            uncertainty=partner.uncertainty if partner is not None else 0.0,
            name=partner.name if partner is not None else "",
            pause_s=pause_s,
            claim_conflict=claim.conflict if claim is not None else 0.0,
        )

        if self.show_status:
            self.output_fn(
                format_status(
                    f=f,
                    valence=valence,
                    stress=stress,
                    gamma=gamma,
                    task=task,
                    recall_hit=self.loop.last_memory_hit,
                    drift=self.loop.last_drift,
                    channel_contrib=(
                        outcome.channel_contrib if outcome is not None else ()
                    ),
                )
            )

        # Escape hatch (S4-долг): throttle удерживается → хост сообщает о
        # перегрузке дешёвым шаблоном, не жгя дорогой LLM-вызов и не
        # оставаясь в «глухой петле». Право голоса сохраняется.
        if self.loop.escape_hatch_active:
            hatch_reply = escape_hatch_message(task=task, stress=stress)
            self.loop.mark_spoke()
            self.history.add_assistant(hatch_reply)
            self.output_fn(hatch_reply)
            return True

        # Самоотчёт сброса (S7-D): оператор спрашивает о сбросе/состоянии —
        # хост честно описывает наблюдаемый сброс (Core reset_self_report).
        # Исполнение — только через CapabilityGate (fail-safe deny).
        if report_reset_intent(user_input):
            report = reset_self_report(
                reset_level=self.loop.last_reset_level,
                change_kind=self.loop.last_change_kind,
            )
            decision = self.gate.request(
                ActionRequest(
                    name="report_reset",
                    tier=CapabilityTier.T1,
                    reversible=True,
                    reason="report_reset",
                    capabilities=frozenset({Capability.SPEAK}),
                )
            )
            if not decision.allowed:
                self.output_fn("[хост промолчал]")
                return True
            self.loop.mark_spoke()
            self.history.add_assistant(report.text)
            self.output_fn(report.text)
            return True

        goal, allow_speak, speech_decision = self._decide_goal(
            has_new_message=True, partner=partner
        )
        if not allow_speak:
            self.output_fn("[хост промолчал]")
            return True

        # Capability gate (S4): речь — T1 (обратимая), но проходит через
        # единую точку аудита side-effect (ADR-0005 §9). Гранулярные права
        # (S4-долг): ответ требует только SPEAK; инициатива/идентификация —
        # ещё и THINK (дорогой инициативный вызов LLM).
        required = {Capability.SPEAK}
        if goal in ("initiative", "identify_partner"):
            required.add(Capability.THINK)
        gate_decision = self.gate.request(
            ActionRequest(
                name="speak",
                tier=CapabilityTier.T1,
                reversible=True,
                reason=goal or "respond",
                capabilities=frozenset(required),
            )
        )
        if not gate_decision.allowed:
            self.output_fn("[хост промолчал]")
            return True

        partner_name = partner.name if partner is not None else ""
        reply = self.controller.respond(
            user_text=user_input,
            f=f,
            valence=valence,
            stress=stress,
            task=task,
            history=self.history.as_messages()[:-1],  # без текущей реплики
            new_message=True,
            goal=goal,
            partner_name=partner_name,
            decision=speech_decision,
        )
        if reply is None:
            self.output_fn("[хост промолчал]")
            return True
        self.loop.mark_spoke()
        self.history.add_assistant(reply)
        self.output_fn(reply)
        return True

    def _interpret_turn(self, user_input: str) -> InputInterpretation:
        """Разобрать вход интерпретатором (Shell, вне тика).

        Окно — последние ``window_turns`` реплик оператора (история + текущий
        ввод); состояние хоста в интерпретатор не передаётся (ADR-0016).
        """
        assert self.interpreter is not None
        window_turns = self.interpreter.window_turns
        turns = operator_window(self.history.as_messages(), window_turns=window_turns)
        return self.interpreter.interpret([*turns, user_input])

    def _should_act(self, interpretation: InputInterpretation) -> bool:
        """Решение хоста «действовать» (SPEC §3.4, счастливый путь)."""
        assert self.interpreter is not None
        return (
            interpretation.act is ActKind.REQUEST
            and interpretation.result is ResultKind.TIME_NOW
            and interpretation.confidence >= self.interpreter.min_confidence
        )

    def _should_clarify(self, interpretation: InputInterpretation) -> bool:
        """Решение хоста «уточнить» (SPEC §3.4): time_now с низкой уверенностью."""
        assert self.interpreter is not None
        return (
            interpretation.act is ActKind.REQUEST
            and interpretation.result is ResultKind.TIME_NOW
            and interpretation.confidence < self.interpreter.min_confidence
        )

    def _handle_s9_clarify(self, user_input: str, pause_s: float) -> bool:
        """S9-ход «уточнить»: без инструмента, вторая LLM задаёт вопрос.

        Запрос не открывается (``request_open=0``), время не выдумывается:
        при ``confidence < min_confidence`` хост просит уточнить запрос.
        """
        del pause_s
        env = self.environment
        assert env is not None
        self._advance_loop(user_input)
        self.history.add_user(user_input)

        outcome = self.loop.last_outcome
        f = outcome.result.f if outcome is not None else 0.0
        valence = outcome.result.valence if outcome is not None else 0.0
        stress = outcome.result.allostatic_stress if outcome is not None else 0.0
        task = self._active_task()
        gate_decision = self.gate.request(
            ActionRequest(
                name="speak",
                tier=CapabilityTier.T1,
                reversible=True,
                reason="clarify",
                capabilities=frozenset({Capability.SPEAK}),
            )
        )
        if not gate_decision.allowed:
            self.output_fn("[хост промолчал]")
            return True
        reply = self.controller.respond(
            user_text=user_input,
            f=f,
            valence=valence,
            stress=stress,
            task=task,
            history=self.history.as_messages()[:-1],  # без текущей реплики
            new_message=True,
            goal="clarify",
            partner_name="",
            decision=None,
            tool_result=None,
        )
        if reply is None:
            self.output_fn("[хост промолчал]")
            return True
        self.loop.mark_spoke()
        self.history.add_assistant(reply)
        self.output_fn(reply)
        return True

    def _handle_s9_act(self, user_input: str, pause_s: float) -> bool:
        """S9-ход «действовать»: запрос → тики → озвучивание результата.

        Счастливый путь среза 2: ``open_request`` → тики целевого контура
        (``GoalDirector`` → ``ToolEffector`` → gate → ``probe_fn``) → текст
        результата через ``ResultCarrier`` → вторая LLM с ``tool_result`` →
        ``mark_reply_spoken`` → ``request_closed=1``. Если результата нет —
        время не выдумывается (ответ без блока результата).
        """
        env = self.environment
        assert env is not None
        env.reset()
        env.open_request(tick=self._tick)
        self._advance_loop(user_input)
        # Догнать тики, чтобы вектор результата попал в u(t) (result_in_bus).
        extra = 0
        while (
            env.request_open
            and env.carrier.text
            and not env.result_in_bus
            and extra < 4
        ):
            self.loop.step_once(self._tick)
            self._tick += 1
            extra += 1
        self.history.add_user(user_input)

        outcome = self.loop.last_outcome
        f = outcome.result.f if outcome is not None else 0.0
        valence = outcome.result.valence if outcome is not None else 0.0
        stress = outcome.result.allostatic_stress if outcome is not None else 0.0
        gamma = outcome.result.gamma if outcome is not None else 0.0
        task = self._active_task()
        if self.show_status:
            self.output_fn(
                format_status(
                    f=f,
                    valence=valence,
                    stress=stress,
                    gamma=gamma,
                    task=task,
                    recall_hit=self.loop.last_memory_hit,
                    drift=self.loop.last_drift,
                    channel_contrib=(
                        outcome.channel_contrib if outcome is not None else ()
                    ),
                )
            )

        tool_result = env.carrier.text or None
        # A-мин (SPEC §8.1): отказ gate по ThrottlePlan → шаблон без LLM,
        # запрос остаётся открытым (повтор в пределах TTL, см. pump()).
        if (
            tool_result is None
            and env.request_open
            and self.loop.consume_goal_deferred()
        ):
            env.mark_deferred(notice=True)
            # «Нет действия без следа»: deferred/deferred_notice в журнале.
            self.loop.log_state()
            self.loop.mark_spoke()
            self.history.add_assistant(_OVERLOAD_NOTICE)
            self.output_fn(_OVERLOAD_NOTICE)
            return True
        gate_decision = self.gate.request(
            ActionRequest(
                name="speak",
                tier=CapabilityTier.T1,
                reversible=True,
                reason="respond",
                capabilities=frozenset({Capability.SPEAK}),
            )
        )
        if not gate_decision.allowed:
            self.output_fn("[хост промолчал]")
            return True

        reply = self.controller.respond(
            user_text=user_input,
            f=f,
            valence=valence,
            stress=stress,
            task=task,
            history=self.history.as_messages()[:-1],  # без текущей реплики
            new_message=True,
            goal="respond",
            partner_name="",
            decision=None,
            tool_result=tool_result,
        )
        if reply is None:
            self.output_fn("[хост промолчал]")
            return True
        if tool_result is not None:
            env.mark_reply_spoken()
            # «Нет действия без следа» (SPEC §11, инв. 5): фиксируем
            # request_closed=1 в журнале сразу после озвучивания.
            self.loop.log_state()
        self.loop.mark_spoke()
        self.history.add_assistant(reply)
        self.output_fn(reply)
        return True

    def pump(self, max_ticks: int | None = None) -> bool:
        """Прогнать тики отложенного запроса без нового ввода (SPEC §8.1).

        Вызывается между ходами (CLI — перед чтением ввода): пока запрос
        открыт и TTL не истёк, целевой контур повторяет цепочку на каждом
        тике. При успехе результат озвучивается сразу (``deferred_recovered``);
        при истечении TTL запрос закрывается без второго сообщения.

        Args:
            max_ticks: Ограничение тиков (None → ``request_ttl_ticks`` среды).

        Returns:
            True, если результат получен и озвучен.
        """
        env = self.environment
        if (
            env is None
            or self.interpreter is None
            or not env.request_open
            or env.reply_spoken
        ):
            return False
        limit = env.request_ttl_ticks if max_ticks is None else max_ticks
        for _ in range(limit):
            if not env.request_open or env.reply_spoken:
                break
            self.loop.step_once(self._tick)
            self._tick += 1
            if env.carrier.text and not env.reply_spoken:
                extra = 0
                while (
                    env.request_open
                    and not env.reply_spoken
                    and not env.result_in_bus
                    and extra < 4
                ):
                    self.loop.step_once(self._tick)
                    self._tick += 1
                    extra += 1
                return self._speak_deferred_result()
        return False

    def _speak_deferred_result(self) -> bool:
        """Озвучить результат отложенного запроса без нового ввода (SPEC §8.1)."""
        env = self.environment
        assert env is not None
        tool_result = env.carrier.text or None
        if tool_result is None or env.reply_spoken:
            return False
        outcome = self.loop.last_outcome
        f = outcome.result.f if outcome is not None else 0.0
        valence = outcome.result.valence if outcome is not None else 0.0
        stress = outcome.result.allostatic_stress if outcome is not None else 0.0
        task = self._active_task()
        gate_decision = self.gate.request(
            ActionRequest(
                name="speak",
                tier=CapabilityTier.T1,
                reversible=True,
                reason="tool_result",
                capabilities=frozenset({Capability.SPEAK}),
            )
        )
        if not gate_decision.allowed:
            self.output_fn("[хост промолчал]")
            return False
        reply = self.controller.respond(
            user_text=self._last_message,
            f=f,
            valence=valence,
            stress=stress,
            task=task,
            history=self.history.as_messages(),
            new_message=False,
            goal="respond",
            partner_name="",
            decision=SpeechDecision(speak=True, reason="tool_result"),
            tool_result=tool_result,
        )
        if reply is None:
            self.output_fn("[хост промолчал]")
            return False
        env.mark_reply_spoken()
        # «Нет действия без следа» (SPEC §11, инв. 5): request_closed=1.
        self.loop.log_state()
        self.loop.mark_spoke()
        self.history.add_assistant(reply)
        self.output_fn(reply)
        return True

    def _decide_goal(
        self, *, has_new_message: bool, partner: PartnerView | None = None
    ) -> tuple[str | None, bool, SpeechDecision | None]:
        """Решить речевое действие через policy (S4/S5) или S3-дефолт.

        Policy — **единственный авторитет** решения о речи (S4-долг): её
        ``SpeechDecision`` передаётся в ``SpeechController.respond``, который
        больше не вызывает ``should_speak``. При ``policy=None/disabled``
        решение принимает S3-fallback (``should_speak`` внутри controller,
        ``decision=None``).

        Args:
            has_new_message: Пришло ли новое сообщение оператора.
            partner: Состояние партнёра (ToM, S5) или None (S4-совместимость).

        Returns:
            (goal, allow_speak, decision): цель реплики для IntentFrame,
            разрешение говорить и решение о речи (None → S3-fallback).
        """
        if self.policy is None or not self.policy.enabled:
            return None, True, None

        # Рефлекс-throttle запрещает дорогой инициативный вызов LLM, но
        # ответ на сообщение сохраняется (S4_SPEC §3).
        if self.loop.last_throttle.llm_gate and not has_new_message:
            return None, False, SpeechDecision(speak=False, reason="throttle")

        context = self.loop.policy_context(
            has_new_message=has_new_message, mode=self.policy.mode, partner=partner
        )
        trace = select_action(context, self.policy.preferences)
        self.loop.record_policy(trace)
        if trace.chosen is Action.SILENT:
            return None, False, SpeechDecision(speak=False, reason="policy_silent")
        # Полный маппинг Action → goal (S4-долг): EXPLORE и прочие цели не
        # проваливаются в "respond".
        goal = goal_for_action(trace.chosen)
        return goal, True, SpeechDecision(speak=True, reason=trace.chosen.value)

    def _active_task(self) -> str:
        """Тег активной задачи (колонки) по текущему аттрактору."""
        return self.loop.active_task()

    def run(self, max_turns: int = 0) -> int:
        """Запустить диалог.

        Args:
            max_turns: Максимум реплик оператора (0 → до /quit или EOF).

        Returns:
            Число обработанных реплик.
        """
        turns = 0
        while max_turns == 0 or turns < max_turns:
            # S9 (SPEC §8.1): отложенный запрос повторяется без нового ввода.
            self.pump()
            try:
                user_input = self.input_fn("> ")
            except EOFError:
                break
            if not self._handle_turn(user_input):
                break
            turns += 1
        return turns
