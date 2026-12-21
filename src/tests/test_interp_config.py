"""Unit tests for InterpConfig (S9 slice 1)."""

from __future__ import annotations

import dataclasses

import pytest

from src.config import HostConfig, InterpConfig


class TestInterpConfig:
    """Дефолты и валидация параметров интерпретатора входа."""

    def test_defaults(self) -> None:
        cfg = InterpConfig()
        assert cfg.enabled is False
        assert cfg.window_turns == 2
        assert cfg.min_confidence == 0.5
        assert cfg.result_dim == 4
        assert cfg.result_hold_ticks == 1
        assert cfg.request_ttl_ticks == 20
        assert cfg.state_channel is False

    def test_host_config_has_interp(self) -> None:
        host = HostConfig()
        assert isinstance(host.interp, InterpConfig)
        assert host.interp.enabled is False

    def test_frozen(self) -> None:
        cfg = InterpConfig()
        with pytest.raises(dataclasses.FrozenInstanceError):
            cfg.enabled = True  # type: ignore[misc]

    @pytest.mark.parametrize(
        "kwargs",
        [
            {"window_turns": 0},
            {"min_confidence": -0.1},
            {"min_confidence": 1.1},
            {"result_dim": 0},
            {"result_hold_ticks": -1},
            {"request_ttl_ticks": 0},
        ],
    )
    def test_validation(self, kwargs: dict[str, object]) -> None:
        with pytest.raises(ValueError):
            InterpConfig(**kwargs)  # type: ignore[arg-type]

    def test_values_propagate(self) -> None:
        cfg = InterpConfig(
            enabled=True,
            window_turns=1,
            min_confidence=0.8,
            result_dim=8,
            result_hold_ticks=2,
            request_ttl_ticks=5,
            state_channel=True,
        )
        assert cfg.enabled is True
        assert cfg.window_turns == 1
        assert cfg.min_confidence == 0.8
        assert cfg.result_dim == 8
        assert cfg.result_hold_ticks == 2
        assert cfg.request_ttl_ticks == 5
        assert cfg.state_channel is True
