"""Input interpreter (S9 slice 1) — a sensor of meaning (ADR-0016).

Core: closed-schema models, validation, deterministic prompt.
Shell: ``InputInterpreter`` over an injected ``InterpLlmClient``.

Re-exports:
    ActKind, ResultKind, SlotRole, Slot, InputInterpretation,
    SAFE_DEFAULT, EMPTY_INTERPRETATION
    InterpError
    INTERPRETATION_JSON_SCHEMA, FORBIDDEN_KEYS, parse_interpretation, to_json_dict
    build_interp_messages, operator_window, SYSTEM_PROMPT
    InterpLlmClient, FakeInterpLlmClient, InputInterpreter
"""

from .errors import InterpError
from .interpreter import FakeInterpLlmClient, InputInterpreter, InterpLlmClient
from .models import (
    EMPTY_INTERPRETATION,
    SAFE_DEFAULT,
    ActKind,
    InputInterpretation,
    ResultKind,
    Slot,
    SlotRole,
)
from .prompt import SYSTEM_PROMPT, build_interp_messages, operator_window
from .schema import (
    FORBIDDEN_KEYS,
    INTERPRETATION_JSON_SCHEMA,
    parse_interpretation,
    to_json_dict,
)

__all__ = [
    "EMPTY_INTERPRETATION",
    "FORBIDDEN_KEYS",
    "INTERPRETATION_JSON_SCHEMA",
    "SAFE_DEFAULT",
    "SYSTEM_PROMPT",
    "ActKind",
    "FakeInterpLlmClient",
    "InputInterpretation",
    "InputInterpreter",
    "InterpError",
    "InterpLlmClient",
    "ResultKind",
    "Slot",
    "SlotRole",
    "build_interp_messages",
    "operator_window",
    "parse_interpretation",
    "to_json_dict",
]
