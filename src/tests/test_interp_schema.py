"""Core tests for the interpreter schema/validation (S9 slice 1)."""

from __future__ import annotations

import json
from typing import Any

import pytest

from src.interp import (
    FORBIDDEN_KEYS,
    INTERPRETATION_JSON_SCHEMA,
    SAFE_DEFAULT,
    ActKind,
    InterpError,
    ResultKind,
    Slot,
    SlotRole,
    parse_interpretation,
    to_json_dict,
)


def _valid_payload(**overrides: Any) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "act": "request",
        "result": "time_now",
        "slots": [{"role": "time_phrase", "span": "который час"}],
        "confidence": 0.9,
    }
    payload.update(overrides)
    return payload


class TestParseInterpretation:
    """Валидация закрытой схемы."""

    def test_valid_request_parsed(self) -> None:
        interp = parse_interpretation(
            json.dumps(_valid_payload(), ensure_ascii=False),
            input_text="Который час?",
        )
        assert interp.act is ActKind.REQUEST
        assert interp.result is ResultKind.TIME_NOW
        assert interp.slots == (Slot(role=SlotRole.TIME_PHRASE, span="который час"),)
        assert interp.degraded is False
        assert interp.confidence == pytest.approx(0.9)

    def test_result_null(self) -> None:
        payload = _valid_payload(act="statement", result=None, slots=[])
        interp = parse_interpretation(payload, input_text="Привет")
        assert interp.act is ActKind.STATEMENT
        assert interp.result is None
        assert interp.slots == ()

    def test_mapping_accepted(self) -> None:
        interp = parse_interpretation(_valid_payload(), input_text="Который час?")
        assert interp.act is ActKind.REQUEST

    def test_span_case_insensitive(self) -> None:
        payload = _valid_payload(slots=[{"role": "time_phrase", "span": "КОТОРЫЙ ЧАС"}])
        interp = parse_interpretation(payload, input_text="который час?")
        assert interp.slots[0].span == "КОТОРЫЙ ЧАС"

    def test_unknown_act_rejected(self) -> None:
        with pytest.raises(InterpError, match="unknown act"):
            parse_interpretation(_valid_payload(act="command"))

    def test_unknown_result_rejected(self) -> None:
        with pytest.raises(InterpError, match="unknown result"):
            parse_interpretation(_valid_payload(result="weather_now"))

    def test_act_wrong_type_rejected(self) -> None:
        with pytest.raises(InterpError):
            parse_interpretation(_valid_payload(act=1))

    @pytest.mark.parametrize("value", [1.5, -0.1, True, "0.9", None])
    def test_confidence_invalid_rejected(self, value: Any) -> None:
        with pytest.raises(InterpError, match="confidence"):
            parse_interpretation(_valid_payload(confidence=value))

    def test_span_not_substring_rejected(self) -> None:
        payload = _valid_payload(slots=[{"role": "time_phrase", "span": "завтра"}])
        with pytest.raises(InterpError, match="substring"):
            parse_interpretation(payload, input_text="Который час?")

    def test_span_without_input_text_not_checked(self) -> None:
        payload = _valid_payload(slots=[{"role": "time_phrase", "span": "завтра"}])
        interp = parse_interpretation(payload)
        assert interp.slots[0].span == "завтра"

    def test_empty_span_rejected(self) -> None:
        payload = _valid_payload(slots=[{"role": "time_phrase", "span": ""}])
        with pytest.raises(InterpError):
            parse_interpretation(payload)

    def test_empty_role_rejected(self) -> None:
        payload = _valid_payload(slots=[{"role": "", "span": "который час"}])
        with pytest.raises(InterpError, match="unknown slot role"):
            parse_interpretation(payload, input_text="Который час?")

    def test_unknown_role_rejected(self) -> None:
        payload = _valid_payload(slots=[{"role": "tool_name", "span": "который час"}])
        with pytest.raises(InterpError, match="unknown slot role"):
            parse_interpretation(payload, input_text="Который час?")

    def test_slot_role_must_be_enum(self) -> None:
        with pytest.raises(TypeError, match="SlotRole"):
            Slot(role="time_phrase", span="который час")  # type: ignore[arg-type]

    def test_slots_not_list_rejected(self) -> None:
        with pytest.raises(InterpError, match="slots"):
            parse_interpretation(_valid_payload(slots="который час"))

    @pytest.mark.parametrize("key", ["tool", "action", "function", "name"])
    def test_forbidden_top_level_key_rejected(self, key: str) -> None:
        payload = _valid_payload()
        payload[key] = "get_current_time"
        with pytest.raises(InterpError, match="unexpected keys"):
            parse_interpretation(payload)

    @pytest.mark.parametrize("key", ["tool", "action", "function", "name"])
    def test_forbidden_slot_key_rejected(self, key: str) -> None:
        payload = _valid_payload(
            slots=[{"role": "time_phrase", "span": "который час", key: "x"}]
        )
        with pytest.raises(InterpError, match="unexpected keys"):
            parse_interpretation(payload, input_text="Который час?")

    def test_missing_key_rejected(self) -> None:
        payload = _valid_payload()
        del payload["slots"]
        with pytest.raises(InterpError, match="missing keys"):
            parse_interpretation(payload)

    def test_invalid_json_rejected(self) -> None:
        with pytest.raises(InterpError, match="invalid JSON"):
            parse_interpretation("{not json")

    def test_non_object_json_rejected(self) -> None:
        with pytest.raises(InterpError, match="JSON object"):
            parse_interpretation("[1, 2, 3]")

    def test_wrong_raw_type_rejected(self) -> None:
        with pytest.raises(InterpError):
            parse_interpretation(42)  # type: ignore[arg-type]


class TestClosedSchema:
    """Схема закрыта и не содержит имён инструментов/действий."""

    def _walk_properties(self, schema: dict[str, Any]) -> list[dict[str, Any]]:
        nodes: list[dict[str, Any]] = [schema]
        props = schema.get("properties", {})
        for value in props.values():
            if isinstance(value, dict):
                nodes.append(value)
                items = value.get("items")
                if isinstance(items, dict):
                    nodes.append(items)
        return nodes

    def test_additional_properties_false_everywhere(self) -> None:
        for node in self._walk_properties(INTERPRETATION_JSON_SCHEMA):
            if "properties" in node:
                assert node.get("additionalProperties") is False

    def test_no_forbidden_keys_in_schema(self) -> None:
        for node in self._walk_properties(INTERPRETATION_JSON_SCHEMA):
            props = set(node.get("properties", {}))
            assert not (props & FORBIDDEN_KEYS)

    def test_required_keys(self) -> None:
        assert set(INTERPRETATION_JSON_SCHEMA["required"]) == {
            "act",
            "result",
            "slots",
            "confidence",
        }


_CORPUS: list[tuple[str, dict[str, Any]]] = [
    ("Который час?", _valid_payload()),
    ("Скажи время", _valid_payload(slots=[{"role": "time_phrase", "span": "время"}])),
    ("Привет", _valid_payload(act="statement", result=None, slots=[])),
    ("Нет, я про время", _valid_payload(act="correction", result="time_now", slots=[])),
    ("Не надо", _valid_payload(act="cancel", result=None, slots=[], confidence=0.8)),
    (
        "Что-то непонятное",
        _valid_payload(act="other", result=None, slots=[], confidence=0.1),
    ),
]

_TOOL_NAMES = ("get_current_time", "convert_time", "weather", "web_search", "probe")


class TestCorpus:
    """100% корпуса: без имён инструментов/действий, только закрытые ключи."""

    def test_corpus_has_no_tool_or_action_names(self) -> None:
        for text, payload in _CORPUS:
            interp = parse_interpretation(payload, input_text=text)
            data = to_json_dict(interp)
            assert set(data) == {"act", "result", "slots", "confidence"}
            for slot in data["slots"]:
                assert set(slot) == {"role", "span"}
            serialized = json.dumps(data, ensure_ascii=False)
            for name in _TOOL_NAMES:
                assert name not in serialized, (text, name)
            assert not (set(data) & FORBIDDEN_KEYS)

    def test_safe_default_is_valid(self) -> None:
        assert SAFE_DEFAULT.act is ActKind.OTHER
        assert SAFE_DEFAULT.result is None
        assert SAFE_DEFAULT.slots == ()
        assert SAFE_DEFAULT.confidence == 0.0
        assert SAFE_DEFAULT.degraded is True
        assert to_json_dict(SAFE_DEFAULT) == {
            "act": "other",
            "result": None,
            "slots": [],
            "confidence": 0.0,
        }
