"""Tests for gated MCP probe effector and loop.explore wiring (S6 проход 2)."""

from __future__ import annotations

from pathlib import Path

from src.config import AutonomyConfig, HostConfig, MemoryConfig
from src.host.gate import Capability, CapabilityGate, CapabilityTier
from src.host.loop import HostLoop, build_host_loop
from src.host.probe import ProbeEffector
from src.mcp import (
    Affordance,
    AffordanceMap,
    ProbeRequest,
    SignalCategory,
    default_affordances,
)


def _effector(
    *,
    granted: frozenset[Capability] | None = None,
    max_tier: CapabilityTier = CapabilityTier.T4,
    affordances: AffordanceMap | None = None,
) -> ProbeEffector:
    return ProbeEffector(
        affordances=affordances if affordances is not None else default_affordances(),
        gate=CapabilityGate(max_tier=max_tier, granted=granted),
    )


class TestProbeEffector:
    def test_reversible_probe_allowed(self) -> None:
        effector = _effector(
            granted=frozenset({Capability.READ, Capability.ACT_REVERSIBLE})
        )
        result = effector.probe(ProbeRequest("web_search", "test"))
        assert result.success
        assert result.affordance == "web_search"
        assert len(result.data) == 4

    def test_unknown_affordance_denied(self) -> None:
        effector = _effector()
        result = effector.probe(ProbeRequest("nope", "test"))
        assert not result.success
        assert "unknown" in result.reason

    def test_irreversible_without_hitl_denied(self) -> None:
        amap = AffordanceMap(
            (Affordance("act", SignalCategory.EXTEROCEPTIVE, reversible=False),)
        )
        effector = _effector(
            granted=frozenset({Capability.READ, Capability.ACT_IRREVERSIBLE}),
            affordances=amap,
        )
        denied = effector.probe(ProbeRequest("act", "test"))
        assert not denied.success
        allowed = effector.probe(ProbeRequest("act", "test"), hitl_token="ok")
        assert allowed.success

    def test_missing_capability_denied(self) -> None:
        effector = _effector(granted=frozenset({Capability.READ}))
        result = effector.probe(ProbeRequest("web_search", "test"))
        assert not result.success
        assert "missing capabilities" in result.reason

    def test_transport_error_is_safe(self) -> None:
        def boom(_affordance: Affordance) -> tuple[float, ...]:
            raise RuntimeError("network down")

        effector = ProbeEffector(
            affordances=default_affordances(),
            gate=CapabilityGate(
                max_tier=CapabilityTier.T4,
                granted=frozenset({Capability.READ, Capability.ACT_REVERSIBLE}),
            ),
            probe_fn=boom,
        )
        result = effector.probe(ProbeRequest("web_search", "test"))
        assert not result.success
        assert "probe error" in result.reason


class TestLoopExplore:
    def _loop(self, tmp_path: Path) -> HostLoop:
        config = HostConfig(
            log_path=str(tmp_path / "run.jsonl"),
            memory=MemoryConfig(db_path=str(tmp_path / "m.db")),
            autonomy=AutonomyConfig(enabled=True, explore_threshold=0.0),
        )
        return build_host_loop(config)

    def test_explore_requires_effector(self, tmp_path: Path) -> None:
        loop = self._loop(tmp_path)
        assert loop.probe_effector is not None
        loop.step_once(0)
        result = loop.explore()
        assert result is not None
        loop.close()

    def test_explore_disabled_without_autonomy(self, tmp_path: Path) -> None:
        config = HostConfig(
            log_path=str(tmp_path / "run.jsonl"),
            memory=MemoryConfig(db_path=str(tmp_path / "m.db")),
            autonomy=AutonomyConfig(enabled=False),
        )
        loop = build_host_loop(config)
        assert loop.probe_effector is None
        assert loop.explore() is None
        loop.close()

    def test_probe_reaches_telemetry(self, tmp_path: Path) -> None:
        loop = self._loop(tmp_path)
        loop.step_once(0)
        loop.explore()
        loop.step_once(1)
        loop.close()
        text = (tmp_path / "run.jsonl").read_text(encoding="utf-8")
        assert '"probe_affordance": "web_search"' in text
        assert '"probe_success": true' in text


class TestProbeObservation:
    """T2.0: текст наблюдения и структурная причина отказа (S9)."""

    def test_text_passed_through(self) -> None:
        from src.mcp.probe import ProbeObservation

        def probe(affordance: Affordance) -> ProbeObservation:
            return ProbeObservation(data=(1.0, 2.0), text="12:00")

        effector = ProbeEffector(
            affordances=AffordanceMap(
                (Affordance("get_current_time", SignalCategory.EXTEROCEPTIVE),)
            ),
            gate=CapabilityGate(max_tier=CapabilityTier.T4),
            probe_fn=probe,
        )
        result = effector.probe(ProbeRequest("get_current_time", "time"))
        assert result.success is True
        assert result.data == (1.0, 2.0)
        assert result.text == "12:00"
        assert result.denied is False
        assert result.denied_reason is None

    def test_gate_denial_carries_reason(self) -> None:
        from src.host.gate import GateDenialReason

        gate = CapabilityGate(max_tier=CapabilityTier.T4)
        gate.revoke(Capability.ACT_REVERSIBLE, reason=GateDenialReason.THROTTLE_REVOKED)
        effector = ProbeEffector(
            affordances=AffordanceMap(
                (Affordance("get_current_time", SignalCategory.EXTEROCEPTIVE),)
            ),
            gate=gate,
        )
        result = effector.probe(ProbeRequest("get_current_time", "time"))
        assert result.success is False
        assert result.denied is True
        assert result.denied_reason is GateDenialReason.THROTTLE_REVOKED
        assert result.text == ""

    def test_service_error_is_not_gate_denial(self) -> None:
        def probe(affordance: Affordance) -> tuple[float, ...]:
            raise RuntimeError("boom")

        effector = ProbeEffector(
            affordances=AffordanceMap(
                (Affordance("get_current_time", SignalCategory.EXTEROCEPTIVE),)
            ),
            gate=CapabilityGate(max_tier=CapabilityTier.T4),
            probe_fn=probe,
        )
        result = effector.probe(ProbeRequest("get_current_time", "time"))
        assert result.success is False
        assert result.denied is False
        assert result.denied_reason is None

    def test_empty_observation_is_failure_with_reason(self) -> None:
        """Пустое наблюдение (сбой сервиса) — не успех, а отказ с причиной."""
        from src.mcp.probe import ProbeObservation

        def probe(affordance: Affordance) -> ProbeObservation:
            del affordance
            return ProbeObservation()

        effector = ProbeEffector(
            affordances=AffordanceMap(
                (Affordance("get_current_time", SignalCategory.EXTEROCEPTIVE),)
            ),
            gate=CapabilityGate(max_tier=CapabilityTier.T4),
            probe_fn=probe,
        )
        result = effector.probe(ProbeRequest("get_current_time", "time"))
        assert result.success is False
        assert result.denied is False
        assert result.denied_reason is None
        assert "empty observation" in result.reason

    def test_error_observation_carries_reason(self) -> None:
        """Причина сбоя транспорта из ``ProbeObservation.error`` не теряется."""
        from src.mcp.probe import ProbeObservation

        def probe(affordance: Affordance) -> ProbeObservation:
            del affordance
            return ProbeObservation(error="tool 'get_current_time' failed: boom")

        effector = ProbeEffector(
            affordances=AffordanceMap(
                (Affordance("get_current_time", SignalCategory.EXTEROCEPTIVE),)
            ),
            gate=CapabilityGate(max_tier=CapabilityTier.T4),
            probe_fn=probe,
        )
        result = effector.probe(ProbeRequest("get_current_time", "time"))
        assert result.success is False
        assert result.denied is False
        assert "boom" in result.reason

    def test_unknown_affordance_not_gate_denial(self) -> None:
        effector = _effector()
        result = effector.probe(ProbeRequest("nope", "test"))
        assert result.denied is False
        assert result.denied_reason is None
