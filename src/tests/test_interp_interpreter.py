"""Shell tests for InputInterpreter (S9 slice 1)."""

from __future__ import annotations

import json
from typing import Any

import pytest

from src.interp import (
    SAFE_DEFAULT,
    ActKind,
    FakeInterpLlmClient,
    InputInterpreter,
    InterpLlmClient,
    ResultKind,
    operator_window,
)

REQUEST_TIME = json.dumps(
    {
        "act": "request",
        "result": "time_now",
        "slots": [{"role": "time_phrase", "span": "который час"}],
        "confidence": 0.9,
    },
    ensure_ascii=False,
)


class RecordingLlm:
    """Fake LLM, записывающий сообщения и возвращающий заданный payload."""

    def __init__(self, payload: str = REQUEST_TIME) -> None:
        self.payload = payload
        self.calls: list[list[dict[str, Any]]] = []

    def reply(self, messages: list[dict[str, Any]], max_tokens: int = 256) -> str:
        self.calls.append(messages)
        return self.payload


class RaisingLlm:
    """Fake LLM, который всегда бросает ошибку."""

    def reply(self, messages: list[dict[str, Any]], max_tokens: int = 256) -> str:
        raise RuntimeError("llm is down")


class TestInputInterpreter:
    """Вызов LLM, окно реплик и безопасная деградация."""

    def test_interpret_returns_parsed(self) -> None:
        llm = RecordingLlm()
        interp = InputInterpreter(llm)
        result = interp.interpret(["Который час?"])
        assert result.act is ActKind.REQUEST
        assert result.result is ResultKind.TIME_NOW
        assert result.slots[0].span == "который час"
        assert result.confidence == pytest.approx(0.9)
        assert len(llm.calls) == 1

    def test_window_only_last_turns(self) -> None:
        llm = RecordingLlm()
        interp = InputInterpreter(llm, window_turns=2)
        interp.interpret(["первая", "вторая", "третья", "который час"])
        user = llm.calls[0][1]["content"]
        assert "первая" not in user
        assert "вторая" not in user
        assert "третья" in user
        assert "который час" in user
        assert json.loads(user) == {"turns": ["третья", "который час"]}

    def test_messages_are_system_and_user(self) -> None:
        llm = RecordingLlm()
        InputInterpreter(llm).interpret(["Который час?"])
        messages = llm.calls[0]
        assert [m["role"] for m in messages] == ["system", "user"]

    def test_prompt_has_no_host_state(self) -> None:
        llm = RecordingLlm()
        InputInterpreter(llm).interpret(["Который час?"])
        system = llm.calls[0][0]["content"].casefold()
        forbidden = (
            "valence",
            "stress",
            "gamma",
            "γ",
            "task",
            "memory",
            "partner",
            "состояние",
            "цель",
            "память",
            "партнёр",
            "f=",
        )
        for token in forbidden:
            assert token not in system, token

    def test_prompt_is_deterministic(self) -> None:
        llm = RecordingLlm()
        interp = InputInterpreter(llm, window_turns=2)
        interp.interpret(["Привет", "Который час?"])
        interp.interpret(["Привет", "Который час?"])
        assert llm.calls[0] == llm.calls[1]

    def test_llm_error_degrades(self) -> None:
        result = InputInterpreter(RaisingLlm()).interpret(["Который час?"])
        assert result == SAFE_DEFAULT
        assert result.degraded is True

    def test_valid_result_is_not_degraded(self) -> None:
        result = InputInterpreter(RecordingLlm()).interpret(["Который час?"])
        assert result.degraded is False

    def test_operator_window_only_user_turns(self) -> None:
        history = [
            {"role": "user", "content": "привет"},
            {"role": "assistant", "content": "здравствуйте"},
            {"role": "user", "content": "который час"},
            {"role": "system", "content": "служебное"},
        ]
        assert operator_window(history, window_turns=2) == ["привет", "который час"]
        assert operator_window(history, window_turns=1) == ["который час"]
        assert operator_window(history, window_turns=5) == ["привет", "который час"]

    def test_operator_window_validation(self) -> None:
        with pytest.raises(ValueError):
            operator_window([], window_turns=0)

    def test_invalid_json_degrades(self) -> None:
        result = InputInterpreter(RecordingLlm("не json")).interpret(["Который час?"])
        assert result == SAFE_DEFAULT

    def test_schema_violation_degrades(self) -> None:
        payload = json.dumps(
            {
                "act": "request",
                "result": "time_now",
                "tool": "get_current_time",
                "slots": [],
                "confidence": 0.9,
            }
        )
        result = InputInterpreter(RecordingLlm(payload)).interpret(["Который час?"])
        assert result == SAFE_DEFAULT

    def test_span_not_substring_degrades(self) -> None:
        payload = json.dumps(
            {
                "act": "request",
                "result": "time_now",
                "slots": [{"role": "time_phrase", "span": "завтра"}],
                "confidence": 0.9,
            },
            ensure_ascii=False,
        )
        result = InputInterpreter(RecordingLlm(payload)).interpret(["Который час?"])
        assert result == SAFE_DEFAULT

    def test_empty_turns_degrade(self) -> None:
        result = InputInterpreter(RecordingLlm()).interpret([])
        # span "который час" не подстрока пустого входа → SAFE_DEFAULT
        assert result == SAFE_DEFAULT

    def test_fake_client_default(self) -> None:
        interp = InputInterpreter(FakeInterpLlmClient())
        result = interp.interpret(["Который час?"])
        assert result.act is ActKind.OTHER
        assert result.result is None
        assert result.degraded is False

    def test_fake_client_is_protocol(self) -> None:
        assert isinstance(FakeInterpLlmClient(), InterpLlmClient)
        assert isinstance(RecordingLlm(), InterpLlmClient)

    @pytest.mark.parametrize(
        "kwargs",
        [
            {"window_turns": 0},
            {"min_confidence": -0.1},
            {"min_confidence": 1.1},
            {"max_tokens": 0},
        ],
    )
    def test_constructor_validation(self, kwargs: dict[str, Any]) -> None:
        with pytest.raises(ValueError):
            InputInterpreter(RecordingLlm(), **kwargs)

    def test_properties(self) -> None:
        interp = InputInterpreter(RecordingLlm(), window_turns=1, min_confidence=0.7)
        assert interp.window_turns == 1
        assert interp.min_confidence == 0.7
