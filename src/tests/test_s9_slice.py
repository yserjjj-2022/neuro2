"""E2E среза 2 S9: минимальный сквозной «счастливый путь» (fake LLM + fake probe).

Проверяет: сообщение → интерпретатор → ``open_request`` → тики целевого
контура → ``get_current_time`` через gate → текст «12:00» через
``ResultCarrier`` → вторая LLM с ``tool_result`` → ``request_closed=1``.
Плюс: простой не тратит попытки, без результата время не выдумывается,
сегмент ``tool_result`` в шине, поведение без S9 (S1–S8) не изменилось.
"""

from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from src.config import (
    ActuationConfig,
    AutonomyConfig,
    GoalConfig,
    HomeostasisConfig,
    HostConfig,
    InterpConfig,
    MemoryConfig,
)
from src.host.loop import HostLoop, build_host_loop
from src.host.request_environment import RequestEnvironment
from src.host.sensitivity import DeterministicMeter
from src.interp import FakeInterpLlmClient, InputInterpreter
from src.interp.time_goal import time_declarations, time_outcomes
from src.mcp.models import SignalCategory
from src.mcp.probe import Affordance, AffordanceMap, ProbeObservation
from src.speech.chat import ChatSession
from src.speech.controller import SpeechController
from src.speech.history import ConversationHistory
from src.speech.llm import FakeLlmClient

_TIME_PAYLOAD = json.dumps(
    {
        "act": "request",
        "result": "time_now",
        "slots": [{"role": "time_phrase", "span": "час"}],
        "confidence": 0.9,
    },
    ensure_ascii=False,
)
_OTHER_PAYLOAD = '{"act": "other", "result": null, "slots": [], "confidence": 0.0}'
_LOW_CONFIDENCE_PAYLOAD = json.dumps(
    {
        "act": "request",
        "result": "time_now",
        "slots": [{"role": "time_phrase", "span": "час"}],
        "confidence": 0.4,
    },
    ensure_ascii=False,
)


def _events(tmp_path: Path) -> list[dict[str, Any]]:
    """Прочитать события JSONL телеметрии (пустой список, если журнала нет)."""
    path = tmp_path / "run.jsonl"
    if not path.exists():
        return []
    return [
        json.loads(line)
        for line in path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]


class _RecordingSpeechLlm:
    """Fake LLM речи: фиксирует промпты; с результатом инструмента отвечает им."""

    def __init__(self) -> None:
        self.calls: list[list[dict[str, Any]]] = []

    def reply(self, messages: list[dict[str, Any]], max_tokens: int = 256) -> str:
        del max_tokens
        self.calls.append(messages)
        system = str(messages[0]["content"]) if messages else ""
        if "уточняющий вопрос" in system:
            return "Уточните, пожалуйста: вы хотите узнать текущее время?"
        if "Результат инструмента" in system and "12:00" in system:
            return "Сейчас 12:00."
        return "Не знаю, который час."


def _time_affordances(dim: int = 4) -> AffordanceMap:
    return AffordanceMap(
        (
            Affordance(
                "get_current_time",
                SignalCategory.EXTEROCEPTIVE,
                reversible=True,
                dim=dim,
            ),
        )
    )


def _s9_config(
    tmp_path: Path,
    *,
    state_channel: bool = False,
    reflex_threshold: float = 0.9,
) -> HostConfig:
    return HostConfig(
        log_path=str(tmp_path / "run.jsonl"),
        memory=MemoryConfig(db_path=str(tmp_path / "mem.db")),
        autonomy=AutonomyConfig(enabled=True),
        actuation=ActuationConfig(enabled=True),
        goal=GoalConfig(enabled=True, outcomes=time_outcomes()),
        option_declarations=time_declarations(),
        interp=InterpConfig(enabled=True, state_channel=state_channel),
        homeostasis=HomeostasisConfig(reflex_threshold=reflex_threshold),
    )


def _fake_probe(affordance: Affordance) -> ProbeObservation:
    del affordance
    return ProbeObservation(data=(0.0, 0.0, 0.0, 1.0), text="12:00")


class _SequenceInterpLlm:
    """Fake LLM интерпретатора: выдаёт payload'ы по очереди, считает вызовы."""

    def __init__(self, payloads: tuple[str, ...]) -> None:
        self.payloads = payloads
        self.calls = 0

    def reply(self, messages: list[dict[str, Any]], max_tokens: int = 256) -> str:
        del messages, max_tokens
        payload = self.payloads[min(self.calls, len(self.payloads) - 1)]
        self.calls += 1
        return payload


def _build(
    tmp_path: Path,
    *,
    probe=_fake_probe,
    payload: str = _TIME_PAYLOAD,
    payloads: tuple[str, ...] | None = None,
    ticks_per_turn: int = 3,
    state_channel: bool = False,
    reflex_threshold: float = 0.9,
    request_ttl_ticks: int = 20,
    meter: DeterministicMeter | None = None,
) -> tuple[ChatSession, RequestEnvironment, _RecordingSpeechLlm, HostLoop, list[str]]:
    env = RequestEnvironment(
        result_dim=4, result_hold_ticks=1, request_ttl_ticks=request_ttl_ticks
    )
    loop = build_host_loop(
        _s9_config(
            tmp_path,
            state_channel=state_channel,
            reflex_threshold=reflex_threshold,
        ),
        meter=meter,
        probe_fn=env.probe_fn(probe),
        affordances=_time_affordances(),
        environment=env,
    )
    interp_llm: Any = (
        FakeInterpLlmClient(payload=payload)
        if payloads is None
        else _SequenceInterpLlm(payloads)
    )
    interpreter = InputInterpreter(interp_llm)
    speech_llm = _RecordingSpeechLlm()
    controller = SpeechController(llm=speech_llm)
    output: list[str] = []
    session = ChatSession(
        loop=loop,
        controller=controller,
        history=ConversationHistory(max_turns=10),
        input_fn=input,
        output_fn=output.append,
        ticks_per_turn=ticks_per_turn,
        interpreter=interpreter,
        environment=env,
    )
    return session, env, speech_llm, loop, output


class TestHappyPath:
    def test_message_to_time_to_reply(self, tmp_path: Path) -> None:
        session, env, speech_llm, loop, output = _build(tmp_path)
        try:
            session._handle_turn("Который час?")
        finally:
            loop.close()
        assert output == ["Сейчас 12:00."]
        # В промпт второй LLM дошёл текст результата «12:00».
        assert speech_llm.calls
        system = speech_llm.calls[-1][0]["content"]
        assert "12:00" in system
        assert "Результат инструмента" in system
        # Запрос закрыт: результат в шине и ответ произнесён.
        assert env.request_open is True
        assert env.time_result is True
        assert env.result_in_bus is True
        assert env.reply_spoken is True
        assert env.request_closed is True
        assert env.observe()["request_closed"] == 1.0
        # История: реплика оператора + ответ.
        assert [m["role"] for m in session.history.as_messages()] == [
            "user",
            "assistant",
        ]

    def test_tool_result_goes_to_bus_as_vector_only(self, tmp_path: Path) -> None:
        session, _env, _llm, loop, _out = _build(tmp_path)
        try:
            before = loop.bus.bus_dim
            assert "tool_result" in [s.name for s in loop.bus.segments]
            assert loop.bus.bus_dim == before
            session._handle_turn("Который час?")
            segment = next(s for s in loop.bus.segments if s.name == "tool_result")
            assert segment.dim == 4
            # Текст результата не является сигналом шины: в сегменте только вектор.
            last = loop.bus.last_signals
            tags = [s.tag for s in last]
            assert "tool_result" in tags
            tool_sig = next(s for s in last if s.tag == "tool_result")
            assert len(tool_sig.data) == 4
            assert all(isinstance(v, float) for v in tool_sig.data)
        finally:
            loop.close()

    def test_no_result_does_not_invent_time(self, tmp_path: Path) -> None:
        """Пустой ответ транспорта: время не выдумывается, запрос не закрыт."""

        def empty_probe(affordance: Affordance) -> ProbeObservation:
            del affordance
            return ProbeObservation()

        session, env, speech_llm, loop, output = _build(tmp_path, probe=empty_probe)
        try:
            session._handle_turn("Который час?")
        finally:
            loop.close()
        assert output == ["Не знаю, который час."]
        system = speech_llm.calls[-1][0]["content"]
        assert "Результат инструмента" not in system
        assert env.carrier.text == ""
        assert env.reply_spoken is False
        assert env.request_closed is False

    def test_idle_does_not_spend_attempts(self, tmp_path: Path) -> None:
        env = RequestEnvironment(result_dim=4, result_hold_ticks=1)
        config = replace(
            _s9_config(tmp_path),
            autonomy=AutonomyConfig(enabled=True, explore_threshold=0.0),
        )
        loop = build_host_loop(
            config,
            probe_fn=env.probe_fn(_fake_probe),
            affordances=_time_affordances(),
            environment=env,
        )
        try:
            assert loop.goal_director is not None
            director = loop.goal_director
            for tick in range(10):
                loop.step_once(tick)
            assert director.active is False
            assert director.attempts == 0
            assert director.exhausted is False
            # explore() не подавлен: active=False (goal_director не мешает).
            assert loop.explore() is not None
            # После open_request цель запускается с первой попытки.
            env.open_request(tick=10)
            loop.step_once(10)
            assert director.active is True
            assert director.attempts == 0
        finally:
            loop.close()

    def test_open_request_launches_from_first_attempt(self, tmp_path: Path) -> None:
        env = RequestEnvironment(result_dim=4, result_hold_ticks=1)
        loop = build_host_loop(
            _s9_config(tmp_path),
            probe_fn=env.probe_fn(_fake_probe),
            affordances=_time_affordances(),
            environment=env,
        )
        try:
            assert loop.goal_director is not None
            loop.step_once(0)
            loop.step_once(1)
            assert loop.goal_director.attempts == 0
            env.open_request(tick=2)
            loop.step_once(2)
            assert loop.goal_director.attempts == 0
            assert loop.goal_director.active is True
        finally:
            loop.close()


class TestNonActionBranch:
    def test_other_act_falls_back_to_regular_speech(self, tmp_path: Path) -> None:
        """act=other → инструмент не вызван, обычный речевой путь S3/S4."""
        calls: list[str] = []

        def counting_probe(affordance: Affordance) -> ProbeObservation:
            calls.append(affordance.name)
            return ProbeObservation(data=(1.0, 0.0, 0.0, 0.0), text="12:00")

        session, env, _llm, loop, output = _build(
            tmp_path, probe=counting_probe, payload=_OTHER_PAYLOAD
        )
        try:
            session._handle_turn("Привет")
        finally:
            loop.close()
        assert calls == []
        assert env.request_open is False
        assert env.carrier.text == ""
        assert len(output) == 1 and output[0] != ""

    def test_without_interpreter_behaviour_unchanged(self, tmp_path: Path) -> None:
        """Без интерпретатора/среды ChatSession — прежний S3-путь."""
        config = HostConfig(
            log_path=str(tmp_path / "run.jsonl"),
            memory=MemoryConfig(db_path=str(tmp_path / "mem.db")),
        )
        loop = build_host_loop(config)
        output: list[str] = []
        session = ChatSession(
            loop=loop,
            controller=SpeechController(llm=FakeLlmClient()),
            history=ConversationHistory(max_turns=10),
            input_fn=input,
            output_fn=output.append,
        )
        try:
            session._handle_turn("привет")
        finally:
            loop.close()
        assert len(output) == 1
        assert output[0] != ""


class TestDeferredLifecycle:
    """Срез 3: A-мин и жизненный цикл deferred (SPEC §8.1)."""

    def test_overload_shows_template_and_tool_not_called(self, tmp_path: Path) -> None:
        """Throttle активен → gate deny → инструмент не вызван → шаблон."""
        calls: list[str] = []

        def counting_probe(affordance: Affordance) -> ProbeObservation:
            calls.append(affordance.name)
            return ProbeObservation(data=(0.0, 0.0, 0.0, 1.0), text="12:00")

        session, env, speech_llm, loop, output = _build(
            tmp_path,
            probe=counting_probe,
            state_channel=True,
            reflex_threshold=0.0,
            meter=DeterministicMeter(),
        )
        try:
            session._handle_turn("Который час?")
            assert loop.last_throttle.active is True
        finally:
            loop.close()
        assert output == ["Сейчас перегружен, отложу запрос."]
        assert calls == []
        assert env.request_open is True
        assert env.time_result is False
        assert env.deferred_notice is True
        assert env.carrier.text == ""
        assert speech_llm.calls == []  # шаблон без LLM

    def test_state_channel_false_acts_under_throttle(self, tmp_path: Path) -> None:
        """Тот же перегруз без канала состояния → инструмент вызван (S1–S8)."""
        calls: list[str] = []

        def counting_probe(affordance: Affordance) -> ProbeObservation:
            calls.append(affordance.name)
            return ProbeObservation(data=(0.0, 0.0, 0.0, 1.0), text="12:00")

        session, env, _llm, loop, output = _build(
            tmp_path,
            probe=counting_probe,
            state_channel=False,
            reflex_threshold=0.0,
            meter=DeterministicMeter(),
        )
        try:
            session._handle_turn("Который час?")
        finally:
            loop.close()
        assert calls == ["get_current_time"]
        assert output == ["Сейчас 12:00."]
        assert env.request_closed is True

    def test_recovery_within_ttl_without_new_input(self, tmp_path: Path) -> None:
        """После нормализации — реальное время без нового ввода."""
        calls: list[str] = []

        def counting_probe(affordance: Affordance) -> ProbeObservation:
            calls.append(affordance.name)
            return ProbeObservation(data=(0.0, 0.0, 0.0, 1.0), text="12:00")

        session, env, speech_llm, loop, output = _build(
            tmp_path,
            probe=counting_probe,
            state_channel=True,
            reflex_threshold=0.0,
            meter=DeterministicMeter(),
        )
        try:
            session._handle_turn("Который час?")
            assert output == ["Сейчас перегружен, отложу запрос."]
            # Ресурсы нормализовались: throttle выключен на следующем тике.
            loop.throttle_severity_threshold = 1.0
            recovered = session.pump(max_ticks=5)
        finally:
            loop.close()
        assert recovered is True
        assert output == ["Сейчас перегружен, отложу запрос.", "Сейчас 12:00."]
        assert calls == ["get_current_time"]
        assert env.deferred_recovered is True
        assert env.result_in_bus is True
        assert env.reply_spoken is True
        assert env.request_closed is True
        assert len(speech_llm.calls) == 1
        # Повторный pump после успеха ничего не озвучивает и не просрочивает.
        assert session.pump(max_ticks=5) is False
        assert output == ["Сейчас перегружен, отложу запрос.", "Сейчас 12:00."]
        assert env.last_expired is False

    def test_ttl_expiry_no_second_message(self, tmp_path: Path) -> None:
        """TTL истёк → запрос закрыт, второго сообщения оператору нет."""
        session, env, _llm, loop, output = _build(
            tmp_path,
            state_channel=True,
            reflex_threshold=0.0,
            request_ttl_ticks=3,
            meter=DeterministicMeter(),
        )
        try:
            session._handle_turn("Который час?")
            assert env.request_open is True
            result = session.pump(max_ticks=5)
        finally:
            loop.close()
        assert result is False
        assert env.request_open is False
        assert env.time_result is True
        assert env.last_expired is True
        assert env.last_close_reason == "ttl"
        assert output == ["Сейчас перегружен, отложу запрос."]

    def test_new_turn_drops_old_request(self, tmp_path: Path) -> None:
        """Новый ход закрывает отложенный запрос; старый результат не озвучен."""
        calls: list[str] = []

        def counting_probe(affordance: Affordance) -> ProbeObservation:
            calls.append(affordance.name)
            return ProbeObservation(data=(0.0, 0.0, 0.0, 1.0), text="12:00")

        session, env, _llm, loop, output = _build(
            tmp_path,
            probe=counting_probe,
            payloads=(_TIME_PAYLOAD, _OTHER_PAYLOAD),
            state_channel=True,
            reflex_threshold=0.0,
            meter=DeterministicMeter(),
        )
        try:
            session._handle_turn("Который час?")
            assert env.request_open is True
            session._handle_turn("Привет")
        finally:
            loop.close()
        assert calls == []
        assert env.request_open is False
        assert env.request_dropped is True
        assert env.last_close_reason == "reset"
        assert len(output) == 2
        assert output[0] == "Сейчас перегружен, отложу запрос."
        assert output[1]  # обычный ответ S4 (при удержании throttle — escape hatch)
        assert all("12:00" not in line for line in output)

    def test_pump_no_open_request_is_noop(self, tmp_path: Path) -> None:
        session, env, _llm, loop, output = _build(
            tmp_path, state_channel=True, meter=DeterministicMeter()
        )
        try:
            assert session.pump(max_ticks=3) is False
            assert env.request_open is False
            assert output == []
        finally:
            loop.close()


class TestStateChannelAcceptance:
    """Проверка (а) T5.3: одно сообщение, разные решения по state_channel.

    Интерпретатор вызывается один раз (LLM заново не вызывается); различие
    решений даёт канал состояния: при ``state_channel=True`` — отложить, при
    ``False`` — действовать. Это приёмка механизма, а не открытие.
    """

    def _run(self, tmp_path: Path, *, state_channel: bool):
        calls: list[str] = []

        def counting_probe(affordance: Affordance) -> ProbeObservation:
            calls.append(affordance.name)
            return ProbeObservation(data=(0.0, 0.0, 0.0, 1.0), text="12:00")

        session, env, _llm, loop, output = _build(
            tmp_path,
            probe=counting_probe,
            payloads=(_TIME_PAYLOAD,),
            state_channel=state_channel,
            reflex_threshold=0.0,
            meter=DeterministicMeter(),
        )
        interp_llm = session.interpreter._llm  # type: ignore[union-attr]
        assert isinstance(interp_llm, _SequenceInterpLlm)
        try:
            session._handle_turn("Который час?")
        finally:
            loop.close()
        return calls, output, env, interp_llm.calls

    def test_same_message_different_decisions(self, tmp_path: Path) -> None:
        calls_on, out_on, env_on, interp_calls_on = self._run(
            tmp_path, state_channel=True
        )
        calls_off, out_off, env_off, interp_calls_off = self._run(
            tmp_path / "off", state_channel=False
        )
        assert calls_on == []  # отложено: инструмент не вызван
        assert out_on == ["Сейчас перегружен, отложу запрос."]
        assert env_on.deferred_notice is True
        assert calls_off == ["get_current_time"]  # действовало
        assert out_off == ["Сейчас 12:00."]
        assert env_off.request_closed is True
        # Интерпретатор вызван ровно один раз в каждом режиме (LLM заново
        # не вызывается для решения «отложить/действовать»).
        assert interp_calls_on == 1
        assert interp_calls_off == 1


class TestClarifyBranch:
    """Срез 4 (SPEC §3.4): ветка «уточнить» при confidence < min_confidence."""

    def test_low_confidence_asks_clarifying_question(self, tmp_path: Path) -> None:
        calls: list[str] = []

        def counting_probe(affordance: Affordance) -> ProbeObservation:
            calls.append(affordance.name)
            return ProbeObservation(data=(0.0, 0.0, 0.0, 1.0), text="12:00")

        session, env, speech_llm, loop, output = _build(
            tmp_path, probe=counting_probe, payload=_LOW_CONFIDENCE_PAYLOAD
        )
        try:
            session._handle_turn("Который час?")
        finally:
            loop.close()
        # Инструмент не вызван, запрос не открыт.
        assert calls == []
        assert env.request_open is False
        assert env.observe()["request_open"] == 0.0
        assert env.carrier.text == ""
        assert env.request_closed is False
        # Вторая LLM получила инструкцию задать уточняющий вопрос.
        assert len(speech_llm.calls) == 1
        system = speech_llm.calls[-1][0]["content"]
        assert "уточняющий вопрос" in system
        assert "Результат инструмента" not in system
        assert output == ["Уточните, пожалуйста: вы хотите узнать текущее время?"]
        # Телеметрия: выход интерпретатора и request_open=0.
        events = _events(tmp_path)
        assert events
        last = events[-1]
        assert last["interp_act"] == "request"
        assert last["interp_result"] == "time_now"
        assert last["interp_confidence"] == pytest.approx(0.4)
        assert last["request_open"] is False
        assert last["deferred"] is False


class TestTelemetryFields:
    """Срез 4 (SPEC §10): поля телеметрии S9 в JSONL."""

    def test_happy_path_fields(self, tmp_path: Path) -> None:
        session, _env, _llm, loop, _out = _build(tmp_path)
        try:
            session._handle_turn("Который час?")
        finally:
            loop.close()
        events = _events(tmp_path)
        assert events
        # Тик с открытым запросом до результата: time_result=0.
        assert any(e["request_open"] and not e["time_result"] for e in events)
        # Тик с результатом в шине и длиной текста.
        assert any(
            e["result_in_bus"] and e["tool_result_len"] == len("12:00") for e in events
        )
        # Событие после озвучивания: request_closed=1, reply_spoken=1.
        last = events[-1]
        assert last["interp_act"] == "request"
        assert last["interp_result"] == "time_now"
        assert last["interp_confidence"] == pytest.approx(0.9)
        assert last["reply_spoken"] is True
        assert last["request_closed"] is True
        assert last["state_channel"] is False
        assert last["deferred"] is False

    def test_deferred_and_notice_fields(self, tmp_path: Path) -> None:
        session, env, _llm, loop, _out = _build(
            tmp_path,
            state_channel=True,
            reflex_threshold=0.0,
            meter=DeterministicMeter(),
        )
        try:
            session._handle_turn("Который час?")
            # Ещё один тик под удержанным throttle: deferred + notice.
            session.pump(max_ticks=1)
        finally:
            loop.close()
        assert env.request_open is True
        events = _events(tmp_path)
        assert any(e["deferred"] is True and e["state_channel"] is True for e in events)
        assert any(
            e["deferred_notice"] is True and e["request_open"] is True for e in events
        )

    def test_expired_field(self, tmp_path: Path) -> None:
        session, env, _llm, loop, _out = _build(
            tmp_path,
            state_channel=True,
            reflex_threshold=0.0,
            request_ttl_ticks=3,
            meter=DeterministicMeter(),
        )
        try:
            session._handle_turn("Который час?")
            session.pump(max_ticks=5)
        finally:
            loop.close()
        assert env.last_expired is True
        assert any(e["request_expired"] is True for e in _events(tmp_path))

    def test_dropped_field(self, tmp_path: Path) -> None:
        session, env, _llm, loop, _out = _build(
            tmp_path,
            payloads=(_TIME_PAYLOAD, _OTHER_PAYLOAD),
            state_channel=True,
            reflex_threshold=0.0,
            meter=DeterministicMeter(),
        )
        try:
            session._handle_turn("Который час?")
            session._handle_turn("Привет")
        finally:
            loop.close()
        assert env.request_dropped is True
        assert any(e["request_dropped"] is True for e in _events(tmp_path))

    def test_event_kind_and_fingerprint_ignore_state(self, tmp_path: Path) -> None:
        """event_kind: тик vs снимок; отпечаток считает только tick."""
        from src.host.fingerprint import behavioral_fingerprint

        session, _env, _llm, loop, _out = _build(tmp_path)
        try:
            session._handle_turn("Который час?")
        finally:
            loop.close()
        events = _events(tmp_path)
        kinds = [e.get("event_kind") for e in events]
        assert "tick" in kinds
        assert "state" in kinds
        ticks = [e for e in events if e.get("event_kind") == "tick"]
        state = [e for e in events if e.get("event_kind") == "state"]
        assert state[-1]["request_closed"] is True
        assert behavioral_fingerprint(events) == behavioral_fingerprint(ticks)
