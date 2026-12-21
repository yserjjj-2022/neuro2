"""Tests for runtime glue (ADR-0011 §6): text→vector, ProbeTransport, wiring."""

from __future__ import annotations

import os
import sys
from pathlib import Path
from typing import cast

import pytest

from src.config import AutonomyConfig, HostConfig, MemoryConfig
from src.core.actuation.models import ToolAnnotations
from src.host.loop import build_host_loop
from src.integrations.models import (
    IntegrationKind,
    IntegrationSpec,
    LocalTransport,
    Provenance,
    StdioTransport,
)
from src.integrations.registry import IntegrationRegistry
from src.integrations.runtime import (
    ProbeTransport,
    connect_probe_transport,
    hash_text_to_vector,
)
from src.mcp.client import MCPClient, MCPClientError, ToolInfo
from src.mcp.models import SignalCategory
from src.mcp.probe import Affordance


class TestHashTextToVector:
    def test_deterministic(self) -> None:
        assert hash_text_to_vector("abc", 4) == hash_text_to_vector("abc", 4)

    def test_differs(self) -> None:
        assert hash_text_to_vector("abc", 4) != hash_text_to_vector("xyz", 4)

    def test_dim_and_range(self) -> None:
        vec = hash_text_to_vector("hello", 8)
        assert len(vec) == 8
        assert all(0.0 <= v <= 1.0 for v in vec)

    def test_bad_dim(self) -> None:
        with pytest.raises(ValueError):
            hash_text_to_vector("x", 0)


class _FakeClient:
    """Минимальный fake MCP-клиент (без I/O)."""

    def __init__(
        self, text: str = "ok", *, error: bool = False, success: bool = True
    ) -> None:
        self._text = text
        self._error = error
        self._success = success
        self.last_args: dict[str, str] | None = None

    def call_tool(self, name: str, arguments: object = None) -> object:
        class _Result:
            def __init__(self, success: bool, text: str) -> None:
                self.success = success
                self.text = text

        if self._error:
            raise MCPClientError("boom")
        self.last_args = arguments  # type: ignore[assignment]
        return _Result(self._success, self._text)


def _routes(
    items: dict[str, tuple[_FakeClient, str, dict[str, str]]],
) -> dict[str, tuple[MCPClient, str, dict[str, str]]]:
    """Собрать маршруты ProbeTransport с fake-клиентами (приведение типа)."""
    return cast("dict[str, tuple[MCPClient, str, dict[str, str]]]", items)


def _sensor_spec() -> IntegrationSpec:
    """Минимальный локальный SENSOR — чтобы шина собралась из реестра."""
    return IntegrationSpec(
        name="battery",
        kind=IntegrationKind.SENSOR,
        transport=LocalTransport("battery"),
        category=SignalCategory.INTEROCEPTIVE,
        provenance=Provenance.LOCAL,
    )


class TestProbeTransport:
    def test_call_returns_vector(self) -> None:
        transport = ProbeTransport(_routes({"echo": (_FakeClient("hi"), "echo", {})}))
        obs = transport(Affordance("echo", SignalCategory.EXTEROCEPTIVE))
        assert len(obs.data) == 4
        assert obs.data == hash_text_to_vector("hi", 4)
        assert obs.text == "hi"

    def test_arguments_forwarded(self) -> None:
        client = _FakeClient("hi")
        transport = ProbeTransport(_routes({"echo": (client, "echo", {"k": "v"})}))
        transport(Affordance("echo", SignalCategory.EXTEROCEPTIVE))
        assert client.last_args == {"k": "v"}

    def test_missing_route_empty(self) -> None:
        transport = ProbeTransport(_routes({}))
        obs = transport(Affordance("nope", SignalCategory.EXTEROCEPTIVE))
        assert obs.data == ()
        assert obs.text == ""
        assert "no MCP route" in obs.error

    def test_error_isolated(self) -> None:
        transport = ProbeTransport(
            _routes({"echo": (_FakeClient(error=True), "echo", {})})
        )
        obs = transport(Affordance("echo", SignalCategory.EXTEROCEPTIVE))
        assert obs.data == ()
        assert obs.text == ""
        assert "boom" in obs.error

    def test_failed_tool_result_carries_reason(self) -> None:
        transport = ProbeTransport(
            _routes({"echo": (_FakeClient("is_error", success=False), "echo", {})})
        )
        obs = transport(Affordance("echo", SignalCategory.EXTEROCEPTIVE))
        assert obs.data == ()
        assert "failed" in obs.error
        assert "is_error" in obs.error

    def test_default_route_is_not_reversible(self) -> None:
        """Fail-safe дефолт: маршрут без классификации — необратим (ADR-0012 §4)."""
        from src.integrations.runtime import ToolRoute

        route = ToolRoute(_FakeClient(), "t")  # type: ignore[arg-type]
        assert route.reversible is False
        transport = ProbeTransport(_routes({"legacy": (_FakeClient(), "legacy", {})}))
        affordance = transport.affordances().find("legacy")
        assert affordance is not None and affordance.reversible is False

    def test_affordances_from_routes(self) -> None:
        transport = ProbeTransport(
            _routes(
                {
                    "a": (_FakeClient(), "a", {}),
                    "b": (_FakeClient(), "b", {}),
                }
            )
        )
        assert set(transport.affordances().names) == {"a", "b"}

    def test_affordances_reversible_from_route(self) -> None:
        """T4.0: обратимость аффорданса берётся из маршрута (classify_reversible)."""
        from src.integrations.runtime import ToolRoute

        transport = ProbeTransport(
            {
                "safe": ToolRoute(_FakeClient(), "safe", {}, reversible=True),  # type: ignore[arg-type]
                "risky": ToolRoute(_FakeClient(), "risky", {}, reversible=False),  # type: ignore[arg-type]
            }
        )
        amap = transport.affordances()
        safe = amap.find("safe")
        risky = amap.find("risky")
        assert safe is not None and safe.reversible is True
        assert risky is not None and risky.reversible is False


class TestLoopWiring:
    def _config(self, tmp_path: Path) -> HostConfig:
        return HostConfig(
            log_path=str(tmp_path / "run.jsonl"),
            memory=MemoryConfig(db_path=str(tmp_path / "m.db")),
            autonomy=AutonomyConfig(enabled=True, explore_threshold=0.0),
        )

    def test_affordances_from_registry(self, tmp_path: Path) -> None:
        registry = IntegrationRegistry(
            (
                _sensor_spec(),
                IntegrationSpec(
                    name="weather",
                    kind=IntegrationKind.TOOL,
                    transport=StdioTransport("npx", ("-y", "w")),
                    provenance=Provenance.OFFICIAL,
                    tools=("get_forecast",),
                ),
            )
        )
        loop = build_host_loop(self._config(tmp_path), integrations=registry)
        assert loop.probe_effector is not None
        assert loop.probe_effector.affordances.names == ("get_forecast",)
        loop.close()

    def test_affordances_override(self, tmp_path: Path) -> None:
        from src.mcp.probe import AffordanceMap

        loop = build_host_loop(
            self._config(tmp_path),
            affordances=AffordanceMap(
                (Affordance("custom", SignalCategory.EXTEROCEPTIVE),)
            ),
        )
        assert loop.probe_effector is not None
        assert loop.probe_effector.affordances.names == ("custom",)
        loop.close()

    def test_probe_fn_used(self, tmp_path: Path) -> None:
        registry = IntegrationRegistry(
            (
                _sensor_spec(),
                IntegrationSpec(
                    name="w",
                    kind=IntegrationKind.TOOL,
                    transport=StdioTransport("npx", ("-y", "w")),
                    tools=("t",),
                ),
            )
        )
        calls: list[str] = []

        def fake_probe(affordance: Affordance) -> tuple[float, ...]:
            calls.append(affordance.name)
            return (1.0,)

        loop = build_host_loop(
            self._config(tmp_path), integrations=registry, probe_fn=fake_probe
        )
        loop.step_once(0)
        result = loop.explore()
        assert result is not None and result.success
        assert calls == ["t"]
        loop.close()

    def test_s6_compat_no_registry(self, tmp_path: Path) -> None:
        loop = build_host_loop(self._config(tmp_path))
        assert loop.probe_effector is not None
        # Без реестра — прежний default_affordances().
        assert "web_search" in loop.probe_effector.affordances.names
        loop.close()


class TestReversibleFromToolsList:
    """T4.0: reversible аффорданса — из ``tools/list`` + доверия к источнику."""

    @staticmethod
    def _tool(name: str, *, annotations: ToolAnnotations | None = None) -> ToolInfo:
        return ToolInfo(
            name=name,
            description="",
            annotations=annotations if annotations is not None else ToolAnnotations(),
        )

    def _connect(
        self,
        monkeypatch: pytest.MonkeyPatch,
        *,
        tools: tuple[ToolInfo, ...],
        provenance: Provenance,
    ) -> ProbeTransport:
        import src.integrations.runtime as runtime_mod

        class _FakeClient:
            def __init__(self) -> None:
                self.closed = False

            def connect_stdio(
                self, command: str, args: tuple[str, ...] = (), env: object = None
            ) -> None:
                return None

            def list_tools(self) -> tuple[ToolInfo, ...]:
                return tools

            def close(self) -> None:
                self.closed = True

        monkeypatch.setattr(runtime_mod, "MCPClient", _FakeClient)
        registry = IntegrationRegistry(
            (
                IntegrationSpec(
                    name="time",
                    kind=IntegrationKind.TOOL,
                    transport=StdioTransport("uvx", ("mcp-server-time",)),
                    provenance=provenance,
                    tools=tuple(t.name for t in tools),
                ),
            )
        )
        transport, clients = connect_probe_transport(registry)
        for client in clients:
            client.close()
        assert transport is not None
        return transport

    def test_official_read_only_tool_is_reversible(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        annotations = ToolAnnotations(
            read_only_hint=True,
            destructive_hint=False,
            idempotent_hint=True,
            open_world_hint=False,
        )
        transport = self._connect(
            monkeypatch,
            tools=(self._tool("get_current_time", annotations=annotations),),
            provenance=Provenance.OFFICIAL,
        )
        affordance = transport.affordances().find("get_current_time")
        assert affordance is not None and affordance.reversible is True

    def test_community_source_not_reversible(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        annotations = ToolAnnotations(
            read_only_hint=True,
            destructive_hint=False,
            idempotent_hint=True,
            open_world_hint=False,
        )
        transport = self._connect(
            monkeypatch,
            tools=(self._tool("get_current_time", annotations=annotations),),
            provenance=Provenance.COMMUNITY,
        )
        affordance = transport.affordances().find("get_current_time")
        assert affordance is not None and affordance.reversible is False

    def test_unannotated_tool_not_reversible(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        transport = self._connect(
            monkeypatch,
            tools=(self._tool("get_current_time"),),
            provenance=Provenance.OFFICIAL,
        )
        affordance = transport.affordances().find("get_current_time")
        assert affordance is not None and affordance.reversible is False

    @pytest.mark.skipif(
        not os.environ.get("KODA_TEST_REAL_TIME_MCP"),
        reason="opt-in: real mcp-server-time tools/list (needs uvx + network)",
    )
    def test_real_time_server_tools_list(self) -> None:
        """Opt-in: реальный ``mcp-server-time`` отдаёт get_current_time как
        обратимый (readOnlyHint=True, destructiveHint=False, OFFICIAL)."""
        registry = IntegrationRegistry(
            (
                IntegrationSpec(
                    name="time",
                    kind=IntegrationKind.TOOL,
                    transport=StdioTransport(
                        "uvx",
                        ("--python", sys.executable, "mcp-server-time"),
                    ),
                    provenance=Provenance.OFFICIAL,
                    tools=("get_current_time",),
                ),
            )
        )
        transport, clients = connect_probe_transport(registry)
        try:
            assert transport is not None
            affordance = transport.affordances().find("get_current_time")
            assert affordance is not None and affordance.reversible is True
        finally:
            for client in clients:
                client.close()
