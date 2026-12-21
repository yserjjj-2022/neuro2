"""Configuration module — tunable host parameters (CONSTITUTION §2.2).

Re-exports:
    HostConfig — full host loop configuration
    EnergyConfig — FreeEnergyCalculator parameters
    ColumnParams — single column parameters
    AttractorConfig — TaskAttractor parameters
    MemoryConfig — episodic memory + embedder parameters
    SpeechConfig — speech + LLM parameters
    HomeostasisConfig — interoceptive setpoints + throttle (S4)
    PolicyConfig — action selection parameters (S4)
    SocialConfig — theory-of-mind parameters (S5)
    AutonomyConfig — selfcontrol/consolidation/drive/factors parameters (S6)
    ActuationConfig — actuation sequencing parameters (S8)
    GoalConfig — goal-loop outcomes/priorities (S8 pass 2)
    OptionDeclaration — option effect/guard semantics by stable ID (S8 pass 2)
    InterpConfig — input interpreter parameters (S9, slice 1)
    load_preset / available_presets — named deterministic presets (S7)
"""

from .params import (
    ActuationConfig,
    AttractorConfig,
    AutonomyConfig,
    ColumnParams,
    EnergyConfig,
    GoalConfig,
    HomeostasisConfig,
    HostConfig,
    InterpConfig,
    MemoryConfig,
    OptionDeclaration,
    PolicyConfig,
    SocialConfig,
    SpeechConfig,
)
from .presets import available_presets, load_preset

__all__ = [
    "ActuationConfig",
    "AttractorConfig",
    "AutonomyConfig",
    "ColumnParams",
    "EnergyConfig",
    "GoalConfig",
    "HomeostasisConfig",
    "HostConfig",
    "InterpConfig",
    "MemoryConfig",
    "OptionDeclaration",
    "PolicyConfig",
    "SocialConfig",
    "SpeechConfig",
    "available_presets",
    "load_preset",
]
