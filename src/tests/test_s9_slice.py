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

from src.config import (
    ActuationConfig,
    AutonomyConfig,
    GoalConfig,
    HostConfig,
    InterpConfig,
    MemoryConfig,
)
from src.host.loop import HostLoop, build_host_loop
from src.host.request_environment import RequestEnvironment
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


class _RecordingSpeechLlm:
    """Fake LLM речи: фиксирует промпты; с результатом инструмента отвечает им."""

    def __init__(self) -> None:
        self.calls: list[list[dict[str, Any]]] = []

    def reply(self, messages: list[dict[str, Any]], max_tokens: int = 256) -> str:
        del max_tokens
        self.calls.append(messages)
        system = str(messages[0]["content"]) if messages else ""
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


def _s9_config(tmp_path: Path) -> HostConfig:
    return HostConfig(
        log_path=str(tmp_path / "run.jsonl"),
        memory=MemoryConfig(db_path=str(tmp_path / "mem.db")),
        autonomy=AutonomyConfig(enabled=True),
        actuation=ActuationConfig(enabled=True),
        goal=GoalConfig(enabled=True, outcomes=time_outcomes()),
        option_declarations=time_declarations(),
        interp=InterpConfig(enabled=True),
    )


def _fake_probe(affordance: Affordance) -> ProbeObservation:
    del affordance
    return ProbeObservation(data=(0.0, 0.0, 0.0, 1.0), text="12:00")


def _build(
    tmp_path: Path,
    *,
    probe=_fake_probe,
    payload: str = _TIME_PAYLOAD,
    ticks_per_turn: int = 3,
) -> tuple[ChatSession, RequestEnvironment, _RecordingSpeechLlm, HostLoop, list[str]]:
    env = RequestEnvironment(result_dim=4, result_hold_ticks=1)
    loop = build_host_loop(
        _s9_config(tmp_path),
        probe_fn=env.probe_fn(probe),
        affordances=_time_affordances(),
        environment=env,
    )
    interpreter = InputInterpreter(FakeInterpLlmClient(payload=payload))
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
            assert director._attempts == 0
            assert director._exhausted is False
            # explore() не подавлен: active=False (goal_director не мешает).
            assert loop.explore() is not None
            # После open_request цель запускается с первой попытки.
            env.open_request(tick=10)
            loop.step_once(10)
            assert director.active is True
            assert director._attempts == 0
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
            assert loop.goal_director._attempts == 0
            env.open_request(tick=2)
            loop.step_once(2)
            assert loop.goal_director._attempts == 0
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
